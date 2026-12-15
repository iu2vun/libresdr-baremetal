// lsdr_txdma.v - lettura dalla DDR per la sorgente "DDR" del TX (passi 5b e 5c).
//
// Un master AXI3 di sola lettura (S_AXI_HP0, canali AR/R, dominio clk) legge a burst da 16 parole da 64 bit (128 byte)
// da un buffer in DDR e riempie una FIFO asincrona 512 x 64 bit (una BRAM36). Nel dominio l_clk un spacchettatore
// presenta alla DUC un campione I/Q per volta (src_valid / src_data / src_rd).
//
// Formati dei campioni in DDR (little endian): 16+16 = I nei 16 bit bassi, Q nei 16 alti (4 byte per campione);
// 8+8 = I nel byte basso, Q nel secondo (2 byte per campione). Portati a 24 bit con zeri nei bit bassi
// (fondo scala 16 bit -> << 8, fondo scala 8 bit -> << 16).
//
// Modi (mode):
//   0 una volta : legge len byte a partire da base, poi si ferma (done = 1 quando la FIFO e' vuota)
//   1 ciclico   : rilegge all'infinito base .. base+len
//   2 flusso    : legge solo i byte che il firmware ha reso disponibili (prod = byte scritti in totale, mod 2^32);
//                 il buffer e' circolare di len byte; cons = byte letti in totale (mod 2^32) per il controllo di flusso
// base allineata a 128 byte, len multiplo di 128 (almeno 128): i burst non attraversano mai i 4 KB.
// Avvio: en = 1 (con en = 0 tutto e' azzerato). Dopo 16 cicli di quiete parte la lettura.
`timescale 1ns / 1ps

module lsdr_txdma (
    input  wire        clk,
    input  wire        rstn,
    input  wire        en,
    input  wire [1:0]  mode,
    input  wire        fmt8,
    input  wire [31:0] base,
    input  wire [31:0] len,
    input  wire [31:0] prod,
    output wire [31:0] cons,
    output wire        done,
    output reg         err = 1'b0,
    output wire        running,
    output wire [15:0] starve_cnt,        // episodi di FIFO a secco (dominio clk, gia' sincronizzato)

    // AXI3 master, sola lettura (dominio clk)
    output reg  [31:0] m_araddr = 32'd0,
    output reg         m_arvalid = 1'b0,
    input  wire        m_arready,
    input  wire [63:0] m_rdata,
    input  wire        m_rlast,
    input  wire [1:0]  m_rresp,
    input  wire        m_rvalid,

    // consumatore (dominio l_clk)
    input  wire        l_clk,
    input  wire        src_rd,
    output wire        src_valid,
    output wire [47:0] src_data
);
    localparam AW = 9;                                   // 512 parole
    // ---- dichiarazioni (usate in entrambi i domini) ----
    reg  [AW:0] wp = 0;
    reg  [AW:0] rp = 0;
    wire [AW:0] wp_gray = wp ^ (wp >> 1);
    wire [AW:0] rp_gr   = rp ^ (rp >> 1);
    (* ASYNC_REG = "TRUE" *) reg [AW:0] rpg_m = 0, rpg_s = 0;
    (* ASYNC_REG = "TRUE" *) reg [2:0]  run_s = 3'd0;
    (* ASYNC_REG = "TRUE" *) reg [AW:0] wpg_m = 0, wpg_s = 0;
    (* ASYNC_REG = "TRUE" *) reg [15:0] stg_m = 16'd0, stg_s = 16'd0;
    (* ASYNC_REG = "TRUE" *) reg        dr_m = 1'b0, dr_s = 1'b0;
    reg         drained = 1'b0;
    reg  [15:0] st_gray = 16'd0;

    // ------------------------------------------------------------------ dominio clk: sequenza delle letture
    reg [4:0]  q = 5'd0;
    reg        outst = 1'b0;                             // burst richiesto e non ancora completato
    wire       run = en & (q == 5'd16);
    always @(posedge clk) begin
        if (!rstn || !en) q <= 5'd0;
        else if (q != 5'd16 && !outst) q <= q + 5'd1;
    end
    assign running = run;

    reg [31:0] off = 32'd0;                              // byte dall'inizio del buffer del prossimo burst
    reg [31:0] total = 32'd0;                            // byte richiesti in tutto
    reg        issued_all = 1'b0;                        // modo 0: tutti i burst emessi
    function [AW:0] g2b(input [AW:0] g);                 // Gray -> binario
        integer i;
        begin
            g2b[AW] = g[AW];
            for (i = AW - 1; i >= 0; i = i - 1) g2b[i] = g2b[i + 1] ^ g[i];
        end
    endfunction
    function [15:0] g2b16(input [15:0] g);
        integer i;
        begin
            g2b16[15] = g[15];
            for (i = 14; i >= 0; i = i - 1) g2b16[i] = g2b16[i + 1] ^ g[i];
        end
    endfunction
    wire [AW:0] rp_sync_bin = g2b(rpg_s);
    always @(posedge clk) begin rpg_m <= rp_gr; rpg_s <= rpg_m; end
    wire [AW:0] fill = wp - rp_sync_bin;                 // parole nella FIFO (per eccesso: il lettore e' in ritardo)
    wire        room = (fill <= 10'd480);                // spazio per un burst da 16 con margine
    wire [31:0] avail = prod - total;
    wire        more = (mode == 2'd0) ? ~issued_all :
                       (mode == 2'd1) ? 1'b1 : (~avail[31] & (avail >= 32'd128));
    assign cons = total;

    always @(posedge clk) begin
        if (m_arvalid && m_arready) m_arvalid <= 1'b0;
        if (m_rvalid && m_rlast) outst <= 1'b0;
        if (!rstn) begin
            outst <= 1'b0; m_arvalid <= 1'b0;
        end
        if (!rstn || !en) err <= 1'b0;
        if (!rstn || !run) begin
            off <= 32'd0; total <= 32'd0; issued_all <= 1'b0; wp <= 0;
        end else begin
            if (!outst && !m_arvalid && more && room) begin
                m_araddr  <= base + off;
                m_arvalid <= 1'b1;
                outst     <= 1'b1;
                total     <= total + 32'd128;
                if (off + 32'd128 >= len) begin
                    off <= 32'd0;
                    if (mode == 2'd0) issued_all <= 1'b1;
                end else off <= off + 32'd128;
            end
            if (m_rvalid) begin
                wp <= wp + 1'b1;
                if (m_rresp != 2'b00) err <= 1'b1;
            end
        end
    end
    // rready e' fisso a 1 nel top: il controllo dello spazio garantisce che la FIFO non trabocchi

    wire l_drained_s = dr_s;
    assign done = (mode == 2'd0) & issued_all & ~outst & ~m_arvalid & l_drained_s;

    // ------------------------------------------------------------------ FIFO asincrona
    (* ram_style = "block" *) reg [63:0] mem [0:(1 << AW) - 1];
    always @(posedge clk) if (run && m_rvalid) mem[wp[AW-1:0]] <= m_rdata;

    // ------------------------------------------------------------------ dominio l_clk
    reg  [63:0] ra = 64'd0;
    reg         ra_v = 1'b0;
    reg  [63:0] wreg = 64'd0;
    reg  [2:0]  left = 3'd0;
    reg         fmt8_l = 1'b0;
    reg         starved_prev = 1'b0;
    reg         l_seen = 1'b0;
    reg  [15:0] st_cnt = 16'd0;
    wire l_run = run_s[2];

    always @(posedge l_clk) begin
        run_s <= {run_s[1:0], run};
        wpg_m <= wp_gray; wpg_s <= wpg_m;
        fmt8_l <= fmt8;
    end

    wire empty = (rp_gr == wpg_s);
    wire take  = src_rd & (left != 3'd0);
    wire need  = (left == 3'd0) | ((left == 3'd1) & take);
    wire load  = need & ra_v;
    wire fetch = l_run & ~empty & (~ra_v | load);
    wire [2:0] nsamp = fmt8_l ? 3'd4 : 3'd2;

    always @(posedge l_clk) begin
        if (!l_run) begin
            rp <= 0; ra_v <= 1'b0; left <= 3'd0; l_seen <= 1'b0;
        end else begin
            if (fetch) begin ra <= mem[rp[AW-1:0]]; rp <= rp + 1'b1; end
            ra_v <= fetch ? 1'b1 : (load ? 1'b0 : ra_v);
            if (load) begin wreg <= ra; left <= nsamp; l_seen <= 1'b1; end
            else if (take) begin wreg <= fmt8_l ? (wreg >> 16) : (wreg >> 32); left <= left - 3'd1; end
        end
    end

    assign src_valid = (left != 3'd0);
    assign src_data = fmt8_l ? {wreg[7:0], 16'd0, wreg[15:8], 16'd0} : {wreg[15:0], 8'd0, wreg[31:16], 8'd0};

    // FIFO a secco (episodi) e svuotamento completo
    wire starved = l_run & (left == 3'd0) & ~ra_v & empty;
    always @(posedge l_clk) begin
        starved_prev <= starved;
        if (!l_run) st_cnt <= 16'd0;
        else if (starved & ~starved_prev & l_seen & (st_cnt != 16'hFFFF)) st_cnt <= st_cnt + 16'd1;
        st_gray <= st_cnt ^ (st_cnt >> 1);
        drained <= starved;
    end
    always @(posedge clk) begin
        stg_m <= st_gray; stg_s <= stg_m;
        dr_m <= drained; dr_s <= dr_m;
    end
    assign starve_cnt = g2b16(stg_s);
endmodule
