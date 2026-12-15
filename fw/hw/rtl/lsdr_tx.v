// lsdr_tx.v - blocco TX (pagina 0x06000): registri, sorgenti, DUC (lsdr_duc.v) verso la sorgente 4 dell'ADIF.
//
// Registri (offset nella pagina, accesso a 32 bit):
//   0x000 ID         RO  0x54584430 "TXD0"
//   0x004 VERSION    RO  1
//   0x008 CAPS       RO  [7:0] prese FIR  [8] semibanda x2  [12:9] stadi CIC  [17:13] log2 R massimo
//                        [21:18] sorgenti presenti (bit 0 costante, 1 rumore PRBS, 2 DDR)  VERSION 2: lettura DDR (5b/5c)
//   0x00C CTRL       RW  [0] abilita  [1] semibanda attivo  [5:4] sorgente: 0 costante, 1 rumore pseudo-casuale,
//                        2 DDR (passo 5b)  [11:8] rumore: scorrimento a destra (ampiezza 2^(23-n))
//   0x010 APPLY      WO  [0]=1: applica la configurazione (azzera la catena, ricarica il FIR, riparte se abilitata)
//   0x014 STATUS     RO  [0] in funzione  [1] APPLY in corso  [5:2] saturazioni {mixer, CIC, semibanda, FIR}
//                        (persistenti fino ad APPLY)  [6] almeno uno svuotamento dall'APPLY
//   0x018 UNDERRUNS  RO  [15:0] campioni mancati in uscita dall'APPLY (saturato a 65535)
//   0x020 NCO_INC    RW  incremento di fase: spostamento f = inc * fs / 2^32 (positivo = verso l'alto)
//   0x024 NCO_POFF   RW  fase iniziale
//   0x028 CIC_RM1    RW  [12:0] R-1
//   0x02C CIC_SH     RW  [6:0] scorrimento della scala CIC (sh = ceil(log2 R^4) - g)
//   0x030 CIC_C      RW  [17:0] costante della scala CIC (round(2^(ceil(log2 R^4)+17) / R^4))
//   0x034 CONST      RW  sorgente costante: [31:16] I, [15:0] Q (16 bit con segno, portati a 24 bit << 8)
//   0x040 DMA_CTRL   RW  [0] avvia la lettura dalla DDR (a 0 azzera tutto)  [2:1] modo: 0 una volta, 1 ciclico, 2 flusso
//                        [3] formato: 0 = 16+16 bit, 1 = 8+8 bit (campioni con segno, I nel basso)
//   0x044 DMA_BASE   RW  indirizzo del buffer in DDR (multiplo di 128 byte)
//   0x048 DMA_LEN    RW  lunghezza del buffer in byte (multiplo di 128, almeno 128)
//   0x04C DMA_PROD   RW  modo 2: byte resi disponibili dal firmware in totale (mod 2^32)
//   0x050 DMA_CONS   RO  byte richiesti alla DDR in totale (mod 2^32): spazio libero = LEN - (PROD - CONS)
//   0x054 DMA_STATUS RO  [0] lettura attiva  [1] finito (modo 0: tutti i dati consegnati)  [2] errore AXI
//                        [15:8] (riservato)  [31:16] episodi di FIFO a secco dall'avvio (satura)
//   0x080+4k COEF_k  RW  coefficiente FIR k (k = 0..14), Q2.16 (65536 = 1.0); il guadagno digitale va nei coefficienti
//   0xFF8, 0xFFC     RO  VERSION e CAPS
// Il campione esce dall'ADIF con la sorgente TX 4 (ADIF CTRL[6:4]).
`timescale 1ns / 1ps
module lsdr_tx (
    input  wire        clk,
    input  wire        rstn,
    input  wire [18:0] bus_addr,
    input  wire [31:0] bus_wdata,
    input  wire        bus_wr,
    input  wire        bus_rd,
    output reg         bus_ack = 1'b0,
    output reg  [31:0] bus_rdata = 32'd0,

    input  wire               l_clk,
    input  wire               req,          // dal framer TX: un campione per periodo
    output wire signed [11:0] tx_i,
    output wire signed [11:0] tx_q,

    // AXI3 master di sola lettura verso la DDR (S_AXI_HP0, dominio clk): sorgente "DDR" (passi 5b/5c)
    output wire [31:0] m_araddr,
    output wire        m_arvalid,
    input  wire        m_arready,
    input  wire [63:0] m_rdata,
    input  wire        m_rlast,
    input  wire [1:0]  m_rresp,
    input  wire        m_rvalid
);
    localparam NTAPS = 15;
    wire sel = (bus_addr[18:12] == 7'h06);
    wire [9:0] idx = bus_addr[11:2];

    // ==================================================================
    // Dominio clk: registri
    // ==================================================================
    reg        r_en = 1'b0, r_hb = 1'b1;
    reg [1:0]  r_src = 2'd0;
    reg [3:0]  r_nsh = 4'd4;
    reg [31:0] r_inc = 32'd0, r_poff = 32'd0, r_const = 32'd0;
    reg [12:0] r_rm1 = 13'd0;
    reg [6:0]  r_sh = 7'd0;
    reg [17:0] r_c = 18'h20000;
    reg signed [17:0] fir_c [0:NTAPS-1];
    reg        apply_tog = 1'b0;
    reg        d_en = 1'b0, d_fmt8 = 1'b0;
    reg [1:0]  d_mode = 2'd0;
    reg [31:0] d_base = 32'h2C000000, d_len = 32'd4096, d_prod = 32'd0;
    wire [31:0] d_cons;
    wire        d_done, d_err, d_run;
    wire [15:0] d_starve;
    integer i0;
    initial begin
        for (i0 = 0; i0 < NTAPS; i0 = i0 + 1) fir_c[i0] = 18'sd0;
        fir_c[0] = 18'sd65536;
    end

    wire        l_apply_done, l_running, l_ur_seen;
    wire [3:0]  l_ovf;
    wire [15:0] l_ur_gray;
    (* ASYNC_REG = "TRUE" *) reg [2:0]  adone_s = 3'd0;
    (* ASYNC_REG = "TRUE" *) reg [5:0]  st_m = 6'd0, st_s = 6'd0;
    (* ASYNC_REG = "TRUE" *) reg [15:0] ur_m = 16'd0, ur_s = 16'd0;
    always @(posedge clk) begin
        adone_s <= {adone_s[1:0], l_apply_done};
        st_m    <= {l_ur_seen, l_ovf, l_running};
        st_s    <= st_m;
        ur_m    <= l_ur_gray;
        ur_s    <= ur_m;
    end
    wire apply_busy = (apply_tog != adone_s[2]);
    reg [15:0] ur_bin = 16'd0;
    integer gq;
    always @(posedge clk) begin : g2b                 // Gray -> binario, registrato
        reg [15:0] b;
        b[15] = ur_s[15];
        for (gq = 14; gq >= 0; gq = gq - 1) b[gq] = b[gq + 1] ^ ur_s[gq];
        ur_bin <= b;
    end

    always @(posedge clk) begin
        if (!rstn) begin
            bus_ack <= 1'b0; bus_rdata <= 32'd0;
            r_en <= 1'b0; r_hb <= 1'b1; r_src <= 2'd0; r_nsh <= 4'd4;
            r_inc <= 32'd0; r_poff <= 32'd0; r_const <= 32'd0; r_rm1 <= 13'd0; r_sh <= 7'd0; r_c <= 18'h20000;
            d_en <= 1'b0; d_fmt8 <= 1'b0; d_mode <= 2'd0; d_base <= 32'h2C000000; d_len <= 32'd4096; d_prod <= 32'd0;
            for (i0 = 0; i0 < NTAPS; i0 = i0 + 1) fir_c[i0] <= (i0 == 0) ? 18'sd65536 : 18'sd0;
        end else begin
            bus_ack <= 1'b0;
            if (bus_wr && sel) begin
                bus_ack <= 1'b1;
                case (idx)
                10'h003: begin r_en <= bus_wdata[0]; r_hb <= bus_wdata[1]; r_src <= bus_wdata[5:4];
                               r_nsh <= bus_wdata[11:8]; end
                10'h004: if (bus_wdata[0]) apply_tog <= ~apply_tog;
                10'h008: r_inc   <= bus_wdata;
                10'h009: r_poff  <= bus_wdata;
                10'h00A: r_rm1   <= bus_wdata[12:0];
                10'h00B: r_sh    <= bus_wdata[6:0];
                10'h00C: r_c     <= bus_wdata[17:0];
                10'h00D: r_const <= bus_wdata;
                10'h010: begin d_en <= bus_wdata[0]; d_mode <= bus_wdata[2:1]; d_fmt8 <= bus_wdata[3]; end
                10'h011: d_base <= {bus_wdata[31:7], 7'd0};
                10'h012: d_len  <= {bus_wdata[31:7], 7'd0};
                10'h013: d_prod <= bus_wdata;
                default: if (idx >= 10'h020 && idx < 10'h020 + NTAPS) fir_c[idx - 10'h020] <= bus_wdata[17:0];
                endcase
            end
            if (bus_rd && sel) begin
                bus_ack <= 1'b1;
                case (idx)
                10'h000: bus_rdata <= 32'h54584430;
                10'h001, 10'h3FE: bus_rdata <= 32'h00000002;
                10'h002, 10'h3FF: bus_rdata <= {10'd0, 4'b0111, 5'd13, 4'd5, 1'b1, 8'd15};
                10'h003: bus_rdata <= {20'd0, r_nsh, 2'd0, r_src, 2'd0, r_hb, r_en};
                10'h005: bus_rdata <= {25'd0, st_s[5], st_s[4:1], apply_busy, st_s[0]};
                10'h006: bus_rdata <= {16'd0, ur_bin};
                10'h008: bus_rdata <= r_inc;
                10'h009: bus_rdata <= r_poff;
                10'h00A: bus_rdata <= {19'd0, r_rm1};
                10'h00B: bus_rdata <= {25'd0, r_sh};
                10'h00C: bus_rdata <= {14'd0, r_c};
                10'h00D: bus_rdata <= r_const;
                10'h010: bus_rdata <= {28'd0, d_fmt8, d_mode, d_en};
                10'h011: bus_rdata <= d_base;
                10'h012: bus_rdata <= d_len;
                10'h013: bus_rdata <= d_prod;
                10'h014: bus_rdata <= d_cons;
                10'h015: bus_rdata <= {d_starve, 8'd0, 5'd0, d_err, d_done, d_run};
                default: bus_rdata <= (idx >= 10'h020 && idx < 10'h020 + NTAPS) ?
                                      {{14{fir_c[idx - 10'h020][17]}}, fir_c[idx - 10'h020]} : 32'd0;
                endcase
            end
        end
    end

    // ==================================================================
    // Dominio l_clk: applicazione della configurazione, sorgenti, DUC
    // ==================================================================
    (* ASYNC_REG = "TRUE" *) reg [2:0] apply_s = 3'd0;
    reg        apply_seen = 1'b0, apply_done_tog = 1'b0;
    reg        l_en = 1'b0, l_hb = 1'b1;
    reg [1:0]  l_src = 2'd0;
    reg [3:0]  l_nsh = 4'd4;
    reg [31:0] l_inc = 32'd0, l_poff = 32'd0, l_const = 32'd0;
    reg [12:0] l_rm1 = 13'd0;
    reg [6:0]  l_sh = 7'd0;
    reg [17:0] l_c = 18'h20000;
    reg        duc_rstn = 1'b0;
    reg        fir_we = 1'b0;
    reg [5:0]  fir_addr = 6'd0;
    reg signed [17:0] fir_data = 18'sd0;
    reg [1:0]  fsm = 2'd0;
    reg [5:0]  fcnt = 6'd0;
    reg [3:0]  ovf_sticky = 4'd0;
    reg        ur_seen = 1'b0;
    reg [15:0] ur_cnt = 16'd0;
    reg [15:0] ur_gray = 16'd0;
    reg signed [17:0] lc [0:NTAPS-1];
    integer i1;
    wire [3:0] duc_ovf;
    wire       duc_ur;

    assign l_apply_done = apply_done_tog;
    assign l_running    = duc_rstn;
    assign l_ovf        = ovf_sticky;
    assign l_ur_seen    = ur_seen;
    assign l_ur_gray    = ur_gray;

    always @(posedge l_clk) begin
        apply_s <= {apply_s[1:0], apply_tog};
        fir_we  <= 1'b0;
        ur_gray <= ur_cnt ^ (ur_cnt >> 1);
        if (duc_rstn) begin
            ovf_sticky <= ovf_sticky | duc_ovf;
            if (duc_ur) begin
                ur_seen <= 1'b1;
                if (ur_cnt != 16'hFFFF) ur_cnt <= ur_cnt + 16'd1;
            end
        end
        case (fsm)
        2'd0: if (apply_s[2] != apply_seen) begin
                  apply_seen <= apply_s[2];
                  l_en <= r_en; l_hb <= r_hb; l_src <= r_src; l_nsh <= r_nsh;
                  l_inc <= r_inc; l_poff <= r_poff; l_const <= r_const; l_rm1 <= r_rm1; l_sh <= r_sh; l_c <= r_c;
                  duc_rstn <= 1'b0;
                  ovf_sticky <= 4'd0; ur_seen <= 1'b0; ur_cnt <= 16'd0;
                  for (i1 = 0; i1 < NTAPS; i1 = i1 + 1) lc[i1] <= fir_c[i1];
                  fcnt <= 6'd0;
                  fsm  <= 2'd1;
              end
        2'd1: begin
                  fcnt <= fcnt + 6'd1;
                  if (fcnt == 6'd31) begin fcnt <= 6'd0; fsm <= 2'd2; end
              end
        2'd2: begin
                  fir_we   <= 1'b1;
                  fir_addr <= fcnt;
                  fir_data <= lc[0];
                  for (i1 = 0; i1 < NTAPS-1; i1 = i1 + 1) lc[i1] <= lc[i1+1];
                  fcnt     <= fcnt + 6'd1;
                  if (fcnt == NTAPS - 1) begin fcnt <= 6'd0; fsm <= 2'd3; end
              end
        2'd3: begin                                           // il FIR usa i coefficienti >= 4 cicli dopo la scrittura
                  fcnt <= fcnt + 6'd1;
                  if (fcnt == 6'd7) begin
                      duc_rstn <= l_en;
                      apply_done_tog <= apply_seen;
                      fsm <= 2'd0;
                  end
              end
        endcase
    end

    // ---- sorgenti ----
    // rumore: xorshift32 (x ^= x << 13; x ^= x >> 17; x ^= x << 5), seme 0x1234ABCD all'APPLY; I = x[31:16], Q = x[15:0]
    reg  [31:0] xs = 32'h1234ABCD;
    wire [31:0] xs1 = xs ^ (xs << 13);
    wire [31:0] xs2 = xs1 ^ (xs1 >> 17);
    wire [31:0] xs3 = xs2 ^ (xs2 << 5);
    wire        src_rd;
    reg  [47:0] src_data;
    wire signed [23:0] n_i = $signed({xs[31:16], 8'd0}) >>> l_nsh;
    wire signed [23:0] n_q = $signed({xs[15:0], 8'd0}) >>> l_nsh;
    always @(posedge l_clk) begin
        if (!duc_rstn) xs <= 32'h1234ABCD;
        else if (src_rd && l_src == 2'd1) xs <= xs3;
    end
    wire        dma_valid;
    wire [47:0] dma_data;
    always @(*) begin
        case (l_src)
        2'd0:    src_data = {l_const[31:16], 8'd0, l_const[15:0], 8'd0};
        2'd1:    src_data = {n_i, n_q};
        2'd2:    src_data = dma_data;
        default: src_data = 48'd0;
        endcase
    end
    wire src_valid = (l_src == 2'd0) | (l_src == 2'd1) | ((l_src == 2'd2) & dma_valid);

    lsdr_txdma i_dma (
        .clk(clk), .rstn(rstn), .en(d_en), .mode(d_mode), .fmt8(d_fmt8), .base(d_base), .len(d_len), .prod(d_prod),
        .cons(d_cons), .done(d_done), .err(d_err), .running(d_run), .starve_cnt(d_starve),
        .m_araddr(m_araddr), .m_arvalid(m_arvalid), .m_arready(m_arready), .m_rdata(m_rdata), .m_rlast(m_rlast),
        .m_rresp(m_rresp), .m_rvalid(m_rvalid),
        .l_clk(l_clk), .src_rd(src_rd & (l_src == 2'd2) & duc_rstn), .src_valid(dma_valid), .src_data(dma_data));

    lsdr_duc #(.NTAPS(NTAPS)) i_duc (
        .clk(l_clk), .rstn(duc_rstn),
        .cfg_nco_inc(l_inc), .cfg_nco_poff(l_poff),
        .cfg_cic_rm1(l_rm1), .cfg_cic_sh(l_sh), .cfg_cic_c(l_c), .cfg_hb_en(l_hb),
        .cfg_fir_we(fir_we), .cfg_fir_addr(fir_addr), .cfg_fir_data(fir_data),
        .src_valid(src_valid), .src_data(src_data), .src_rd(src_rd),
        .req(req), .out_i(tx_i), .out_q(tx_q), .underrun(duc_ur), .ovf(duc_ovf));
endmodule
