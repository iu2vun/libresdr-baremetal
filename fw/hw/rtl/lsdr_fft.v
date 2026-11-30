// lsdr_fft.v - FFT/IFFT in tempo reale (destinazione 1 del router): registri (pagina 0x04000),
// finestra caricabile, nucleo SDF (lsdr_fft_core), memoria d'uscita a buffer singolo (0x40000-0x4FFFF).
//
// Registri (offset nella pagina, accesso a 32 bit):
//   0x000 ID        RO  0x46465430 "FFT0"
//   0x004 VERSION   RO  3  (3: memoria d'uscita a buffer singolo, coerente solo con HOLD)
//   0x008 CAPS      RO  [3:0] log2 N massimo (13)  [7:4] log2 N minimo (6)  [8] finestra  [9] IFFT  [10] tracce
//   0x00C CTRL      RW  [0] abilita  [1] IFFT  [2] finestra attiva  [3] modo singolo  [4] lettura centrata
//                       (fftshift)  [5] HOLD (blocca lo scambio dei buffer per una lettura coerente)
//   0x010 APPLY     WO  [0]=1: applica (log2 N, IFFT, finestra, modo, scala, sorgente del router),
//                       azzera la pipeline e riparte se abilitata
//   0x014 STATUS    RO  [0] in funzione  [1] APPLY in corso  [2] modo singolo: blocco pronto
//                       [3] HOLD attivo e nessun blocco in scrittura (lettura sicura)  [4] saturazione d'uscita (persistente fino ad APPLY)
//   0x018 LOG2N     RW  [3:0] log2 N, 6..13 (valori fuori campo limitati)
//   0x01C OUT_SHIFT RW  [3:0] scorrimento a destra con arrotondamento prima della riduzione a 32 bit
//   0x020 FRAMES    RO  blocchi completi pubblicati dall'ultimo APPLY
//   0x024 WIN_ADDR  RW  [12:0] indirizzo di scrittura della finestra (si incrementa a ogni WIN_DATA)
//   0x028 WIN_DATA  WO  [16:0] coefficiente (131072 = 1.0, massimo 131071), da scrivere a FFT ferma
//   0x02C FRAME_SEQ RO  indice (da 0, dall'ultimo APPLY) del blocco d'ingresso pubblicato, contando anche i
//                       blocchi scartati durante HOLD: il blocco copre i campioni FRAME_SEQ*N .. FRAME_SEQ*N+N-1
//                       della sorgente. Da leggere con HOLD attivo.
//   0x030 TR_CTRL   RW  [2:0] modo traccia: 0 live, 1 max hold, 2 min hold, 3 media di potenza, 4 media
//                       logaritmica  [4] stop a K (la traccia si ferma dopo K blocchi)
//   0x034 TR_COUNT  RW  [15:0] K: le medie usano 1/min(n, K), n = blocchi dalla ripartenza (0 vale 1)
//   0x038 TR_APPLY  WO  [0]=1: applica TR_CTRL/TR_COUNT e fa ripartire la traccia dal blocco successivo
//                       (anche l'APPLY dell'FFT la fa ripartire)
//   0x03C TR_STATUS RO  [15:0] n blocchi accumulati  [16] stop raggiunto  [17] TR_APPLY in corso
//   0x040 TR_FRAMES RO  tracce pubblicate dall'ultimo APPLY / TR_APPLY
//   0x044 TR_SEQ    RO  blocco FFT della traccia pubblicata (stesso conteggio di FRAME_SEQ), con HOLD attivo
//   0xFF8, 0xFFC    RO  VERSION e CAPS (posizione comune a tutte le pagine, passo 6)
// Traccia (0x50000-0x53FFF): parola k = {bin 2k+1, bin 2k}, 16 bit senza segno = 10log10(I^2+Q^2) in unita' di
// 1/256 dB (I, Q come nella memoria d'uscita); lettura centrata come sotto. Elaborazione: lsdr_fft_trace.v.
// Memoria d'uscita: bin k (0..N-1) a 0x40000 + 8k: I (32 bit con segno), +4: Q. Buffer singolo: un blocco
// viene scritto per intero o per niente (la decisione si prende al primo bin); con HOLD i blocchi successivi non
// vengono scritti e, quando STATUS[3] sale, la memoria contiene l'ultimo blocco completo. Con fftshift la posizione p mostra il bin p xor N/2 (continua al centro).
// Uscita = X[k] * 2^-OUT_SHIFT, X = somma esatta (FFT non normalizzata), saturata a 32 bit.
//
// Clock: il calcolo (finestra, nucleo, uscita) gira su fclk = l_clk / 2, ottenuto con un BUFGCE abilitato
// a cicli alterni (vincolo create_generated_clock l_fclk in libresdr.xdc). Le sorgenti del router hanno
// campioni distanziati di almeno 2 cicli di l_clk, quindi al piu' uno per ciclo di fclk: un registro di
// attesa in l_clk li consegna al dominio fclk. Il nucleo accetta campioni a cicli consecutivi.
`timescale 1ns / 1ps
module lsdr_fft (
    input  wire        clk,
    input  wire        rstn,
    input  wire [18:0] bus_addr,
    input  wire [31:0] bus_wdata,
    input  wire        bus_wr,
    input  wire        bus_rd,
    output reg         bus_ack,
    output reg  [31:0] bus_rdata,

    input  wire [4:0]  rsel,           // DST_SEL_1 del router (dominio clk, quasi statico)
    output reg  [4:0]  l_rsel,         // sorgente applicata (dominio fclk, quasi statica)

    input  wire        l_clk,
    input  wire        s_valid,        // flusso dal router
    input  wire [47:0] s_data,         // {I24, Q24}

    // verso lo streaming (dominio fclk)
    output wire        fclk_o,
    output wire        fce_o,          // dominio l_clk: fclk ha un fronte al prossimo fronte di l_clk
    output wire        st_v,
    output wire        st_first,
    output wire        st_last,
    output wire [12:0] st_ad,
    output wire [15:0] st_d,
    output wire [15:0] st_n,
    output wire [2:0]  st_mode,
    output wire [31:0] st_blk,
    output wire [3:0]  st_l2n
);
    wire sel_reg = (bus_addr[18:12] == 7'h04);
    wire sel_mem = (bus_addr[18:16] == 3'b100);
    wire sel_tr  = (bus_addr[18:16] == 3'b101);
    wire [9:0] idx = bus_addr[11:2];

    // ==================================================================
    // Dominio clk
    // ==================================================================
    reg        r_en = 1'b0, r_inv = 1'b0, r_win = 1'b0, r_single = 1'b0, r_shift = 1'b0, r_hold = 1'b0;
    reg [3:0]  r_l = 4'd10, r_sh = 4'd0;
    reg [12:0] r_waddr = 13'd0;
    reg        apply_tog = 1'b0;
    reg [3:0]  a_l = 4'd10;            // log2 N dell'ultimo APPLY (per la lettura centrata)
    reg [31:0] frames = 32'd0;
    reg [2:0]  r_tmode = 3'd0;
    reg        r_tstop = 1'b0;
    reg [15:0] r_tk = 16'd1;
    reg        tap_tog = 1'b0;
    reg [31:0] tframes = 32'd0;
    reg        win_we = 1'b0;
    reg [12:0] win_wa;
    reg [16:0] win_wd;

    wire        l_apply_done, l_run, l_done, l_hold, l_sat, l_rb, l_frame_tog;
    (* ASYNC_REG = "TRUE" *) reg [2:0] ad_s = 3'd0, ft_s = 3'd0;
    (* ASYNC_REG = "TRUE" *) reg [5:0] st_m = 6'd0, st_s = 6'd0;
    reg ft_d = 1'b0;
    wire        l_tr_rb, l_tr_tog, l_tr_done, l_tap_ack;
    wire [15:0] l_tr_ng;
    wire [31:0] tr_seq;
    (* ASYNC_REG = "TRUE" *) reg [2:0]  tt_s = 3'd0, ta_s = 3'd0;
    (* ASYNC_REG = "TRUE" *) reg [1:0]  trb_s = 2'd0, tdn_s = 2'd0;
    (* ASYNC_REG = "TRUE" *) reg [15:0] tng_m = 16'd0, tng_s = 16'd0;
    reg tt_d = 1'b0;
    reg [15:0] tn_bin;
    integer gq;
    always @(*) begin
        tn_bin[15] = tng_s[15];
        for (gq = 14; gq >= 0; gq = gq - 1) tn_bin[gq] = tn_bin[gq + 1] ^ tng_s[gq];
    end
    always @(posedge clk) begin
        tt_s <= {tt_s[1:0], l_tr_tog};
        ta_s <= {ta_s[1:0], l_tap_ack};
        trb_s <= {trb_s[0], l_tr_rb};
        tdn_s <= {tdn_s[0], l_tr_done};
        tng_m <= l_tr_ng; tng_s <= tng_m;
    end
    wire tap_busy = (tap_tog != ta_s[2]);
    always @(posedge clk) begin
        ad_s <= {ad_s[1:0], l_apply_done};
        ft_s <= {ft_s[1:0], l_frame_tog};
        st_m <= {l_rb, l_sat, l_hold, l_done, l_run, 1'b0};
        st_s <= st_m;
    end
    wire apply_busy = (apply_tog != ad_s[2]);
    wire rb_s = st_s[5];

    reg  [12:0] m_raddr;
    reg         m_half;
    reg  [1:0]  m_pipe = 2'b00;
    reg         m_tr = 1'b0;
    reg  [12:0] t_raddr = 13'd0;
    wire [31:0] t_q;
    wire [11:0] kt = bus_addr[13:2] ^ (r_shift ? (12'd1 << (a_l - 2)) : 12'd0);
    reg  [63:0] m_q;
    wire [12:0] kk = bus_addr[15:3] ^ (r_shift ? (13'd1 << (a_l - 1)) : 13'd0);

    always @(posedge clk) begin
        if (!rstn) begin
            bus_ack <= 1'b0; bus_rdata <= 32'd0; m_pipe <= 2'b00; win_we <= 1'b0;
            r_en <= 1'b0; r_inv <= 1'b0; r_win <= 1'b0; r_single <= 1'b0; r_shift <= 1'b0; r_hold <= 1'b0;
            r_l <= 4'd10; r_sh <= 4'd0; r_waddr <= 13'd0; frames <= 32'd0;
            r_tmode <= 3'd0; r_tstop <= 1'b0; r_tk <= 16'd1; tframes <= 32'd0;
        end else begin
            bus_ack <= 1'b0;
            win_we  <= 1'b0;
            m_pipe  <= {m_pipe[0], 1'b0};
            ft_d    <= ft_s[2];
            if (ft_s[2] != ft_d) frames <= frames + 32'd1;
            tt_d    <= tt_s[2];
            if (tt_s[2] != tt_d) tframes <= tframes + 32'd1;

            if (bus_wr && sel_reg) begin
                bus_ack <= 1'b1;
                case (idx)
                10'h003: begin r_en <= bus_wdata[0]; r_inv <= bus_wdata[1]; r_win <= bus_wdata[2];
                               r_single <= bus_wdata[3]; r_shift <= bus_wdata[4]; r_hold <= bus_wdata[5]; end
                10'h004: if (bus_wdata[0]) begin apply_tog <= ~apply_tog; a_l <= r_l; frames <= 32'd0;
                                                 tframes <= 32'd0; end
                10'h00C: begin r_tmode <= bus_wdata[2:0]; r_tstop <= bus_wdata[4]; end
                10'h00D: r_tk <= bus_wdata[15:0];
                10'h00E: if (bus_wdata[0]) begin tap_tog <= ~tap_tog; tframes <= 32'd0; end
                10'h006: r_l  <= (bus_wdata[3:0] < 4'd6) ? 4'd6 : (bus_wdata[3:0] > 4'd13) ? 4'd13 : bus_wdata[3:0];
                10'h007: r_sh <= bus_wdata[3:0];
                10'h009: r_waddr <= bus_wdata[12:0];
                10'h00A: begin win_we <= 1'b1; win_wa <= r_waddr; win_wd <= bus_wdata[16:0];
                               r_waddr <= r_waddr + 13'd1; end
                default: ;
                endcase
            end

            if (bus_rd) begin
                if (sel_mem) begin
                    m_raddr <= kk;
                    m_half  <= bus_addr[2];
                    m_tr    <= 1'b0;
                    m_pipe  <= 2'b01;
                end else if (sel_tr) begin
                    t_raddr <= {trb_s[1], kt};
                    m_tr    <= 1'b1;
                    m_pipe  <= 2'b01;
                end else if (sel_reg) begin
                    bus_ack <= 1'b1;
                    case (idx)
                    10'h000: bus_rdata <= 32'h46465430;
                    10'h001: bus_rdata <= 32'h00000003;
                    10'h002: bus_rdata <= {21'd0, 1'b1, 1'b1, 1'b1, 4'd6, 4'd13};
                    10'h3FE: bus_rdata <= 32'h00000003;
                    10'h3FF: bus_rdata <= {21'd0, 1'b1, 1'b1, 1'b1, 4'd6, 4'd13};
                    10'h003: bus_rdata <= {26'd0, r_hold, r_shift, r_single, r_win, r_inv, r_en};
                    10'h005: bus_rdata <= {27'd0, st_s[4], st_s[3], st_s[2], apply_busy, st_s[1]};
                    10'h006: bus_rdata <= {28'd0, r_l};
                    10'h007: bus_rdata <= {28'd0, r_sh};
                    10'h008: bus_rdata <= frames;
                    10'h009: bus_rdata <= {19'd0, r_waddr};
                    10'h00B: bus_rdata <= pub_seq;
                    10'h00C: bus_rdata <= {27'd0, r_tstop, 1'b0, r_tmode};
                    10'h00D: bus_rdata <= {16'd0, r_tk};
                    10'h00F: bus_rdata <= {14'd0, tap_busy, tdn_s[1], tn_bin};
                    10'h010: bus_rdata <= tframes;
                    10'h011: bus_rdata <= tr_seq;
                    default: bus_rdata <= 32'd0;
                    endcase
                end
            end
            if (m_pipe[1]) begin
                bus_ack   <= 1'b1;
                bus_rdata <= m_tr ? t_q : m_half ? m_q[31:0] : m_q[63:32];
            end
        end
    end

    // ==================================================================
    // Clock del calcolo fclk = l_clk / 2 e registro d'attesa del campione
    // ==================================================================
    reg  fce = 1'b0;                      // 1: fclk ha un fronte insieme al prossimo fronte di l_clk
    always @(posedge l_clk) fce <= ~fce;
    wire fclk;
    BUFGCE i_fclk_buf (.I(l_clk), .CE(fce), .O(fclk));
    assign fclk_o = fclk;
    assign fce_o  = fce;

    reg        hv = 1'b0;                 // campione in attesa, preso dal prossimo fronte di fclk
    reg [47:0] hd = 48'd0;
    always @(posedge l_clk) begin
        if (s_valid) begin
            hv <= 1'b1;
            hd <= s_data;
        end else if (fce) begin
            hv <= 1'b0;                   // consegnato a questo fronte
        end
    end

    // finestra: scrittura in clk, lettura registrata in fclk. Modulo separato con gerarchia mantenuta,
    // cosi' la sintesi non porta il registro di lettura nel DSP del prodotto x*w (la RAM finirebbe in
    // RAM distribuita a lettura asincrona).
    wire [16:0] wq;
    wire [12:0] w_ra;
    (* keep_hierarchy = "yes" *)
    lsdr_fft_wram i_wram (.wclk(clk), .we(win_we), .wa(win_wa), .wd(win_wd), .rclk(fclk), .ra(w_ra), .q(wq));

    // memoria d'uscita: 8192 x {I32, Q32}, scrittura in fclk, lettura in clk
    (* ram_style = "block" *) reg [63:0] oram [0:8191];
    reg        o_we = 1'b0;
    reg [12:0] o_wa;
    reg [63:0] o_wd;
    always @(posedge fclk) if (o_we) oram[o_wa] <= o_wd;
    always @(posedge clk) m_q <= oram[m_raddr];

    // ==================================================================
    // Dominio fclk
    // ==================================================================
    (* ASYNC_REG = "TRUE" *) reg [2:0] ap_s = 3'd0, hold_s = 3'd0;
    reg        ap_seen = 1'b0, ap_done = 1'b0;
    reg        l_en = 1'b0, l_inv = 1'b0, l_win = 1'b0, l_single = 1'b0;
    reg [3:0]  l_l = 4'd10, l_sh = 4'd0;
    reg        prst = 1'b1;               // reset della pipeline
    reg [5:0]  pcnt = 6'd0;
    reg        frame_tog = 1'b0, rb = 1'b0, done = 1'b0, sat = 1'b0;
    reg        wblk = 1'b0;               // il blocco in corso viene scritto nella memoria d'uscita
    reg        inblk = 1'b0;              // blocco in scrittura (lettura non sicura)
    reg [31:0] blk_cnt = 32'd0;           // blocchi completati (anche scartati)
    reg [31:0] pub_seq = 32'd0;           // indice del blocco pubblicato (quasi statico, letto in clk con HOLD)
    initial l_rsel = 5'd0;

    assign l_apply_done = ap_done;
    assign l_run        = l_en & ~prst;
    assign l_done       = done;
    assign l_hold       = hold_s[2] & ~inblk;
    assign l_sat        = sat;
    assign l_rb         = rb;
    assign l_frame_tog  = frame_tog;
    wire   wnew         = l_single ? ~done : ~hold_s[2];   // scrivere il blocco che comincia

    always @(posedge fclk) begin
        ap_s   <= {ap_s[1:0], apply_tog};
        hold_s <= {hold_s[1:0], r_hold};
        if (ap_s[2] != ap_seen) begin
            ap_seen  <= ap_s[2];
            l_en     <= r_en;     l_inv <= r_inv;   l_win <= r_win;  l_single <= r_single;
            l_l      <= r_l;      l_sh  <= r_sh;    l_rsel <= rsel;
            prst     <= 1'b1;
            pcnt     <= 6'd0;
        end else if (prst) begin
            pcnt <= pcnt + 6'd1;
            if (pcnt == 6'd63) begin
                prst    <= ~l_en;
                ap_done <= ap_seen;
            end
        end
    end

    wire [12:0] nmask = (13'd1 << l_l) - 13'd1;

    // ---- ingresso: etichetta, finestra, IFFT ----
    reg [12:0] tag = 13'd0;
    reg        v0 = 1'b0, v1 = 1'b0, v2 = 1'b0, v3 = 1'b0, v4 = 1'b0, v5 = 1'b0;
    reg [12:0] t0, t1, t2, t3, t4, t5;
    reg signed [23:0] x0r, x0i, x1r, x1i, x2r, x2i;
    reg signed [23:0] ar, ai;
    reg signed [17:0] bw;
    reg signed [41:0] mr, mi, pr, pi;
    reg signed [23:0] y5r, y5i;
    reg signed [23:0] xd3r, xd3i, xd4r, xd4i;   // ingresso non finestrato allineato a c4
    wire run = l_en & ~prst;
    assign w_ra = t0 & nmask;

    always @(posedge fclk) begin
        // c0
        v0 <= hv & run;
        if (prst) tag <= 13'd0; else if (hv & run) tag <= tag + 13'd1;
        t0 <= tag;  x0r <= hd[47:24];  x0i <= hd[23:0];
        // c1: lettura finestra (wq, registrata in i_wram)
        v1 <= v0 & ~prst; t1 <= t0; x1r <= x0r; x1i <= x0i;
        // c2: registri A/B
        ar <= x1r; ai <= x1i; bw <= {1'b0, wq};
        v2 <= v1 & ~prst; t2 <= t1; x2r <= x1r; x2i <= x1i;
        // c3: M
        mr <= ar * bw; mi <= ai * bw;
        v3 <= v2 & ~prst; t3 <= t2;
        // c4: P
        pr <= mr; pi <= mi;
        v4 <= v3 & ~prst; t4 <= t3;
        // c5: arrotondamento (x*w + 2^16) >>> 17, oppure passante; IFFT: scambio I/Q
        begin : c5
            reg signed [41:0] qr, qi;
            reg signed [23:0] fr, fi;
            qr = pr + 42'sd65536;  qi = pi + 42'sd65536;
            fr = l_win ? qr[40:17] : xd4r;
            fi = l_win ? qi[40:17] : xd4i;
            y5r <= l_inv ? fi : fr;
            y5i <= l_inv ? fr : fi;
        end
        v5 <= v4 & ~prst; t5 <= t4;
    end
    always @(posedge fclk) begin
        xd3r <= x2r; xd3i <= x2i;
        xd4r <= xd3r; xd4i <= xd3i;
    end

    // ---- nucleo ----
    wire        cv;
    wire [12:0] ct;
    wire signed [37:0] cr, ci;
    lsdr_fft_core i_core (.clk(fclk), .rst(prst), .log2n(l_l), .v_in(v5), .tag_in(t5),
        .xr(y5r), .xi(y5i), .v_out(cv), .tag_out(ct), .yr(cr), .yi(ci));

    // ---- uscita: scarto del riempimento, IFFT, scala, bit-reverse, scrittura ----
    reg [13:0] fill = 14'd0;              // uscite da scartare: N - 1 dopo l'avvio
    reg        u0 = 1'b0, u1 = 1'b0, u2 = 1'b0;
    reg        nb = 1'b1, f0 = 1'b0, f1 = 1'b0, f2 = 1'b0, f3 = 1'b0;   // primo bin del blocco
    reg        e0 = 1'b0, e1 = 1'b0, e2 = 1'b0;   // ultimo campione del blocco
    reg [12:0] j0, ad1, ad2;
    reg signed [38:0] g0r, g0i, g1r, g1i;
    reg signed [38:0] h1r, h1i;
    reg signed [38:0] s2r, s2i;
    reg        u3 = 1'b0, e3 = 1'b0;
    reg [12:0] ad3;
    reg signed [31:0] z3r, z3i;
    reg        sat3 = 1'b0;
    wire [12:0] jn = ct & nmask;
    wire [12:0] br13;
    genvar gb;
    generate for (gb = 0; gb < 13; gb = gb + 1) begin : gbr
        assign br13[gb] = jn[12-gb];
    end endgenerate
    wire signed [38:0] rnd = (l_sh == 4'd0) ? 39'sd0 : (39'sd1 <<< (l_sh - 4'd1));

    always @(posedge fclk) begin
        if (prst) begin
            fill <= {1'b0, nmask};        // N - 1
            nb <= 1'b1;
            u0 <= 1'b0; u1 <= 1'b0; u2 <= 1'b0; u3 <= 1'b0; e0 <= 1'b0; e1 <= 1'b0; e2 <= 1'b0; e3 <= 1'b0;
            o_we <= 1'b0; done <= 1'b0; sat <= 1'b0; blk_cnt <= 32'd0; wblk <= 1'b0; inblk <= 1'b0;
        end else begin
            // u0: accettazione
            u0 <= 1'b0; e0 <= 1'b0;
            if (cv) begin
                if (fill != 14'd0) fill <= fill - 14'd1;
                else if (!done) begin
                    u0 <= 1'b1;
                    e0 <= (jn == nmask);
                    f0 <= nb;
                    nb <= (jn == nmask);
                    j0 <= br13 >> (4'd13 - l_l);
                    g0r <= l_inv ? ci : cr;
                    g0i <= l_inv ? cr : ci;
                end
            end
            // u1: arrotondamento
            u1 <= u0; e1 <= e0; ad1 <= j0; f1 <= f0;
            h1r <= g0r + rnd;  h1i <= g0i + rnd;
            // u2: scorrimento
            u2 <= u1; e2 <= e1; ad2 <= ad1; f2 <= f1;
            s2r <= h1r >>> l_sh;  s2i <= h1i >>> l_sh;
            // u3: saturazione a 32 bit
            u3 <= u2; e3 <= e2; ad3 <= ad2; f3 <= f2;
            z3r  <= (s2r > 39'sd2147483647) ? 32'sh7FFFFFFF : (s2r < -39'sd2147483648) ? 32'sh80000000 : s2r[31:0];
            z3i  <= (s2i > 39'sd2147483647) ? 32'sh7FFFFFFF : (s2i < -39'sd2147483648) ? 32'sh80000000 : s2i[31:0];
            sat3 <= (s2r > 39'sd2147483647) | (s2r < -39'sd2147483648) | (s2i > 39'sd2147483647) | (s2i < -39'sd2147483648);
            // u4: scrittura (blocco intero o niente: decisione al primo bin) e pubblicazione a fine blocco
            o_we <= u3 & (f3 ? wnew : wblk);
            o_wa <= ad3;
            o_wd <= {z3r, z3i};
            if (u3 && f3) begin
                wblk  <= wnew;
                inblk <= wnew;
            end
            if (u3 && sat3) sat <= 1'b1;
            if (u3 && e3) begin
                blk_cnt <= blk_cnt + 32'd1;
                inblk   <= 1'b0;
                if (f3 ? wnew : wblk) begin
                    rb <= ~rb; frame_tog <= ~frame_tog; pub_seq <= blk_cnt;
                    if (l_single) done <= 1'b1;
                end
            end
        end
    end

    // ---- tracce: potenza, dB, max/min hold, medie ----
    (* ASYNC_REG = "TRUE" *) reg [2:0] tap_s = 3'd0;
    always @(posedge fclk) tap_s <= {tap_s[1:0], tap_tog};
    wire tr_restart = tap_s[2] ^ tap_s[1];
    assign l_tap_ack = tap_s[2];
    lsdr_fft_trace i_trace (
        .clk(fclk), .rst(prst), .restart(tr_restart),
        .cfg_mode(r_tmode), .cfg_k(r_tk), .cfg_stop(r_tstop),
        .hold(hold_s[2]), .single(l_single),
        .in_v(u3), .in_first(f3), .in_last(e3), .in_ad(ad3), .in_re(z3r), .in_im(z3i),
        .tr_rb(l_tr_rb), .tr_tog(l_tr_tog), .tr_seq(tr_seq), .n_gray(l_tr_ng), .done(l_tr_done),
        .st_v(st_v), .st_first(st_first), .st_last(st_last), .st_ad(st_ad), .st_d(st_d), .st_n(st_n),
        .st_mode(st_mode), .st_blk(st_blk),
        .rclk(clk), .raddr(t_raddr), .rdata(t_q));
    assign st_l2n = l_l;
endmodule

// RAM della finestra: 8192 x 17 bit, scrittura nel dominio del bus, lettura registrata (latenza 1) in fclk
module lsdr_fft_wram (
    input  wire        wclk,
    input  wire        we,
    input  wire [12:0] wa,
    input  wire [16:0] wd,
    input  wire        rclk,
    input  wire [12:0] ra,
    output reg  [16:0] q
);
    (* ram_style = "block" *) reg [16:0] mem [0:8191];
    integer k;
    initial begin
        for (k = 0; k < 8192; k = k + 1) mem[k] = 17'd0;
        q = 17'd0;
    end
    always @(posedge wclk) if (we) mem[wa] <= wd;
    always @(posedge rclk) q <= mem[ra];
endmodule
