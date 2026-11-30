// lsdr_stream.v - streaming verso la DDR: campioni I/Q (destinazione 2 del router) e tracce dell'FFT,
// in pacchetti scritti in un buffer circolare in DDR tramite la porta S_AXI_HP0 (AXI3, 64 bit, dominio clk).
// Il firmware legge la posizione di scrittura (WP), passa i dati all'USB e aggiorna la posizione di lettura (RP).
//
// Registri (pagina 0x05000, accesso a 32 bit):
//   0x000 ID        RO  0x53545230 "STR0"
//   0x004 VERSION   RO  2  (2: doppio buffer delle tracce, una traccia per blocco anche a span stretti)
//   0x008 CTRL      RW  [0] I/Q attivo  [1] tracce attive  [3:2] formato I/Q: 0 = 8+8 bit, 1 = 16+16 bit, 2 = 32+32
//                       bit (24 bit estesi)  [8:4] scorrimento a destra con arrotondamento e saturazione (8/16 bit)
//                       [15:12] log2 parole da 64 bit per pacchetto I/Q (6..10: 512 B .. 8 KB)
//   0x00C APPLY     WO  [0]=1: applica CTRL, TR_DECIM e la sorgente del router (DST_SEL_2); i contatori dei campioni
//                       ripartono da 0  [1]=1: azzera il buffer (WP, numeri di sequenza e contatori) appena la
//                       scrittura e' ferma
//   0x010 TR_DECIM  RW  [15:0] M: una traccia ogni M blocchi calcolati (0 vale 1)
//   0x014 RING_BASE RW  indirizzo DDR del buffer (allineato a 4 KB)
//   0x018 RING_LOG2 RW  [4:0] dimensione del buffer 2^k byte (15..28)
//   0x01C WP        RO  byte scritti in totale (mod 2^32); offset nel buffer = WP mod dimensione
//   0x020 RP        RW  byte letti in totale (scritto dal firmware); spazio libero = dimensione - (WP - RP)
//   0x024 STATUS    RO  [0] APPLY in corso  [1] scrittura in corso o pacchetti in attesa  [2] errore AXI (persistente
//                       fino all'azzeramento)  [3] azzeramento in attesa
//   0x028 PKTS      RO  pacchetti scritti
//   0x02C IQ_DROP   RO  pacchetti I/Q scartati (buffer pieno)
//   0x030 TR_DROP   RO  tracce scartate (buffer pieno o tracce troppo ravvicinate)
//   0x034 IQ_PKTS   RO  pacchetti I/Q scritti
//   0x038 TR_PKTS   RO  pacchetti traccia scritti
//   0xFF8 VERSION   RO  come 0x004
//   0xFFC CAPS      RO  [0] I/Q [1] tracce [2] doppio buffer tracce [6:4] formati (8, 16, 32 bit) [11:8] log2 parole
//                       minimo [15:12] massimo [20:16] log2 buffer DDR massimo
//
// Pacchetto (parole da 64 bit, little endian), intestazione di 4 parole:
//   w0 [15:0] 0x534C "LS"  [23:16] tipo (1 = I/Q, 2 = traccia)  [31:24] flag ([0] pacchetti persi prima di questo)
//      [63:32] lunghezza totale in byte (intestazione compresa)
//   w1 [31:0] numero di sequenza (pacchetti scritti nel buffer)  [63:32] pacchetti di questa sorgente persi prima
//   I/Q:     w2 indice (64 bit) del primo campione dall'APPLY; w3 [7:0] formato [15:8] scorrimento [20:16] sorgente
//            [27:24] log2 parole  [63:32] campioni nel pacchetto. Dati: campioni consecutivi {Q, I}, I nei bit bassi.
//   traccia: w2 [31:0] blocco FFT  [47:32] blocchi accumulati  w3 [3:0] log2 N [6:4] modo  [63:32] N.
//            Dati: N valori a 16 bit (1/256 dB) in ordine naturale dei bin, il bin 0 nei bit bassi della parola 0.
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
    output reg  [4:0]  l_rsel = 5'd0,  // sorgente applicata (dominio fclk, quasi statica)

    input  wire        l_clk,
    input  wire        s_valid,        // destinazione 2 del router
    input  wire [47:0] s_data,
    input  wire        fclk,
    input  wire        fce,

    input  wire        t_v,            // traccia (dominio fclk, da lsdr_fft_trace)
    input  wire        t_first,
    input  wire        t_last,
    input  wire [12:0] t_ad,
    input  wire [15:0] t_d,
    input  wire [15:0] t_n,
    input  wire [2:0]  t_mode,
    input  wire [31:0] t_blk,
    input  wire [3:0]  t_l2n,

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

    // ==================================================================
    // Dominio clk: registri
    // ==================================================================
    reg        r_iq = 1'b0, r_tr = 1'b0;
    reg [1:0]  r_fmt = 2'd1;
    reg [4:0]  r_sh = 5'd8;
    reg [3:0]  r_lw = 4'd10;
    reg [15:0] r_m = 16'd1;
    reg [15:0] r_m_c = 16'd1;           // r_m con 0 -> 1, registrato: verso fclk solo da registro a registro
    reg [3:0]  r_lw_c = 4'd10;          // r_lw limitato a 6..10, registrato
    reg [31:0] r_base = 32'h3E000000;
    reg [4:0]  r_rl = 5'd25;
    reg [31:0] rp = 32'd0, wp = 32'd0;
    reg        ap_tog = 1'b0, rst_pend = 1'b0, axi_err = 1'b0;
    reg [1:0]  a_fmt = 2'd1;            // configurazione applicata (per le intestazioni)
    reg [4:0]  a_sh = 5'd8, a_src = 5'd0;
    reg [3:0]  a_lw = 4'd10;
    reg [31:0] pkts = 32'd0, iq_drop = 32'd0, tr_drop = 32'd0, iq_pkts = 32'd0, tr_pkts = 32'd0, seq = 32'd0;

    wire f_ap_ack;
    (* ASYNC_REG = "TRUE" *) reg [2:0] apk_s = 3'd0;
    always @(posedge clk) apk_s <= {apk_s[1:0], f_ap_ack};
    wire ap_busy = (ap_tog != apk_s[2]);
    wire wr_busy;

    // ==================================================================
    // Dominio l_clk -> fclk: registro d'attesa del campione (come in lsdr_fft)
    // ==================================================================
    reg        hv = 1'b0;
    reg [47:0] hd = 48'd0;
    always @(posedge l_clk) begin
        if (s_valid) begin
            hv <= 1'b1;
            hd <= s_data;
        end else if (fce) begin
            hv <= 1'b0;
        end
    end

    // ==================================================================
    // Dominio fclk: configurazione, impacchettamento I/Q, cattura delle tracce
    // ==================================================================
    (* ASYNC_REG = "TRUE" *) reg [2:0] ap_s = 3'd0;
    always @(posedge fclk) ap_s <= {ap_s[1:0], ap_tog};
    wire f_apply = ap_s[2] ^ ap_s[1];
    assign f_ap_ack = ap_s[2];
    reg        f_iq = 1'b0, f_tr = 1'b0;
    reg [1:0]  f_fmt = 2'd1;
    reg [4:0]  f_sh = 5'd8;
    reg [3:0]  f_lw = 4'd10;
    reg [15:0] f_m = 16'd1;

    // passaggi di proprieta' dei buffer: richiesta (fclk) e restituzione (clk), con codice a toggle
    reg  [1:0] iq_req = 2'b00;
    reg  [1:0] tr_req = 2'b00;
    reg  [1:0] iq_ack = 2'b00;          // dominio clk
    reg  [1:0] tr_ack = 2'b00;
    (* ASYNC_REG = "TRUE" *) reg [1:0] ia0_s = 2'd0, ia1_s = 2'd0, ta0_s = 2'd0, ta1_s = 2'd0;
    always @(posedge fclk) begin
        ia0_s <= {ia0_s[0], iq_ack[0]};
        ia1_s <= {ia1_s[0], iq_ack[1]};
        ta0_s <= {ta0_s[0], tr_ack[0]};
        ta1_s <= {ta1_s[0], tr_ack[1]};
    end
    wire [1:0] iq_free = {iq_req[1] == ia1_s[1], iq_req[0] == ia0_s[1]};
    wire [1:0] tr_free = {tr_req[1] == ta1_s[1], tr_req[0] == ta0_s[1]};

    // ---- I/Q: formato (F1, F2) e impacchettamento (F3) ----
    reg               v1 = 1'b0, v2 = 1'b0;
    reg signed [24:0] ri1, rq1;
    reg [63:0]        smp2;
    wire signed [24:0] rnd1 = (f_sh == 5'd0) ? 25'sd0 : (25'sd1 <<< (f_sh - 5'd1));
    reg               v0 = 1'b0;
    reg signed [24:0] xi0 = 25'sd0, xq0 = 25'sd0;     // F0: campione registrato nel dominio fclk
    function [15:0] sat16(input signed [24:0] x);
        sat16 = (x > 25'sd32767) ? 16'h7FFF : (x < -25'sd32768) ? 16'h8000 : x[15:0];
    endfunction
    function [7:0] sat8(input signed [24:0] x);
        sat8 = (x > 25'sd127) ? 8'h7F : (x < -25'sd128) ? 8'h80 : x[7:0];
    endfunction

    reg [63:0] acc = 64'd0;
    reg [1:0]  kk = 2'd0;               // campione nella parola
    reg [9:0]  widx = 10'd0;            // parola nel pacchetto
    reg        ih = 1'b0;               // meta' del buffer in uso
    reg        in_pkt = 1'b0, disc = 1'b0;
    reg [63:0] scnt = 64'd0;            // campioni dall'APPLY
    reg [31:0] idrop = 32'd0;           // pacchetti scartati non ancora riportati
    reg [63:0] ts0 = 64'd0, ts1 = 64'd0;
    reg [31:0] dr0 = 32'd0, dr1 = 32'd0;
    (* ram_style = "block" *) reg [63:0] iq_ram [0:2047];
    reg        iq_we = 1'b0;
    reg [10:0] iq_wa;
    reg [63:0] iq_wd;

    wire [1:0] kmax  = (f_fmt == 2'd0) ? 2'd3 : (f_fmt == 2'd1) ? 2'd1 : 2'd0;
    wire [9:0] wlast = (10'd1 << f_lw) - 10'd1;
    reg  [63:0] accn;
    always @(*) begin
        accn = acc;
        case (f_fmt)
        2'd0:    accn[16 * kk +: 16] = smp2[15:0];
        2'd1:    accn[32 * kk[0] +: 32] = smp2[31:0];
        default: accn = smp2;
        endcase
    end
    wire pstart = v2 & (kk == 2'd0) & (widx == 10'd0) & ~in_pkt;
    wire wdone  = v2 & (kk == kmax);

    always @(posedge fclk) begin
        // F0: presa del campione (unico percorso l_clk -> fclk: solo registri)
        v0  <= hv & f_iq & ~f_apply;
        xi0 <= {hd[47], hd[47:24]};
        xq0 <= {hd[23], hd[23:0]};
        // F1: arrotondamento e scorrimento
        v1  <= v0 & ~f_apply;
        ri1 <= (xi0 + rnd1) >>> f_sh;
        rq1 <= (xq0 + rnd1) >>> f_sh;
        if (f_fmt == 2'd2) begin ri1 <= xi0; rq1 <= xq0; end
        // F2: saturazione
        v2 <= v1 & ~f_apply;
        case (f_fmt)
        2'd0:    smp2 <= {48'd0, sat8(rq1), sat8(ri1)};
        2'd1:    smp2 <= {32'd0, sat16(rq1), sat16(ri1)};
        default: smp2 <= {{7{rq1[24]}}, rq1, {7{ri1[24]}}, ri1};
        endcase
        // F3: impacchettamento
        iq_we <= 1'b0;
        if (f_apply) begin
            f_iq <= 1'b0; f_tr <= 1'b0;
            kk <= 2'd0; widx <= 10'd0; in_pkt <= 1'b0; disc <= 1'b0; scnt <= 64'd0; idrop <= 32'd0;
        end else if (v2) begin
            scnt <= scnt + 64'd1;
            if (pstart) begin
                in_pkt <= 1'b1;
                disc   <= ~iq_free[ih];
                if (iq_free[ih]) begin
                    if (ih) begin ts1 <= scnt; dr1 <= idrop; end
                    else    begin ts0 <= scnt; dr0 <= idrop; end
                    idrop <= 32'd0;
                end
            end
            if (wdone) begin
                kk <= 2'd0;
                acc <= 64'd0;
                iq_we <= ~(pstart ? ~iq_free[ih] : disc);
                iq_wa <= {ih, widx};
                iq_wd <= accn;
                if (widx == wlast) begin
                    widx <= 10'd0;
                    in_pkt <= 1'b0;
                    if (pstart ? ~iq_free[ih] : disc) begin
                        idrop <= idrop + 32'd1;
                    end else begin
                        iq_req[ih] <= ~iq_req[ih];
                        ih <= ~ih;
                    end
                end else begin
                    widx <= widx + 10'd1;
                end
            end else begin
                kk <= kk + 2'd1;
                acc <= accn;
            end
        end
        if (f_apply) begin
            f_iq <= r_iq; f_tr <= r_tr; f_fmt <= r_fmt; f_sh <= r_sh;
            f_lw <= r_lw_c;
            f_m  <= r_m_c;
            l_rsel <= rsel;
        end
    end
    always @(posedge fclk) if (iq_we) iq_ram[iq_wa] <= iq_wd;

    // ---- tracce: una ogni M blocchi, in ordine naturale, in due meta' alternate ----
    // Mentre una meta' viene scritta in DDR l'altra raccoglie la traccia successiva: a span stretti i bin di un
    // blocco arrivano distribuiti su tutto il blocco e la traccia dopo comincia subito.
    reg [15:0] tdc = 16'd0;
    reg        tcap = 1'b0;
    reg        th = 1'b0;               // meta' in raccolta (o la prossima)
    reg [31:0] tdrop = 32'd0;
    reg [31:0] tm_dr0 = 32'd0, tm_dr1 = 32'd0, tm_blk0 = 32'd0, tm_blk1 = 32'd0;
    reg [15:0] tm_n0 = 16'd0, tm_n1 = 16'd0;
    reg [2:0]  tm_mode0 = 3'd0, tm_mode1 = 3'd0;
    reg [3:0]  tm_l2n0 = 4'd6, tm_l2n1 = 4'd6;
    wire       tsel   = t_v & t_first & f_tr & (tdc == f_m - 16'd1);
    wire       tstart = tsel & tr_free[th] & ~tcap;
    wire       twr    = t_v & (tcap | tstart);
    (* ram_style = "block" *) reg [15:0] tb0 [0:4095];
    (* ram_style = "block" *) reg [15:0] tb1 [0:4095];
    (* ram_style = "block" *) reg [15:0] tb2 [0:4095];
    (* ram_style = "block" *) reg [15:0] tb3 [0:4095];
    always @(posedge fclk) begin
        if (twr) case (t_ad[1:0])
            2'd0: tb0[{th, t_ad[12:2]}] <= t_d;
            2'd1: tb1[{th, t_ad[12:2]}] <= t_d;
            2'd2: tb2[{th, t_ad[12:2]}] <= t_d;
            default: tb3[{th, t_ad[12:2]}] <= t_d;
        endcase
    end
    always @(posedge fclk) begin
        if (f_apply) begin
            tdc <= 16'd0; tcap <= 1'b0; tdrop <= 32'd0;
        end else begin
            if (t_v & t_first & f_tr)
                tdc <= (tdc == f_m - 16'd1) ? 16'd0 : tdc + 16'd1;
            if (tsel & ~tstart)
                tdrop <= tdrop + 32'd1;
            if (tstart) begin
                tcap <= 1'b1;
                if (th) begin tm_blk1 <= t_blk; tm_n1 <= t_n; tm_mode1 <= t_mode; tm_l2n1 <= t_l2n; tm_dr1 <= tdrop; end
                else    begin tm_blk0 <= t_blk; tm_n0 <= t_n; tm_mode0 <= t_mode; tm_l2n0 <= t_l2n; tm_dr0 <= tdrop; end
                tdrop <= 32'd0;
            end
            if (twr & t_last) begin
                tcap <= 1'b0;
                tr_req[th] <= ~tr_req[th];
                th <= ~th;
            end
        end
    end

    // ==================================================================
    // Dominio clk: scrittura dei pacchetti nel buffer circolare
    // ==================================================================
    (* ASYNC_REG = "TRUE" *) reg [1:0] iq0_s = 2'd0, iq1_s = 2'd0, tq0_s = 2'd0, tq1_s = 2'd0;
    always @(posedge clk) begin
        iq0_s <= {iq0_s[0], iq_req[0]};
        iq1_s <= {iq1_s[0], iq_req[1]};
        tq0_s <= {tq0_s[0], tr_req[0]};
        tq1_s <= {tq1_s[0], tr_req[1]};
    end
    wire [1:0] iq_pend = {iq1_s[1] != iq_ack[1], iq0_s[1] != iq_ack[0]};
    wire [1:0] trp_v   = {tq1_s[1] != tr_ack[1], tq0_s[1] != tr_ack[0]};
    reg        th_nx = 1'b0;            // prossima meta' traccia da servire
    wire       tr_pend = trp_v[th_nx];
    reg        sh_nx = 1'b0;            // prossima meta' I/Q da servire
    reg        last_iq = 1'b0;          // ultimo pacchetto servito: I/Q

    localparam S_IDLE = 3'd0, S_CHK = 3'd1, S_FILL = 3'd2, S_AW = 3'd3, S_W = 3'd4, S_B = 3'd5, S_END = 3'd6,
               S_HDR = 3'd7;
    reg [2:0]  st = S_IDLE;
    reg [63:0] c_ts;                    // metadati copiati dal dominio fclk (solo registri sul percorso)
    reg [31:0] c_blk;
    reg [15:0] c_n;
    reg [2:0]  c_mode;
    reg [3:0]  c_l2n;
    reg        p_tr;                    // pacchetto in corso: 0 = I/Q, 1 = traccia
    reg        p_h;                     // meta' I/Q o traccia
    reg [12:0] p_len;                   // parole totali (intestazione compresa)
    reg [12:0] p_w;                     // parola corrente
    reg [31:0] p_lb;                    // byte totali
    reg [31:0] p_off;                   // offset di scrittura (byte, totale)
    reg [31:0] p_dr;                    // pacchetti scartati nel dominio fclk riportati da questo pacchetto
    reg [31:0] iq_sd = 32'd0, tr_sd = 32'd0;   // scartati qui (buffer pieno) non ancora riportati
    reg [4:0]  b_len, b_fi, b_wi;
    reg        f_pipe = 1'b0, f_hdr;
    reg [4:0]  f_fi;
    reg [63:0] f_hw;
    reg [63:0] bb [0:15];
    reg [63:0] w0, w1, w2, w3;
    reg [63:0] iq_q;
    reg [15:0] t0q, t1q, t2q, t3q;
    wire [31:0] rsize = 32'd1 << r_rl;
    wire [31:0] rmask = rsize - 32'd1;
    wire [31:0] used  = wp - rp;
    wire [12:0] trw   = 13'd1 << (c_l2n - 4'd2);         // parole di dati di una traccia (N/4)
    wire [12:0] iqw   = 13'd1 << a_lw;
    wire [12:0] pw_fill = p_w + {8'd0, b_fi};
    wire [12:0] dw      = pw_fill - 13'd4;
    wire [31:0] p_addr  = r_base + (p_off & rmask);
    wire [4:0]  to_bnd  = 5'd16 - {1'b0, p_off[6:3]};      // parole fino al confine di 128 byte
    wire [12:0] remw    = p_len - p_w;
    assign m_wdata  = bb[b_wi[3:0]];
    assign m_wlast  = (b_wi == b_len - 5'd1);
    assign m_bready = (st == S_B);
    assign wr_busy  = (st != S_IDLE) | (|iq_pend) | (|trp_v);

    always @(posedge clk) begin
        iq_q <= iq_ram[{p_h, dw[9:0]}];
        t0q  <= tb0[{p_h, dw[10:0]}]; t1q <= tb1[{p_h, dw[10:0]}];
        t2q  <= tb2[{p_h, dw[10:0]}]; t3q <= tb3[{p_h, dw[10:0]}];
    end

    always @(posedge clk) begin
        if (!rstn) begin
            st <= S_IDLE; m_awvalid <= 1'b0; m_wvalid <= 1'b0; f_pipe <= 1'b0;
            wp <= 32'd0; seq <= 32'd0; pkts <= 32'd0; iq_drop <= 32'd0; tr_drop <= 32'd0;
            iq_pkts <= 32'd0; tr_pkts <= 32'd0; axi_err <= 1'b0; rst_pend <= 1'b0; sh_nx <= 1'b0;
            iq_sd <= 32'd0; tr_sd <= 32'd0;
            iq_ack <= {iq1_s[1], iq0_s[1]}; tr_ack <= {tq1_s[1], tq0_s[1]}; th_nx <= 1'b0;
        end else begin
            // dati delle parole richieste nel ciclo precedente
            f_pipe <= 1'b0;
            case (st)
            S_IDLE: begin
                if (rst_pend) begin
                    wp <= 32'd0; seq <= 32'd0; pkts <= 32'd0; iq_drop <= 32'd0; tr_drop <= 32'd0;
                    iq_pkts <= 32'd0; tr_pkts <= 32'd0; axi_err <= 1'b0; rst_pend <= 1'b0;
                    iq_sd <= 32'd0; tr_sd <= 32'd0;
                end else if (iq_pend[sh_nx] && !(tr_pend && last_iq)) begin
                    last_iq <= 1'b1;
                    p_w <= 13'd0; p_off <= wp;
                    p_tr <= 1'b0; p_h <= sh_nx;
                    p_dr <= sh_nx ? dr1 : dr0;
                    c_ts <= sh_nx ? ts1 : ts0;
                    st <= S_HDR;
                end else if (tr_pend) begin
                    last_iq <= 1'b0;                // alternanza: una traccia dopo un pacchetto I/Q
                    p_w <= 13'd0; p_off <= wp;
                    p_tr <= 1'b1; p_h <= th_nx;
                    p_dr  <= th_nx ? tm_dr1 : tm_dr0;
                    c_blk <= th_nx ? tm_blk1 : tm_blk0;  c_n   <= th_nx ? tm_n1 : tm_n0;
                    c_mode <= th_nx ? tm_mode1 : tm_mode0; c_l2n <= th_nx ? tm_l2n1 : tm_l2n0;
                    st <= S_HDR;
                end
            end
            S_HDR: begin
                if (!p_tr) begin
                    p_len <= iqw + 13'd4; p_lb <= {16'd0, iqw, 3'd0} + 32'd32;
                    w0 <= {{16'd0, iqw, 3'd0} + 32'd32, 7'd0, (p_dr + iq_sd) != 32'd0, 8'd1, 16'h534C};
                    w1 <= {p_dr + iq_sd, seq};
                    w2 <= c_ts;
                    w3 <= {({19'd0, iqw} << (a_fmt == 2'd0 ? 2 : a_fmt == 2'd1 ? 1 : 0)),
                           4'd0, a_lw, 3'd0, a_src, 3'd0, a_sh, 6'd0, a_fmt};
                end else begin
                    p_len <= trw + 13'd4; p_lb <= {16'd0, trw, 3'd0} + 32'd32;
                    w0 <= {{16'd0, trw, 3'd0} + 32'd32, 7'd0, (p_dr + tr_sd) != 32'd0, 8'd2, 16'h534C};
                    w1 <= {p_dr + tr_sd, seq};
                    w2 <= {16'd0, c_n, c_blk};
                    w3 <= {32'd1 << c_l2n, 25'd0, c_mode, c_l2n};
                end
                st <= S_CHK;
            end
            S_CHK: begin
                if (rsize - used < p_lb) begin
                    // buffer pieno: pacchetto scartato
                    if (p_tr) begin
                        tr_drop <= tr_drop + 32'd1 + p_dr; tr_sd <= w1[63:32] + 32'd1;
                        tr_ack[p_h] <= ~tr_ack[p_h]; th_nx <= ~th_nx;
                    end else begin
                        iq_drop <= iq_drop + 32'd1 + p_dr; iq_sd <= w1[63:32] + 32'd1;
                        iq_ack[p_h] <= ~iq_ack[p_h]; sh_nx <= ~sh_nx;
                    end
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
                    if (p_tr) begin
                        tr_pkts <= tr_pkts + 32'd1; tr_drop <= tr_drop + p_dr; tr_sd <= 32'd0;
                        tr_ack[p_h] <= ~tr_ack[p_h]; th_nx <= ~th_nx;
                    end else begin
                        iq_pkts <= iq_pkts + 32'd1; iq_drop <= iq_drop + p_dr; iq_sd <= 32'd0;
                        iq_ack[p_h] <= ~iq_ack[p_h]; sh_nx <= ~sh_nx;
                    end
                    st <= S_IDLE;
                end else begin
                    b_len <= (remw < {8'd0, to_bnd}) ? remw[4:0] : to_bnd;
                    b_fi <= 5'd0;
                    st <= S_FILL;
                end
            end
            default: st <= S_IDLE;
            endcase

            // registri
            if (bus_wr && sel && idx == 10'h003) begin
                if (bus_wdata[0]) begin
                    ap_tog <= ~ap_tog;
                    a_fmt <= r_fmt; a_sh <= r_sh; a_src <= rsel;
                    a_lw <= (r_lw < 4'd6) ? 4'd6 : (r_lw > 4'd10) ? 4'd10 : r_lw;
                end
                if (bus_wdata[1]) rst_pend <= 1'b1;
            end
        end
    end
    always @(posedge clk) if (f_pipe) bb[f_fi[3:0]] <= f_hdr ? f_hw : (p_tr ? {t3q, t2q, t1q, t0q} : iq_q);

    always @(posedge clk) begin
        r_m_c  <= (r_m == 16'd0) ? 16'd1 : r_m;
        r_lw_c <= (r_lw < 4'd6) ? 4'd6 : (r_lw > 4'd10) ? 4'd10 : r_lw;
    end

    // bus registri
    always @(posedge clk) begin
        if (!rstn) begin
            bus_ack <= 1'b0; r_iq <= 1'b0; r_tr <= 1'b0; r_fmt <= 2'd1; r_sh <= 5'd8; r_lw <= 4'd10; r_m <= 16'd1;
            r_base <= 32'h3E000000; r_rl <= 5'd25; rp <= 32'd0;
        end else begin
            bus_ack <= 1'b0;
            if (bus_wr && sel) begin
                bus_ack <= 1'b1;
                case (idx)
                10'h002: begin r_iq <= bus_wdata[0]; r_tr <= bus_wdata[1]; r_fmt <= bus_wdata[3:2];
                               r_sh <= bus_wdata[8:4]; r_lw <= bus_wdata[15:12]; end
                10'h004: r_m <= bus_wdata[15:0];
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
                10'h001: bus_rdata <= 32'h00000002;
                10'h002: bus_rdata <= {16'd0, r_lw, 3'd0, r_sh, r_fmt, r_tr, r_iq};
                10'h004: bus_rdata <= {16'd0, r_m};
                10'h005: bus_rdata <= r_base;
                10'h006: bus_rdata <= {27'd0, r_rl};
                10'h007: bus_rdata <= wp;
                10'h008: bus_rdata <= rp;
                10'h009: bus_rdata <= {28'd0, rst_pend, axi_err, wr_busy, ap_busy};
                10'h00A: bus_rdata <= pkts;
                10'h00B: bus_rdata <= iq_drop;
                10'h00C: bus_rdata <= tr_drop;
                10'h00D: bus_rdata <= iq_pkts;
                10'h00E: bus_rdata <= tr_pkts;
                10'h3FE: bus_rdata <= 32'h00000002;
                10'h3FF: bus_rdata <= {11'd0, 5'd28, 4'd10, 4'd6, 1'b0, 3'b111, 1'b0, 3'b111};
                default: bus_rdata <= 32'd0;
                endcase
            end
        end
    end
endmodule
