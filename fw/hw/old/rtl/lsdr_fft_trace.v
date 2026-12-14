// lsdr_fft_trace.v - elaborazione delle tracce sull'uscita dell'FFT (dominio fclk).
// Modello di riferimento bit-exact: tools/trace_model.py (stesse operazioni intere).
//
// Per ogni bin: potenza P = I^2 + Q^2 in virgola mobile {E[6:0], M[23:0]} (valore = M * 2^(E-24),
// E = 0 -> zero), conversione in dB (unita' di 2^-24 dB), aggiornamento dello stato del bin secondo il modo:
//   0 live  1 max hold  2 min hold  3 media di potenza (in lineare, virgola mobile)  4 media logaritmica (dB)
// Medie: S += (X - S) / m, m = min(n, K), n = blocchi dalla ripartenza; m = 1 -> sovrascrittura.
// Stop a K: dopo K blocchi la traccia si ferma (niente aggiornamenti ne' pubblicazione) e 'done' sale.
// Uscita: dB a 16 bit (1/256 dB) in un doppio buffer {pari, dispari} con pubblicazione propria (HOLD come l'FFT).
// Il nucleo FFT consegna i bin di un blocco in ordine bit-reverse, uno per ciclo al massimo; tra due accessi
// allo stesso bin passano almeno N >= 64 cicli, piu' della pipeline (lettura stato -> scrittura: 8 cicli).
`timescale 1ns / 1ps

module lsdr_fft_trace (
    input  wire               clk,
    input  wire               rst,          // azzeramento della pipeline FFT: riparte con cfg_*
    input  wire               restart,      // impulso: ripartenza della traccia con cfg_*
    input  wire [2:0]         cfg_mode,
    input  wire [15:0]        cfg_k,
    input  wire               cfg_stop,
    input  wire               hold,
    input  wire               single,
    input  wire               in_v,
    input  wire               in_first,
    input  wire               in_last,
    input  wire [12:0]        in_ad,
    input  wire signed [31:0] in_re,
    input  wire signed [31:0] in_im,
    output reg                tr_rb = 1'b0,  // meta' pubblicata del buffer d'uscita
    output reg                tr_tog = 1'b0, // cambia a ogni traccia pubblicata
    output reg  [31:0]        tr_seq = 32'd0,// blocco FFT della traccia pubblicata
    output reg  [15:0]        n_gray = 16'd0,// blocchi accumulati (codice Gray)
    output reg                done = 1'b0,
    // uscita verso lo streaming: bin della traccia nell'ordine d'uscita dell'FFT (bit-reverse)
    output wire               st_v,         // bin valido (blocchi non saltati)
    output wire               st_first,     // primo bin del blocco
    output wire               st_last,
    output wire [12:0]        st_ad,        // indice naturale del bin
    output wire [15:0]        st_d,         // dB, 1/256 dB
    output wire [15:0]        st_n,         // blocchi accumulati (valido con st_first)
    output wire [2:0]         st_mode,
    output wire [31:0]        st_blk,       // blocco FFT (stesso conteggio di tr_seq)
    input  wire               rclk,
    input  wire [12:0]        raddr,        // {meta', coppia di bin}
    output reg  [31:0]        rdata         // {bin dispari, bin pari}
);
    localparam M_LIVE = 3'd0, M_MAX = 3'd1, M_MIN = 3'd2, M_PAVG = 3'd3, M_LAVG = 3'd4;

    function [5:0] lzc32(input [31:0] x);
        integer k;
        begin
            lzc32 = 6'd32;
            for (k = 0; k < 32; k = k + 1)
                if (x[k]) lzc32 = 6'd31 - k[5:0];
        end
    endfunction
    function [4:0] msb32(input [31:0] x);
        integer k;
        begin
            msb32 = 5'd0;
            for (k = 0; k < 32; k = k + 1)
                if (x[k]) msb32 = k[4:0];
        end
    endfunction

    // ---------------- I0..I6: potenza in virgola mobile ----------------
    reg        v0 = 1'b0, v1 = 1'b0, v2 = 1'b0, v3 = 1'b0, v4 = 1'b0, v5 = 1'b0, v6 = 1'b0;
    reg        f0, f1, f2, f3, f4, f5, f6, l0, l1, l2, l3, l4, l5, l6;
    reg [12:0] a0, a1, a2, a3, a4, a5, a6;
    reg signed [31:0] re0, im0;
    reg [31:0] ar1, ai1, ar2, ai2;
    reg [5:0]  sh2, sh3, sh4, sh5;
    reg        z2, z3, z4, z5;
    reg [16:0] xr3, xi3;
    reg [33:0] qr4, qi4;
    reg [34:0] s5;
    reg [30:0] p6;
    wire [31:0] sr2 = ar2 << sh2;
    wire [31:0] si2 = ai2 << sh2;

    always @(posedge clk) begin
        v0 <= in_v & ~rst; f0 <= in_first; l0 <= in_last; a0 <= in_ad; re0 <= in_re; im0 <= in_im;
        v1 <= v0 & ~rst; f1 <= f0; l1 <= l0; a1 <= a0;
        ar1 <= re0[31] ? (~re0 + 32'd1) : re0;
        ai1 <= im0[31] ? (~im0 + 32'd1) : im0;
        v2 <= v1 & ~rst; f2 <= f1; l2 <= l1; a2 <= a1;
        ar2 <= ar1; ai2 <= ai1; sh2 <= lzc32(ar1 | ai1); z2 <= ((ar1 | ai1) == 32'd0);
        v3 <= v2 & ~rst; f3 <= f2; l3 <= l2; a3 <= a2;
        xr3 <= sr2[31:15]; xi3 <= si2[31:15]; sh3 <= sh2; z3 <= z2;
        v4 <= v3 & ~rst; f4 <= f3; l4 <= l3; a4 <= a3;
        qr4 <= xr3 * xr3; qi4 <= xi3 * xi3; sh4 <= sh3; z4 <= z3;
        v5 <= v4 & ~rst; f5 <= f4; l5 <= l4; a5 <= a4;
        s5 <= qr4 + qi4; sh5 <= sh4; z5 <= z4;
        v6 <= v5 & ~rst; f6 <= f5; l6 <= l5; a6 <= a5;
        if (z5)
            p6 <= 31'd0;
        else if (s5[34])
            p6 <= {7'd65 - {sh5, 1'b0}, s5[34:11]};
        else if (s5[33])
            p6 <= {7'd64 - {sh5, 1'b0}, s5[33:10]};
        else
            p6 <= {7'd63 - {sh5, 1'b0}, s5[32:9]};
    end

    // ---------------- C1..C3: dB della potenza (per la media logaritmica) ----------------
    wire [31:0] lp;
    lsdr_fft_trlog i_loga (.clk(clk), .x(p6), .l(lp));
    reg        vc1 = 1'b0, vc2 = 1'b0, vc3 = 1'b0;
    reg        fc1, fc2, fc3, lc1, lc2, lc3;
    reg [12:0] ac1, ac2, ac3;
    reg [30:0] pc1, pc2, pc3;
    (* ram_style = "block" *) reg [31:0] smem [0:8191];
    reg [31:0] sq;
    integer i0;
    initial for (i0 = 0; i0 < 8192; i0 = i0 + 1) smem[i0] = 32'd0;

    always @(posedge clk) begin
        vc1 <= v6 & ~rst; fc1 <= f6; lc1 <= l6; ac1 <= a6; pc1 <= p6;
        vc2 <= vc1 & ~rst; fc2 <= fc1; lc2 <= lc1; ac2 <= ac1; pc2 <= pc1;
        vc3 <= vc2 & ~rst; fc3 <= fc2; lc3 <= lc2; ac3 <= ac2; pc3 <= pc2;
        sq  <= smem[ac2];                       // stato del bin, pronto con lp in C3
    end

    // ---------------- controllo per blocco (stadio C3 = U0) ----------------
    reg [2:0]  mode = M_LIVE, pmode = M_LIVE;
    reg [15:0] kk = 16'd1, pk = 16'd1, n = 16'd0;
    reg        stop = 1'b0, pstop = 1'b0, pend = 1'b1;
    reg        skip_c = 1'b1, ovr_c = 1'b1;
    reg [16:0] ma_c = 17'd0, ma_nx = 17'd0;
    reg [4:0]  sh_c = 5'd16, sh_nx = 5'd16;
    // divisore seriale per il peso del blocco successivo: Ma = (floor(2^(p+17) / m) + 1) >> 1, sh = p + 16
    reg        dv_run = 1'b0, dv_prep = 1'b0;
    reg [5:0]  dv_cnt;
    reg [15:0] dv_m;
    reg [4:0]  dv_p;
    reg [16:0] dv_r;
    reg [32:0] dv_q;

    wire        newf    = vc3 & fc3;
    wire        rs_now  = newf & pend;
    wire [15:0] n_base  = rs_now ? 16'd0 : n;
    wire [15:0] k_eff   = rs_now ? pk : kk;
    wire        stop_e  = rs_now ? pstop : stop;
    wire        done_e  = rs_now ? 1'b0 : done;
    wire        stop_nw = stop_e & (n_base == k_eff);
    wire [15:0] n_new   = (n_base == k_eff) ? k_eff : n_base + 16'd1;
    wire [15:0] m_nx    = (n_new == k_eff) ? k_eff : n_new + 16'd1;
    wire        skip_b  = newf ? (done_e | stop_nw) : skip_c;
    wire        ovr_b   = newf ? (n_new == 16'd1) : ovr_c;
    wire [16:0] ma_b    = newf ? ma_nx : ma_c;
    wire [4:0]  sh_b    = newf ? sh_nx : sh_c;
    wire [2:0]  mode_b  = rs_now ? pmode : mode;
    wire        dv_bit  = ({1'b0, dv_cnt} == {2'b00, dv_p} + 7'd17);
    wire [16:0] dv_r2   = {dv_r[15:0], dv_bit};
    wire        dv_ge   = (dv_r2 >= {1'b0, dv_m});
    wire [32:0] dv_qn   = {dv_q[31:0], dv_ge};

    always @(posedge clk) begin
        n_gray <= n ^ (n >> 1);
        if (rst | restart) begin
            pend <= 1'b1;
            pmode <= (cfg_mode > M_LAVG) ? M_LIVE : cfg_mode;
            pk <= (cfg_k == 16'd0) ? 16'd1 : cfg_k;
            pstop <= cfg_stop;
        end
        if (rst) begin
            n <= 16'd0; done <= 1'b0; skip_c <= 1'b1;
        end else if (newf) begin
            if (rs_now) begin
                pend <= (restart) ? 1'b1 : 1'b0;
                mode <= pmode; kk <= pk; stop <= pstop;
            end
            skip_c <= done_e | stop_nw;
            ovr_c  <= (n_new == 16'd1);
            ma_c   <= ma_nx; sh_c <= sh_nx;
            if (done_e | stop_nw) begin
                done <= 1'b1;
            end else begin
                done <= 1'b0;
                n <= n_new;
                dv_prep <= 1'b1; dv_run <= 1'b0; dv_m <= m_nx;
            end
        end
        if (dv_prep && !(newf && !(done_e | stop_nw))) begin
            dv_prep <= 1'b0; dv_run <= 1'b1; dv_cnt <= 6'd32; dv_p <= msb32({16'd0, dv_m});
            dv_r <= 17'd0; dv_q <= 33'd0;
        end
        if (dv_run && !(newf && !(done_e | stop_nw))) begin
            dv_r <= dv_ge ? (dv_r2 - {1'b0, dv_m}) : dv_r2;
            dv_q <= dv_qn;
            dv_cnt <= dv_cnt - 6'd1;
            if (dv_cnt == 6'd0) begin
                dv_run <= 1'b0;
                ma_nx  <= (dv_qn[17:0] + 18'd1) >> 1;
                sh_nx  <= dv_p + 5'd16;
            end
        end
    end

    // ---------------- U1..U10: aggiornamento dello stato ----------------
    reg        u1v = 1'b0, u2v = 1'b0, u3v = 1'b0, u4v = 1'b0, u5v = 1'b0, u6v = 1'b0, u7v = 1'b0, u8v = 1'b0,
               u9v = 1'b0, u10v = 1'b0;
    reg        u1l, u2l, u3l, u4l, u5l, u6l, u7l, u8l, u9l, u10l;
    reg        u1k, u2k, u3k, u4k, u5k, u6k, u7k, u8k, u9k, u10k;      // blocco saltato (traccia ferma)
    reg        u1o, u2o, u3o, u4o, u5o, u6o, u7o, u8o, u9o;            // sovrascrittura
    reg [2:0]  u1m, u2m, u3m, u4m, u5m, u6m, u7m, u8m, u9m;
    reg [12:0] u1a, u2a, u3a, u4a, u5a, u6a, u7a, u8a, u9a, u10a;
    reg [16:0] u1w, u2w, u3w;
    reg [4:0]  u1h, u2h, u3h, u4h, u5h;
    reg [30:0] u1p, u2p, u3p, u4p, u5p, u6p, u7p, u8p;
    reg [31:0] u1s, u2s, u3s, u4s, u5s, u6s, u7s, u8s;
    reg [31:0] u1L, u2L, u3L, u4L, u5L, u6L, u7L, u8L;
    reg [6:0]  u1e, u2e, u3e, u4e, u5e, u6e, u7e, u8e;               // esponente comune
    reg [6:0]  u1ds, u1dp;
    reg        u1g, u1t, u2g, u2t, u3g, u3t, u4g, u4t, u5g, u5t, u6g, u6t, u7g, u7t, u8g, u8t;
    reg [31:0] u2x, u2y, u3x, u4x, u5x, u6x;
    reg signed [32:0] u3d;
    reg signed [50:0] u4q, u5q;
    reg signed [50:0] u6r;
    reg [31:0] u7R, u8R;
    reg [4:0]  u8t5;
    reg        u8z;
    reg        vv = 1'b0, vl, vk, vo, vg, vt, vz;
    reg [2:0]  vm;
    reg [12:0] va;
    reg [30:0] vp;
    reg [31:0] vs, vL, vR;
    reg [6:0]  ve;
    reg [30:0] u9f, u9p;
    reg [31:0] u9R, u9s, u9L;
    reg        u9g, u9t;
    reg [31:0] u10s;
    reg        u10lav;

    wire [6:0]  es0 = sq[30:24], ep0 = pc3[30:24];
    wire [6:0]  em0 = (es0 > ep0) ? es0 : ep0;
    wire [31:0] xs1 = (u1ds >= 7'd32) ? 32'd0 : ({u1s[23:0], 8'd0} >> u1ds);
    wire [31:0] yp1 = (u1dp >= 7'd32) ? 32'd0 : ({u1p[23:0], 8'd0} >> u1dp);
    wire        lav1 = (u1m == M_LAVG);
    wire signed [50:0] rnd5 = 51'sd1 <<< (u5h - 5'd1);
    // normalizzazione (U9)
    wire [5:0]  tt8  = {1'b0, u8t5};
    reg  [5:0]  tt;                     // stadio V: arrotondamento preparato
    reg  [32:0] rr;
    reg         vbig;
    wire [32:0] mm0  = vbig ? (rr >> (tt - 6'd23)) : (rr << (6'd23 - tt));
    wire        ovf  = mm0[24];
    wire [23:0] mm   = ovf ? mm0[24:1] : mm0[23:0];
    wire signed [8:0] e9 = $signed({2'b00, ve}) + $signed({3'b000, tt}) + (ovf ? 9'sd1 : 9'sd0) - 9'sd31;

    always @(posedge clk) begin
        // U1
        u1v <= vc3 & ~rst; u1l <= lc3; u1k <= skip_b; u1o <= ovr_b; u1m <= mode_b; u1a <= ac3;
        u1w <= ma_b; u1h <= sh_b; u1p <= pc3; u1s <= sq; u1L <= lp; u1e <= em0;
        u1ds <= em0 - es0; u1dp <= em0 - ep0;
        u1g <= ({1'b0, pc3} > sq); u1t <= ({1'b0, pc3} < sq);
        // U2: allineamento sull'esponente maggiore (media logaritmica: valori in dB)
        u2v <= u1v & ~rst; u2l <= u1l; u2k <= u1k; u2o <= u1o; u2m <= u1m; u2a <= u1a; u2w <= u1w; u2h <= u1h;
        u2p <= u1p; u2s <= u1s; u2L <= u1L; u2e <= u1e; u2g <= u1g; u2t <= u1t;
        u2x <= lav1 ? u1s : xs1;
        u2y <= lav1 ? u1L : yp1;
        // U3: differenza
        u3v <= u2v & ~rst; u3l <= u2l; u3k <= u2k; u3o <= u2o; u3m <= u2m; u3a <= u2a; u3w <= u2w; u3h <= u2h;
        u3p <= u2p; u3s <= u2s; u3L <= u2L; u3e <= u2e; u3g <= u2g; u3t <= u2t;
        u3x <= u2x; u3d <= $signed({1'b0, u2y}) - $signed({1'b0, u2x});
        // U4, U5: prodotto per il peso
        u4v <= u3v & ~rst; u4l <= u3l; u4k <= u3k; u4o <= u3o; u4m <= u3m; u4a <= u3a; u4h <= u3h;
        u4p <= u3p; u4s <= u3s; u4L <= u3L; u4e <= u3e; u4g <= u3g; u4t <= u3t; u4x <= u3x;
        u4q <= $signed({1'b0, u3w}) * u3d;
        u5v <= u4v & ~rst; u5l <= u4l; u5k <= u4k; u5o <= u4o; u5m <= u4m; u5a <= u4a; u5h <= u4h;
        u5p <= u4p; u5s <= u4s; u5L <= u4L; u5e <= u4e; u5g <= u4g; u5t <= u4t; u5x <= u4x;
        u5q <= u4q;
        // U6: scorrimento con arrotondamento
        u6v <= u5v & ~rst; u6l <= u5l; u6k <= u5k; u6o <= u5o; u6m <= u5m; u6a <= u5a;
        u6p <= u5p; u6s <= u5s; u6L <= u5L; u6e <= u5e; u6g <= u5g; u6t <= u5t; u6x <= u5x;
        u6r <= (u5q + rnd5) >>> u5h;
        // U7: somma
        u7v <= u6v & ~rst; u7l <= u6l; u7k <= u6k; u7o <= u6o; u7m <= u6m; u7a <= u6a;
        u7p <= u6p; u7s <= u6s; u7L <= u6L; u7e <= u6e; u7g <= u6g; u7t <= u6t;
        u7R <= u6x + u6r[31:0];
        // U8: posizione del bit piu' alto
        u8v <= u7v & ~rst; u8l <= u7l; u8k <= u7k; u8o <= u7o; u8m <= u7m; u8a <= u7a;
        u8p <= u7p; u8s <= u7s; u8L <= u7L; u8e <= u7e; u8g <= u7g; u8t <= u7t;
        u8R <= u7R; u8t5 <= msb32(u7R); u8z <= (u7R == 32'd0);
        // V: somma di arrotondamento
        vv <= u8v & ~rst; vl <= u8l; vk <= u8k; vo <= u8o; vm <= u8m; va <= u8a;
        vp <= u8p; vs <= u8s; vL <= u8L; ve <= u8e; vg <= u8g; vt <= u8t; vR <= u8R; vz <= u8z;
        tt <= tt8; vbig <= (tt8 > 6'd23);
        rr <= {1'b0, u8R} + ((tt8 > 6'd23) ? (33'd1 << (tt8 - 6'd24)) : 33'd0);
        // U9: normalizzazione
        u9v <= vv & ~rst; u9l <= vl; u9k <= vk; u9o <= vo; u9m <= vm; u9a <= va;
        u9p <= vp; u9s <= vs; u9L <= vL; u9g <= vg; u9t <= vt; u9R <= vR;
        u9f <= (vz || e9 <= 9'sd0) ? 31'd0 : {e9[6:0], mm};
        // U10: nuovo stato del bin
        u10v <= u9v & ~rst; u10l <= u9l; u10k <= u9k; u10a <= u9a; u10lav <= (u9m == M_LAVG);
        if (u9m == M_LAVG)                 u10s <= u9o ? u9L : u9R;
        else if (u9o || u9m == M_LIVE)     u10s <= {1'b0, u9p};
        else if (u9m == M_MAX)             u10s <= u9g ? {1'b0, u9p} : u9s;
        else if (u9m == M_MIN)             u10s <= u9t ? {1'b0, u9p} : u9s;
        else                               u10s <= {1'b0, u9f};
    end

    always @(posedge clk)
        if (u10v && !u10k) smem[u10a] <= u10s;

    // ---------------- uscita: dB a 16 bit e pubblicazione ----------------
    wire [31:0] lo;
    lsdr_fft_trlog i_logb (.clk(clk), .x(u10s[30:0]), .l(lo));
    reg        o1v = 1'b0, o2v = 1'b0, o3v = 1'b0, o4v = 1'b0;
    reg        o1l, o2l, o3l, o4l, o1k, o2k, o3k, o4k, o1g, o2g, o3g;
    reg [12:0] o1a, o2a, o3a, o4a;
    reg [31:0] o1s, o2s, o3s;
    reg [15:0] o4d;
    reg [31:0] ob = 32'd0;
    wire [31:0] lsel = o3g ? o3s : lo;
    wire [16:0] lr = ({1'b0, lsel[31:16]}) + {16'd0, lsel[15]};
    always @(posedge clk) begin
        o1v <= u10v & ~rst; o1l <= u10l; o1k <= u10k; o1a <= u10a; o1s <= u10s; o1g <= u10lav;
        o2v <= o1v & ~rst;  o2l <= o1l;  o2k <= o1k;  o2a <= o1a;  o2s <= o1s;  o2g <= o1g;
        o3v <= o2v & ~rst;  o3l <= o2l;  o3k <= o2k;  o3a <= o2a;  o3s <= o2s;  o3g <= o2g;
        o4v <= o3v & ~rst;  o4l <= o3l;  o4k <= o3k;  o4a <= o3a;
        o4d <= lr[16] ? 16'hFFFF : lr[15:0];
        if (rst) begin
            ob <= 32'd0;
        end else if (o4v && o4l) begin
            ob <= ob + 32'd1;
            if (!o4k && (single || !hold)) begin
                tr_rb <= ~tr_rb; tr_tog <= ~tr_tog; tr_seq <= ob;
            end
        end
    end

    // metadati del blocco ritardati fino allo stadio O4 (15 cicli dopo C3)
    reg [19:0] md [0:14];
    integer i2;
    initial for (i2 = 0; i2 < 15; i2 = i2 + 1) md[i2] = 20'd0;
    always @(posedge clk) begin
        md[0] <= {vc3 & fc3, mode_b, n_new};
        for (i2 = 1; i2 < 15; i2 = i2 + 1) md[i2] <= md[i2 - 1];
    end
    assign st_v     = o4v & ~o4k;
    assign st_first = md[14][19];
    assign st_last  = o4l;
    assign st_ad    = o4a;
    assign st_d     = o4d;
    assign st_n     = md[14][15:0];
    assign st_mode  = md[14][18:16];
    assign st_blk   = ob;

    (* ram_style = "block" *) reg [15:0] tre [0:8191];
    (* ram_style = "block" *) reg [15:0] tro [0:8191];
    integer i1;
    initial for (i1 = 0; i1 < 8192; i1 = i1 + 1) begin tre[i1] = 16'd0; tro[i1] = 16'd0; end
    always @(posedge clk)
        if (o4v && !o4k) begin
            if (o4a[0]) tro[{~tr_rb, o4a[12:1]}] <= o4d;
            else        tre[{~tr_rb, o4a[12:1]}] <= o4d;
        end
    always @(posedge rclk) rdata <= {tro[raddr], tre[raddr]};
endmodule

// 10 log10 di un valore in virgola mobile {E[6:0], M[23:0]} (valore = M * 2^(E-24)), in unita' di 2^-24 dB.
// Latenza 3 cicli. E = 0 -> 0.
module lsdr_fft_trlog (
    input  wire        clk,
    input  wire [30:0] x,
    output reg  [31:0] l
);
    localparam [38:0] C30 = 39'd3232284966;      // 10 log10(2) * 2^30
    // (E-1) * 10log10(2) in unita' di 2^-24 dB, arrotondato: tabella in logica (128 x 32)
    reg [31:0] etab [0:127];
    integer q;
    initial for (q = 0; q < 128; q = q + 1) etab[q] = (q == 0) ? 32'd0 : ((((q - 1) * C30) + 39'd32) >> 6);
    (* rom_style = "block" *) reg [25:0] tv [0:2047];
    (* rom_style = "block" *) reg [15:0] ts [0:2047];
    initial begin
        $readmemh("lsdr_fft_trlog_v.mem", tv);
        $readmemh("lsdr_fft_trlog_s.mem", ts);
    end
    reg [25:0] v1, v2;
    reg [15:0] s1;
    reg [11:0] f1;
    reg [27:0] p2;
    reg [31:0] c1, c2;
    reg        z1, z2;
    always @(posedge clk) begin
        v1 <= tv[x[22:12]]; s1 <= ts[x[22:12]]; f1 <= x[11:0]; c1 <= etab[x[30:24]]; z1 <= (x[30:24] == 7'd0);
        z2 <= z1;
        p2 <= s1 * f1 + 28'd2048;               // arrotondamento dell'interpolazione nel prodotto
        c2 <= c1 + {6'd0, v1};                  // esponente + tabella, in parallelo al prodotto
        l  <= z2 ? 32'd0 : (c2 + {16'd0, p2[27:12]});
    end
endmodule
