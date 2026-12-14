// lsdr_stream.v - streaming verso la DDR: campioni I/Q (destinazione 2 del router) in pacchetti scritti in un
// buffer circolare in DDR tramite la porta S_AXI_HP0 (AXI3, 64 bit, dominio clk). Il firmware legge la posizione
// di scrittura (WP), spedisce i dati al PC e aggiorna la posizione di lettura (RP).
// VERSION 3 (PL 0.5): solo I/Q (le tracce dell'FFT non esistono piu'), impacchettamento nel dominio l_clk,
// formato 12+12 bit impacchettato (3 byte per campione).
//
// Registri (pagina 0x05000, accesso a 32 bit):
//   0x000 ID        RO  0x53545230 "STR0"
//   0x004 VERSION   RO  3
//   0x008 CTRL      RW  [0] I/Q attivo  [1] (riservato: erano le tracce, letto 0)  [3:2] formato I/Q:
//                       0 = 8+8 bit, 1 = 16+16 bit, 2 = 32+32 bit (24 bit estesi), 3 = 12+12 bit impacchettato
//                       [8:4] scorrimento a destra con arrotondamento e saturazione (formati 8, 12, 16 bit)
//                       [15:12] log2 parole da 64 bit per pacchetto I/Q (6..10: 512 B .. 8 KB; col formato 12+12
//                       il pacchetto ha 3/4 di quelle parole, cioe' 2^(log2+1) campioni)
//   0x00C APPLY     WO  [0]=1: applica CTRL e la sorgente del router (DST_SEL_2); i contatori dei campioni ripartono
//                       da 0  [1]=1: azzera il buffer (WP, numeri di sequenza e contatori) appena la scrittura e' ferma
//   0x010 TR_DECIM  RW  (riservato: era la decimazione delle tracce, letto 0)
//   0x014 RING_BASE RW  indirizzo DDR del buffer (allineato a 4 KB)
//   0x018 RING_LOG2 RW  [4:0] dimensione del buffer 2^k byte (15..28)
//   0x01C WP        RO  byte scritti in totale (mod 2^32); offset nel buffer = WP mod dimensione
//   0x020 RP        RW  byte letti in totale (scritto dal firmware); spazio libero = dimensione - (WP - RP)
//   0x024 STATUS    RO  [0] APPLY in corso  [1] scrittura in corso o pacchetti in attesa  [2] errore AXI (persistente
//                       fino all'azzeramento)  [3] azzeramento in attesa
//   0x028 PKTS      RO  pacchetti scritti
//   0x02C IQ_DROP   RO  pacchetti I/Q scartati (buffer pieno)
//   0x030 TR_DROP   RO  0
//   0x034 IQ_PKTS   RO  pacchetti I/Q scritti
//   0x038 TR_PKTS   RO  0
//   0xFF8 VERSION   RO  come 0x004
//   0xFFC CAPS      RO  [0] I/Q [1] tracce (0) [2] doppio buffer tracce (0) [6:4] formati 8, 16, 32 bit [7] formato
//                       12+12 [11:8] log2 parole minimo [15:12] massimo [20:16] log2 buffer DDR massimo
//
// Pacchetto (parole da 64 bit, little endian), intestazione di 4 parole:
//   w0 [15:0] 0x534C "LS"  [23:16] tipo (1 = I/Q)  [31:24] flag ([0] pacchetti persi prima di questo)
//      [63:32] lunghezza totale in byte (intestazione compresa)
//   w1 [31:0] numero di sequenza (pacchetti scritti nel buffer)  [63:32] pacchetti di questa sorgente persi prima
//   w2 indice (64 bit) del primo campione dall'APPLY
//   w3 [7:0] formato [15:8] scorrimento [20:16] sorgente [27:24] log2 parole  [63:32] campioni nel pacchetto
//   Dati: campioni consecutivi {Q, I}, I nei bit bassi. Formato 12+12: flusso di byte, campione k nei byte 3k..3k+2
//   = I[7:0], {Q[3:0], I[11:8]}, Q[11:4] (8 campioni ogni 3 parole; un pacchetto contiene campioni interi).
`timescale 1ns / 1ps

module lsdr_stream (
    input  wire        clk,
    input  wire        rstn,
    input  wire [18:0] bus_addr,
    input  wire [31:0] bus_wdata,
    input  wire        bus_wr,
    input  wire        bus_rd,
    output reg         bus_ack = 1'b0,
    output reg  [31:0] bus_rdata = 32'd0,

    input  wire [4:0]  rsel,           // DST_SEL_2 del router (dominio clk)
    output reg  [4:0]  l_rsel = 5'd0,  // sorgente applicata (dominio l_clk, quasi statica)

    input  wire        l_clk,
    input  wire        s_valid,        // destinazione 2 del router (un campione ogni >= 2 cicli di l_clk)
    input  wire [47:0] s_data,

    // AXI3 master, sola scrittura (dominio clk)
    output reg  [31:0] m_awaddr = 32'd0,
    output reg  [3:0]  m_awlen = 4'd0,
    output reg         m_awvalid = 1'b0,
    input  wire        m_awready,
    output wire [63:0] m_wdata,
    output wire        m_wlast,
    output reg         m_wvalid = 1'b0,
    input  wire        m_wready,
    input  wire [1:0]  m_bresp,
    input  wire        m_bvalid,
    output wire        m_bready
);
    wire sel = (bus_addr[18:12] == 7'h05);
    wire [9:0] idx = bus_addr[11:2];
    // CAPS: log2 buffer massimo 28, log2 parole 6..10, [7] 12+12, [6:4] 8/16/32 bit, [0] I/Q
    localparam [31:0] STR_CAPS = {11'd0, 5'd28, 4'd10, 4'd6, 1'b1, 3'b111, 1'b0, 3'b001};

    // ==================================================================
    // Dominio clk: registri
    // ==================================================================
    reg        r_iq = 1'b0;
    reg [1:0]  r_fmt = 2'd1;
    reg [4:0]  r_sh = 5'd8;
    reg [3:0]  r_lw = 4'd10;
    reg [3:0]  r_lw_c = 4'd10;          // r_lw limitato a 6..10, registrato: verso l_clk solo da registro a registro
    reg [31:0] r_base = 32'h3E000000;
    reg [4:0]  r_rl = 5'd25;
    reg [31:0] rp = 32'd0, wp = 32'd0;
    reg        ap_tog = 1'b0, rst_pend = 1'b0, axi_err = 1'b0;
    reg [1:0]  a_fmt = 2'd1;            // configurazione applicata (per le intestazioni)
    reg [4:0]  a_sh = 5'd8, a_src = 5'd0;
    reg [3:0]  a_lw = 4'd10;
    reg [31:0] pkts = 32'd0, iq_drop = 32'd0, iq_pkts = 32'd0, seq = 32'd0;

    wire l_ap_ack;
    (* ASYNC_REG = "TRUE" *) reg [2:0] apk_s = 3'd0;
    always @(posedge clk) apk_s <= {apk_s[1:0], l_ap_ack};
    wire ap_busy = (ap_tog != apk_s[2]);
    wire wr_busy;

    // ==================================================================
    // Dominio l_clk: configurazione, formato e impacchettamento I/Q
    // ==================================================================
    (* ASYNC_REG = "TRUE" *) reg [2:0] ap_s = 3'd0;
    always @(posedge l_clk) ap_s <= {ap_s[1:0], ap_tog};
    wire l_apply = ap_s[2] ^ ap_s[1];
    assign l_ap_ack = ap_s[2];
    reg        f_iq = 1'b0;
    reg [1:0]  f_fmt = 2'd1;
    reg [4:0]  f_sh = 5'd8;
    reg [11:0] f_spm1 = 12'd2047;       // campioni per pacchetto - 1

    // passaggi di proprieta' delle due meta' del buffer: richiesta (l_clk) e restituzione (clk), a toggle
    reg  [1:0] iq_req = 2'b00;
    reg  [1:0] iq_ack = 2'b00;          // dominio clk
    (* ASYNC_REG = "TRUE" *) reg [1:0] ia0_s = 2'd0, ia1_s = 2'd0;
    always @(posedge l_clk) begin
        ia0_s <= {ia0_s[0], iq_ack[0]};
        ia1_s <= {ia1_s[0], iq_ack[1]};
    end
    wire [1:0] iq_free = {iq_req[1] == ia1_s[1], iq_req[0] == ia0_s[1]};

    function [15:0] sat16(input signed [24:0] x);
        sat16 = (x > 25'sd32767) ? 16'h7FFF : (x < -25'sd32768) ? 16'h8000 : x[15:0];
    endfunction
    function [11:0] sat12(input signed [24:0] x);
        sat12 = (x > 25'sd2047) ? 12'h7FF : (x < -25'sd2048) ? 12'h800 : x[11:0];
    endfunction
    function [7:0] sat8(input signed [24:0] x);
        sat8 = (x > 25'sd127) ? 8'h7F : (x < -25'sd128) ? 8'h80 : x[7:0];
    endfunction

    // F0: presa del campione  F1: arrotondamento e scorrimento  F2: saturazione e formato  F3: impacchettamento
    reg               v0 = 1'b0, v1 = 1'b0, v2 = 1'b0;
    reg signed [24:0] xi0 = 25'sd0, xq0 = 25'sd0, ri1 = 25'sd0, rq1 = 25'sd0;
    reg [63:0]        smp2 = 64'd0;     // campione nei byte bassi, il resto a zero
    wire signed [24:0] rnd1 = (f_sh == 5'd0) ? 25'sd0 : (25'sd1 <<< (f_sh - 5'd1));

    reg [63:0]  abuf = 64'd0;           // byte accumulati (abyt validi, gli altri a zero)
    reg [2:0]   abyt = 3'd0;
    reg [11:0]  pcnt = 12'd0;           // campione nel pacchetto
    reg [9:0]   widx = 10'd0;           // parola nel pacchetto
    reg         ih = 1'b0;              // meta' del buffer in uso
    reg         disc = 1'b0;            // pacchetto in corso scartato (meta' non libera all'inizio)
    reg [63:0]  scnt = 64'd0;           // campioni dall'APPLY
    reg [31:0]  idrop = 32'd0;          // pacchetti scartati non ancora riportati
    reg [63:0]  ts0 = 64'd0, ts1 = 64'd0;
    reg [31:0]  dr0 = 32'd0, dr1 = 32'd0;
    (* ram_style = "block" *) reg [63:0] iq_ram [0:2047];
    reg         iq_we = 1'b0;
    reg [10:0]  iq_wa = 11'd0;
    reg [63:0]  iq_wd = 64'd0;

    wire [3:0]   bpsb  = (f_fmt == 2'd0) ? 4'd2 : (f_fmt == 2'd1) ? 4'd4 : (f_fmt == 2'd2) ? 4'd8 : 4'd3;
    wire [127:0] cat   = {64'd0, abuf} | ({64'd0, smp2} << {abyt, 3'b000});
    wire [3:0]   nbyt  = {1'b0, abyt} + bpsb;
    wire         emit  = nbyt[3];                 // 8 byte o piu': esce una parola
    wire         pstart = v2 & (pcnt == 12'd0);
    wire         plast  = v2 & (pcnt == f_spm1);
    wire         cdisc  = pstart ? ~iq_free[ih] : disc;

    always @(posedge l_clk) begin
        // F0
        v0  <= s_valid & f_iq & ~l_apply;
        xi0 <= {s_data[47], s_data[47:24]};
        xq0 <= {s_data[23], s_data[23:0]};
        // F1
        v1  <= v0 & ~l_apply;
        if (f_fmt == 2'd2) begin
            ri1 <= xi0; rq1 <= xq0;
        end else begin
            ri1 <= (xi0 + rnd1) >>> f_sh;
            rq1 <= (xq0 + rnd1) >>> f_sh;
        end
        // F2
        v2 <= v1 & ~l_apply;
        case (f_fmt)
        2'd0:    smp2 <= {48'd0, sat8(rq1), sat8(ri1)};
        2'd1:    smp2 <= {32'd0, sat16(rq1), sat16(ri1)};
        2'd2:    smp2 <= {{7{rq1[24]}}, rq1, {7{ri1[24]}}, ri1};
        default: smp2 <= {40'd0, sat12(rq1), sat12(ri1)};
        endcase
        // F3
        iq_we <= 1'b0;
        if (l_apply) begin
            f_iq <= 1'b0;
            abuf <= 64'd0; abyt <= 3'd0; pcnt <= 12'd0; widx <= 10'd0; disc <= 1'b0;
            scnt <= 64'd0; idrop <= 32'd0;
        end else if (v2) begin
            scnt <= scnt + 64'd1;
            if (pstart) begin
                disc <= ~iq_free[ih];
                if (iq_free[ih]) begin
                    if (ih) begin ts1 <= scnt; dr1 <= idrop; end
                    else    begin ts0 <= scnt; dr0 <= idrop; end
                    idrop <= 32'd0;
                end
            end
            if (emit) begin
                iq_we <= ~cdisc;
                iq_wa <= {ih, widx};
                iq_wd <= cat[63:0];
                abuf  <= cat[127:64];
                widx  <= widx + 10'd1;
            end else begin
                abuf  <= cat[63:0];
            end
            abyt <= nbyt[2:0];
            if (plast) begin
                pcnt <= 12'd0;
                widx <= 10'd0;
                if (cdisc) begin
                    idrop <= idrop + 32'd1;
                end else begin
                    iq_req[ih] <= ~iq_req[ih];
                    ih <= ~ih;
                end
            end else begin
                pcnt <= pcnt + 12'd1;
            end
        end
        if (l_apply) begin
            f_iq <= r_iq; f_fmt <= r_fmt; f_sh <= r_sh;
            case (r_fmt)
            2'd0:    f_spm1 <= (12'd4 << r_lw_c) - 12'd1;
            2'd1:    f_spm1 <= (12'd2 << r_lw_c) - 12'd1;
            2'd2:    f_spm1 <= (12'd1 << r_lw_c) - 12'd1;
            default: f_spm1 <= (12'd2 << r_lw_c) - 12'd1;
            endcase
            l_rsel <= rsel;
        end
    end
    always @(posedge l_clk) if (iq_we) iq_ram[iq_wa] <= iq_wd;

    // ==================================================================
    // Dominio clk: scrittura dei pacchetti nel buffer circolare
    // ==================================================================
    (* ASYNC_REG = "TRUE" *) reg [1:0] iq0_s = 2'd0, iq1_s = 2'd0;
    always @(posedge clk) begin
        iq0_s <= {iq0_s[0], iq_req[0]};
        iq1_s <= {iq1_s[0], iq_req[1]};
    end
    wire [1:0] iq_pend = {iq1_s[1] != iq_ack[1], iq0_s[1] != iq_ack[0]};
    reg        sh_nx = 1'b0;            // prossima meta' da servire

    localparam S_IDLE = 3'd0, S_CHK = 3'd1, S_FILL = 3'd2, S_AW = 3'd3, S_W = 3'd4, S_B = 3'd5, S_END = 3'd6,
               S_HDR = 3'd7;
    reg [2:0]  st = S_IDLE;
    reg [63:0] c_ts;                    // metadati copiati dal dominio l_clk (solo registri sul percorso)
    reg        p_h;                     // meta' in corso
    reg [12:0] p_len;                   // parole totali (intestazione compresa)
    reg [12:0] p_w;                     // parola corrente
    reg [31:0] p_lb;                    // byte totali
    reg [31:0] p_off;                   // offset di scrittura (byte, totale)
    reg [31:0] p_dr;                    // pacchetti scartati nel dominio l_clk riportati da questo pacchetto
    reg [31:0] iq_sd = 32'd0;           // scartati qui (buffer pieno) non ancora riportati
    reg [4:0]  b_len, b_fi, b_wi;
    reg        f_pipe = 1'b0, f_hdr;
    reg [4:0]  f_fi;
    reg [63:0] f_hw;
    reg [63:0] bb [0:15];
    reg [63:0] w0, w1, w2, w3;
    reg [63:0] iq_q;
    reg [12:0] iqw = 13'd1024;          // parole di dati per pacchetto (configurazione applicata)
    reg [12:0] iqs = 13'd2048;          // campioni per pacchetto
    wire [31:0] rsize = 32'd1 << r_rl;
    wire [31:0] rmask = rsize - 32'd1;
    wire [31:0] used  = wp - rp;
    wire [12:0] pw_fill = p_w + {8'd0, b_fi};
    wire [12:0] dw      = pw_fill - 13'd4;
    wire [31:0] p_addr  = r_base + (p_off & rmask);
    wire [4:0]  to_bnd  = 5'd16 - {1'b0, p_off[6:3]};      // parole fino al confine di 128 byte
    wire [12:0] remw    = p_len - p_w;
    assign m_wdata  = bb[b_wi[3:0]];
    assign m_wlast  = (b_wi == b_len - 5'd1);
    assign m_bready = (st == S_B);
    assign wr_busy  = (st != S_IDLE) | (|iq_pend);

    always @(posedge clk)
        iq_q <= iq_ram[{p_h, dw[9:0]}];

    always @(posedge clk) begin
        if (!rstn) begin
            st <= S_IDLE; m_awvalid <= 1'b0; m_wvalid <= 1'b0; f_pipe <= 1'b0;
            wp <= 32'd0; seq <= 32'd0; pkts <= 32'd0; iq_drop <= 32'd0; iq_pkts <= 32'd0;
            axi_err <= 1'b0; rst_pend <= 1'b0; sh_nx <= 1'b0; iq_sd <= 32'd0;
            iq_ack <= {iq1_s[1], iq0_s[1]};
        end else begin
            f_pipe <= 1'b0;
            case (st)
            S_IDLE: begin
                if (rst_pend) begin
                    wp <= 32'd0; seq <= 32'd0; pkts <= 32'd0; iq_drop <= 32'd0; iq_pkts <= 32'd0;
                    axi_err <= 1'b0; rst_pend <= 1'b0; iq_sd <= 32'd0;
                end else if (iq_pend[sh_nx]) begin
                    p_w <= 13'd0; p_off <= wp;
                    p_h <= sh_nx;
                    p_dr <= sh_nx ? dr1 : dr0;
                    c_ts <= sh_nx ? ts1 : ts0;
                    st <= S_HDR;
                end
            end
            S_HDR: begin
                p_len <= iqw + 13'd4; p_lb <= {16'd0, iqw, 3'd0} + 32'd32;
                w0 <= {{16'd0, iqw, 3'd0} + 32'd32, 7'd0, (p_dr + iq_sd) != 32'd0, 8'd1, 16'h534C};
                w1 <= {p_dr + iq_sd, seq};
                w2 <= c_ts;
                w3 <= {19'd0, iqs, 4'd0, a_lw, 3'd0, a_src, 3'd0, a_sh, 6'd0, a_fmt};
                st <= S_CHK;
            end
            S_CHK: begin
                if (rsize - used < p_lb) begin
                    // buffer pieno: pacchetto scartato
                    iq_drop <= iq_drop + 32'd1 + p_dr; iq_sd <= w1[63:32] + 32'd1;
                    iq_ack[p_h] <= ~iq_ack[p_h]; sh_nx <= ~sh_nx;
                    st <= S_IDLE;
                end else begin
                    b_len <= (remw < {8'd0, to_bnd}) ? remw[4:0] : to_bnd;
                    b_fi <= 5'd0;
                    st <= S_FILL;
                end
            end
            S_FILL: begin
                // una parola per ciclo: intestazione dai registri, dati dalla BRAM (latenza 1)
                f_pipe <= 1'b1; f_fi <= b_fi; f_hdr <= (pw_fill < 13'd4);
                case (pw_fill[1:0])
                2'd0: f_hw <= w0; 2'd1: f_hw <= w1; 2'd2: f_hw <= w2; default: f_hw <= w3;
                endcase
                if (b_fi == b_len - 5'd1) begin
                    st <= S_AW;
                end
                b_fi <= b_fi + 5'd1;
            end
            S_AW: begin
                if (!m_awvalid) begin
                    m_awvalid <= 1'b1; m_awaddr <= p_addr; m_awlen <= b_len[3:0] - 4'd1;
                end else if (m_awready) begin
                    m_awvalid <= 1'b0;
                    m_wvalid <= 1'b1; b_wi <= 5'd0;
                    st <= S_W;
                end
            end
            S_W: begin
                if (m_wready) begin
                    if (m_wlast) begin
                        m_wvalid <= 1'b0;
                        st <= S_B;
                    end
                    b_wi <= b_wi + 5'd1;
                end
            end
            S_B: begin
                if (m_bvalid) begin
                    if (m_bresp != 2'b00) axi_err <= 1'b1;
                    p_w <= p_w + {8'd0, b_len};
                    p_off <= p_off + {24'd0, b_len, 3'd0};
                    st <= S_END;
                end
            end
            S_END: begin
                if (p_w == p_len) begin
                    wp <= wp + p_lb; seq <= seq + 32'd1; pkts <= pkts + 32'd1;
                    iq_pkts <= iq_pkts + 32'd1; iq_drop <= iq_drop + p_dr; iq_sd <= 32'd0;
                    iq_ack[p_h] <= ~iq_ack[p_h]; sh_nx <= ~sh_nx;
                    st <= S_IDLE;
                end else begin
                    b_len <= (remw < {8'd0, to_bnd}) ? remw[4:0] : to_bnd;
                    b_fi <= 5'd0;
                    st <= S_FILL;
                end
            end
            default: st <= S_IDLE;
            endcase

            // APPLY: configurazione per le intestazioni
            if (bus_wr && sel && idx == 10'h003) begin
                if (bus_wdata[0]) begin
                    ap_tog <= ~ap_tog;
                    a_fmt <= r_fmt; a_sh <= r_sh; a_src <= rsel; a_lw <= r_lw_c;
                    case (r_fmt)
                    2'd0:    begin iqw <= 13'd1 << r_lw_c; iqs <= 13'd4 << r_lw_c; end
                    2'd1:    begin iqw <= 13'd1 << r_lw_c; iqs <= 13'd2 << r_lw_c; end
                    2'd2:    begin iqw <= 13'd1 << r_lw_c; iqs <= 13'd1 << r_lw_c; end
                    default: begin iqw <= 13'd3 << (r_lw_c - 4'd2); iqs <= 13'd2 << r_lw_c; end
                    endcase
                end
                if (bus_wdata[1]) rst_pend <= 1'b1;
            end
        end
    end
    always @(posedge clk) if (f_pipe) bb[f_fi[3:0]] <= f_hdr ? f_hw : iq_q;

    always @(posedge clk)
        r_lw_c <= (r_lw < 4'd6) ? 4'd6 : (r_lw > 4'd10) ? 4'd10 : r_lw;

    // bus registri
    always @(posedge clk) begin
        if (!rstn) begin
            bus_ack <= 1'b0; r_iq <= 1'b0; r_fmt <= 2'd1; r_sh <= 5'd8; r_lw <= 4'd10;
            r_base <= 32'h3E000000; r_rl <= 5'd25; rp <= 32'd0;
        end else begin
            bus_ack <= 1'b0;
            if (bus_wr && sel) begin
                bus_ack <= 1'b1;
                case (idx)
                10'h002: begin r_iq <= bus_wdata[0]; r_fmt <= bus_wdata[3:2];
                               r_sh <= bus_wdata[8:4]; r_lw <= bus_wdata[15:12]; end
                10'h005: r_base <= {bus_wdata[31:12], 12'd0};
                10'h006: r_rl <= (bus_wdata[4:0] < 5'd15) ? 5'd15 : (bus_wdata[4:0] > 5'd28) ? 5'd28 : bus_wdata[4:0];
                10'h008: rp <= bus_wdata;
                default: ;
                endcase
            end
            if (bus_rd && sel) begin
                bus_ack <= 1'b1;
                case (idx)
                10'h000: bus_rdata <= 32'h53545230;
                10'h001: bus_rdata <= 32'h00000003;
                10'h002: bus_rdata <= {16'd0, r_lw, 3'd0, r_sh, r_fmt, 1'b0, r_iq};
                10'h005: bus_rdata <= r_base;
                10'h006: bus_rdata <= {27'd0, r_rl};
                10'h007: bus_rdata <= wp;
                10'h008: bus_rdata <= rp;
                10'h009: bus_rdata <= {28'd0, rst_pend, axi_err, wr_busy, ap_busy};
                10'h00A: bus_rdata <= pkts;
                10'h00B: bus_rdata <= iq_drop;
                10'h00D: bus_rdata <= iq_pkts;
                10'h3FE: bus_rdata <= 32'h00000003;
                10'h3FF: bus_rdata <= STR_CAPS;
                default: bus_rdata <= 32'd0;
                endcase
            end
        end
    end
endmodule
