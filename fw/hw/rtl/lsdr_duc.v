// lsdr_duc.v - catena di conversione in salita (DUC) per il TX, dominio l_clk.
//
//   sorgente -> FIR 15 prese (compensazione CIC e guadagno) -> semibanda x2 (escludibile)
//            -> CIC a interpolazione x R (5 stadi, R = 1..8192) -> NCO + mixer (e^{+j}) -> 12 bit -> DAC
//
// Funzionamento a richiesta: il framer TX dell'ADIF chiede un campione per periodo di campionamento ('req');
// gli stadi lavorano piu' veloci del bisogno e si fermano quando la coda a valle e' piena (code in RAM
// distribuita tra gli stadi, crediti per i campioni in volo). Se alla richiesta la coda d'uscita e' vuota il
// DAC riceve zero e il contatore di svuotamenti avanza.
//
// Formati: dati interni I/Q a 24 bit (fondo scala 2^23). Uscita 12 bit = round(y * 2^-12) saturato.
//   FIR: y = sat24(round(sum c[k] x[n-k] / 2^16)), coefficienti Q2.16 (lsdr_dsp_fir).
//   Semibanda: per ogni ingresso x[n] due uscite, y[2n] = sat24(round(sum_{i=0..23} g_i x[n-i] / 2^16)),
//              g_i = 2 h[2i] (h = semibanda a 47 prese della DDC, simmetrico), y[2n+1] = x[n-11].
//   CIC: pettini alla frequenza d'ingresso, inserimento di R-1 zeri, integratori alla frequenza d'uscita,
//        aritmetica modulo 2^96, guadagno R^4, scala come la DDC (lsdr_dsp_cic_scale):
//        out = sat24(sat32((v << 8) >>> sh) * C / 2^25 arrotondato), sh = ceil(log2 R^4) - g,
//        C = round(2^(ceil(log2 R^4) + 17) / R^4).
//   Mixer: fase = n * inc + poff (n = campioni d'uscita dall'avvio), cos/sin a 18 bit della tabella dell'NCO,
//          yi = xi cos - xq sin, yq = xi sin + xq cos, uscita = sat12((s + 2^28) >>> 29).
`timescale 1ns / 1ps

// ---------------------------------------------------------------------------
// Coda sincrona con prima parola sempre visibile (RAM distribuita)
// ---------------------------------------------------------------------------
module lsdr_duc_fifo #(parameter W = 48, parameter AW = 4) (
    input  wire          clk,
    input  wire          clr,
    input  wire          wr,
    input  wire [W-1:0]  din,
    input  wire          rd,
    output wire [W-1:0]  dout,
    output wire          empty,
    output wire [AW:0]   cnt
);
    (* ram_style = "distributed" *) reg [W-1:0] m [0:(1 << AW) - 1];
    reg [AW:0] wp = 0, rp = 0;
    always @(posedge clk) begin
        if (wr) m[wp[AW-1:0]] <= din;
        if (clr) begin
            wp <= 0; rp <= 0;
        end else begin
            if (wr) wp <= wp + 1'b1;
            if (rd) rp <= rp + 1'b1;
        end
    end
    assign dout  = m[rp[AW-1:0]];
    assign empty = (wp == rp);
    assign cnt   = wp - rp;
endmodule

// ---------------------------------------------------------------------------
// Semibanda a interpolazione x2, un canale. Ingressi spaziati >= 2 clock.
// Latenza: uscita pari 9 cicli dopo in_valid (out_valid), dispari 10 cicli dopo.
// ---------------------------------------------------------------------------
module lsdr_duc_hb_ch (
    input  wire               clk,
    input  wire               clr,
    input  wire               in_valid,
    input  wire signed [23:0] in_x,
    output reg                out_valid,
    output reg  signed [23:0] out_y,
    output reg                ovf
);
    `include "lsdr_dsp_hb_coef.vh"
    localparam NP = 12;
    reg signed [23:0] d [0:23];
    reg signed [24:0] pa [0:NP-1];
    reg signed [42:0] prod [0:NP-1];
    reg signed [44:0] s1 [0:5];
    reg signed [45:0] s2 [0:2];
    reg signed [45:0] s2r [0:2];
    reg signed [47:0] e0, e1, rnd;
    reg signed [23:0] c0, c1, c2, c3, c4, c5, c6, c7;   // ramo centrale: x[n-11]
    reg t0, tA, tB, tC, tD, tE, tF, tG, tH;
    integer k;

    always @(posedge clk) begin
        if (in_valid) begin
            d[0] <= in_x;
            for (k = 1; k < 24; k = k + 1) d[k] <= d[k-1];
        end
        // A: pre-somma simmetrica (g_i = g_{23-i})
        for (k = 0; k < NP; k = k + 1) pa[k] <= d[k] + d[23-k];
        c0 <= d[11];
        // B: prodotti per 2 h[2k]
        for (k = 0; k < NP; k = k + 1) prod[k] <= pa[k] * (hbc(k) <<< 1);     // 2 h[2k] sta in 18 bit
        c1 <= c0;
        // C, D: albero di somme
        for (k = 0; k < 6; k = k + 1) s1[k] <= prod[2*k] + prod[2*k+1];
        c2 <= c1;
        for (k = 0; k < 3; k = k + 1) s2[k] <= s1[2*k] + s1[2*k+1];
        c3 <= c2;
        for (k = 0; k < 3; k = k + 1) s2r[k] <= s2[k];
        c4 <= c3;
        // E: due somme parziali, +2^15 di arrotondamento
        e0 <= s2r[0] + s2r[1];
        e1 <= s2r[2] + 48'sd32768;
        c5 <= c4;
        // F
        rnd <= e0 + e1;
        c6 <= c5;
        c7 <= c6;
    end

    wire sat_hi = ~rnd[47] & (|rnd[46:39]);
    wire sat_lo =  rnd[47] & ~(&rnd[46:39]);

    always @(posedge clk) begin
        if (clr) begin
            t0 <= 1'b0; tA <= 1'b0; tB <= 1'b0; tC <= 1'b0; tD <= 1'b0; tE <= 1'b0; tF <= 1'b0; tG <= 1'b0; tH <= 1'b0;
            out_valid <= 1'b0; ovf <= 1'b0;
        end else begin
            t0 <= in_valid;
            tA <= t0; tB <= tA; tC <= tB; tD <= tC; tE <= tD; tF <= tE; tH <= tG;
            tG <= tF;
            out_valid <= tG | tH;
            if (tG) begin                                  // uscita pari: ramo filtrante
                out_y <= sat_hi ? 24'sh7FFFFF : sat_lo ? 24'sh800000 : rnd[39:16];
                if (sat_hi | sat_lo) ovf <= 1'b1;
            end else if (tH) begin                         // uscita dispari: ramo centrale (guadagno 1)
                out_y <= c7;
            end
        end
    end

    initial begin
        for (k = 0; k < 24; k = k + 1) d[k] = 0;
        t0 = 0; tA = 0; tB = 0; tC = 0; tD = 0; tE = 0; tF = 0; tG = 0; tH = 0; out_valid = 0; ovf = 0;
    end
endmodule

// ---------------------------------------------------------------------------
// CIC a interpolazione, un canale: 5 pettini e 5 integratori a 96 bit in 4 blocchi da 24 bit sfalsati di un
// ciclo (riporto registrato). Un passo (= un campione d'uscita) ogni >= 2 cicli.
//   ciclo k dopo il passo: pettine s, blocco j aggiornato a k = s + j (solo nei passi con ingresso nuovo);
//   integratore s, blocco j a k = 5 + s + j (ingresso nullo nei passi senza campione nuovo).
//   v (96 bit) valido nel ciclo 13.
// ---------------------------------------------------------------------------
module lsdr_duc_cic_ch (
    input  wire        clk,
    input  wire        clr,
    input  wire [23:0] x,          // campione nuovo, valido nel ciclo 0 dei passi con psr[0]
    input  wire [8:0]  psr,        // passo con campione nuovo, ritardato di 0..8 cicli
    input  wire [12:0] vsr,        // passo, ritardato di 0..12 cicli
    output wire [95:0] v
);
    reg [2:0] sgd = 3'd0;
    always @(posedge clk) begin
        sgd[0] <= x[23];
        sgd[1] <= sgd[0];
        sgd[2] <= sgd[1];
    end

    // ------------------------- pettini (frequenza d'ingresso) -------------------------
    reg [23:0] pv [0:19];
    reg [23:0] yv [0:19];
    reg        cb [0:19];
    reg [23:0] acc [0:19];
    reg        cry [0:19];
    integer i;
    initial for (i = 0; i < 20; i = i + 1) begin pv[i] = 0; yv[i] = 0; cb[i] = 0; acc[i] = 0; cry[i] = 0; end

    genvar s, j;
    generate
        for (s = 0; s < 5; s = s + 1) begin : gc_s
            for (j = 0; j < 4; j = j + 1) begin : gc_j
                wire [23:0] xin;
                wire        ci;
                if (s == 0) begin : g_x0
                    if (j == 0) begin : g_c0
                        assign xin = x;
                    end else begin : g_cn
                        assign xin = {24{sgd[j-1]}};
                    end
                end else begin : g_xn
                    assign xin = yv[(s-1)*4 + j];
                end
                if (j == 0) begin : g_b0
                    assign ci = 1'b1;
                end else begin : g_bn
                    assign ci = cb[s*4 + j - 1];
                end
                wire [24:0] df = {1'b0, xin} + {1'b0, ~pv[s*4 + j]} + {24'd0, ci};
                always @(posedge clk) begin
                    if (clr) begin
                        pv[s*4 + j] <= 24'd0; yv[s*4 + j] <= 24'd0; cb[s*4 + j] <= 1'b0;
                    end else if (psr[s + j]) begin
                        pv[s*4 + j] <= xin;
                        yv[s*4 + j] <= df[23:0];
                        cb[s*4 + j] <= df[24];
                    end
                end
            end
        end

        // ------------------------- integratori (frequenza d'uscita) -------------------------
        for (s = 0; s < 5; s = s + 1) begin : gi_s
            for (j = 0; j < 4; j = j + 1) begin : gi_j
                wire [23:0] a_in;
                wire        ci;
                if (s == 0) begin : g_in0
                    assign a_in = psr[5 + j] ? yv[16 + j] : 24'd0;
                end else begin : g_inn
                    assign a_in = acc[(s-1)*4 + j];
                end
                if (j == 0) begin : g_ci0
                    assign ci = 1'b0;
                end else begin : g_cin
                    assign ci = cry[s*4 + j - 1];
                end
                wire [24:0] sm = {1'b0, acc[s*4 + j]} + {1'b0, a_in} + {24'd0, ci};
                always @(posedge clk) begin
                    if (clr) begin
                        acc[s*4 + j] <= 24'd0; cry[s*4 + j] <= 1'b0;
                    end else if (vsr[5 + s + j]) begin
                        acc[s*4 + j] <= sm[23:0];
                        cry[s*4 + j] <= sm[24];
                    end
                end
            end
        end
    endgenerate

    // ------------------------- riallineamento dei blocchi (ciclo 13) -------------------------
    reg [23:0] z0_1, z0_2, z0_3, z1_1, z1_2, z2_1;
    always @(posedge clk) begin
        z0_1 <= acc[16]; z0_2 <= z0_1; z0_3 <= z0_2;
        z1_1 <= acc[17]; z1_2 <= z1_1;
        z2_1 <= acc[18];
    end
    assign v = {acc[19], z2_1, z1_2, z0_3};
endmodule

// ---------------------------------------------------------------------------
// Mixer di salita e riduzione a 12 bit. Un campione per ciclo al massimo. Latenza 10 cicli.
// ---------------------------------------------------------------------------
module lsdr_duc_mix (
    input  wire               clk,
    input  wire               rstn,
    input  wire        [31:0] nco_inc,
    input  wire        [31:0] nco_poff,
    input  wire               in_valid,
    input  wire signed [23:0] in_i,
    input  wire signed [23:0] in_q,
    output reg                out_valid,
    output reg  signed [11:0] out_i,
    output reg  signed [11:0] out_q,
    output reg                ovf
);
    wire               nv;
    wire signed [17:0] cs, sn;
    lsdr_dsp_nco i_nco (.clk(clk), .rstn(rstn), .en(in_valid), .inc(nco_inc), .poff(nco_poff),
                        .v_out(nv), .cos_o(cs), .sin_o(sn));

    reg signed [23:0] di [0:4];
    reg signed [23:0] dq [0:4];
    integer k;
    always @(posedge clk) begin
        di[0] <= in_i; dq[0] <= in_q;
        for (k = 1; k < 5; k = k + 1) begin di[k] <= di[k-1]; dq[k] <= dq[k-1]; end
    end

    reg signed [23:0] a_i, a_q;
    reg signed [17:0] a_c, a_s;
    reg signed [41:0] p_ic, p_qs, p_is, p_qc;
    reg signed [42:0] s_i, s_q;
    reg va = 1'b0, vb = 1'b0, vc = 1'b0, vd = 1'b0;
    reg signed [42:0] r_i, r_q;
    always @(posedge clk) begin
        a_i <= di[4]; a_q <= dq[4]; a_c <= cs; a_s <= sn;
        p_ic <= a_i * a_c;
        p_qs <= a_q * a_s;
        p_is <= a_i * a_s;
        p_qc <= a_q * a_c;
        s_i <= p_ic - p_qs;
        s_q <= p_is + p_qc;
        r_i <= s_i + 43'sd268435456;          // + 2^28
        r_q <= s_q + 43'sd268435456;
    end
    wire signed [13:0] qi = r_i >>> 29;
    wire signed [13:0] qq = r_q >>> 29;
    wire hi_i = (qi > 14'sd2047), lo_i = (qi < -14'sd2048);
    wire hi_q = (qq > 14'sd2047), lo_q = (qq < -14'sd2048);

    always @(posedge clk) begin
        if (!rstn) begin
            va <= 1'b0; vb <= 1'b0; vc <= 1'b0; vd <= 1'b0; out_valid <= 1'b0; ovf <= 1'b0;
        end else begin
            va <= nv; vb <= va; vc <= vb; vd <= vc;
            out_valid <= vd;
            if (vd) begin
                out_i <= hi_i ? 12'sd2047 : lo_i ? -12'sd2048 : qi[11:0];
                out_q <= hi_q ? 12'sd2047 : lo_q ? -12'sd2048 : qq[11:0];
                if (hi_i | lo_i | hi_q | lo_q) ovf <= 1'b1;
            end
        end
    end
endmodule

// ---------------------------------------------------------------------------
// DUC completa
// ---------------------------------------------------------------------------
module lsdr_duc #(parameter NTAPS = 15) (
    input  wire               clk,           // l_clk
    input  wire               rstn,          // 0 = ferma e azzerata
    input  wire        [31:0] cfg_nco_inc,
    input  wire        [31:0] cfg_nco_poff,
    input  wire        [12:0] cfg_cic_rm1,
    input  wire        [6:0]  cfg_cic_sh,
    input  wire        [17:0] cfg_cic_c,
    input  wire               cfg_hb_en,
    input  wire               cfg_fir_we,
    input  wire        [5:0]  cfg_fir_addr,
    input  wire signed [17:0] cfg_fir_data,
    // sorgente (prima parola sempre visibile)
    input  wire               src_valid,
    input  wire        [47:0] src_data,      // {I24, Q24}
    output wire               src_rd,
    // uscita verso il framer TX
    input  wire               req,           // un campione per periodo di campionamento
    output reg  signed [11:0] out_i,
    output reg  signed [11:0] out_q,
    output reg                underrun,      // impulso: richiesta con coda d'uscita vuota
    output wire        [3:0]  ovf            // {mixer, CIC, semibanda, FIR}
);
    wire clr = ~rstn;
    wire cic_rd, mix_rd;

    // ---------------- FIR ----------------
    wire        f1_empty, fir_v, fir_ovf;
    wire [4:0]  f1_cnt;
    wire [47:0] f1_dout;
    wire signed [23:0] fir_i, fir_q;
    reg  [3:0]  infl1 = 4'd0;
    wire        acc1 = src_valid & ({1'b0, f1_cnt} + {2'b0, infl1} <= 6'd12);
    assign src_rd = acc1;
    always @(posedge clk)
        if (clr) infl1 <= 4'd0;
        else infl1 <= infl1 + {3'd0, acc1} - {3'd0, fir_v};
    lsdr_dsp_fir #(.NTAPS(NTAPS)) i_fir (.clk(clk), .clr(clr), .cfg_we(cfg_fir_we), .cfg_addr(cfg_fir_addr),
        .cfg_data(cfg_fir_data), .in_valid(acc1), .in_i($signed(src_data[47:24])), .in_q($signed(src_data[23:0])),
        .out_valid(fir_v), .out_i(fir_i), .out_q(fir_q), .ovf(fir_ovf));

    // ---------------- semibanda x2 ----------------
    wire        hb_rd, f2_empty, hb_v, hb_ovf_i, hb_ovf_q;
    wire [6:0]  f2_cnt;
    wire [47:0] f2_dout;
    wire signed [23:0] hb_i, hb_q;
    lsdr_duc_fifo #(.W(48), .AW(4)) i_f1 (.clk(clk), .clr(clr), .wr(fir_v), .din({fir_i, fir_q}),
        .rd(cfg_hb_en ? hb_rd : cic_rd), .dout(f1_dout), .empty(f1_empty), .cnt(f1_cnt));

    reg  [5:0]  infl2 = 6'd0;
    reg         hb_gap = 1'b0;                 // ingressi spaziati di 2 cicli
    assign hb_rd = cfg_hb_en & ~f1_empty & ~hb_gap & ({1'b0, f2_cnt} + {2'b0, infl2} <= 8'd60);
    always @(posedge clk) begin
        if (clr) begin
            infl2 <= 6'd0; hb_gap <= 1'b0;
        end else begin
            hb_gap <= hb_rd;
            infl2  <= infl2 + (hb_rd ? 6'd2 : 6'd0) - {5'd0, hb_v};
        end
    end
    wire hb_vq;
    lsdr_duc_hb_ch i_hbi (.clk(clk), .clr(clr), .in_valid(hb_rd), .in_x($signed(f1_dout[47:24])),
                          .out_valid(hb_v), .out_y(hb_i), .ovf(hb_ovf_i));
    lsdr_duc_hb_ch i_hbq (.clk(clk), .clr(clr), .in_valid(hb_rd), .in_x($signed(f1_dout[23:0])),
                          .out_valid(hb_vq), .out_y(hb_q), .ovf(hb_ovf_q));
    lsdr_duc_fifo #(.W(48), .AW(6)) i_f2 (.clk(clk), .clr(clr), .wr(hb_v), .din({hb_i, hb_q}),
        .rd(cic_rd & cfg_hb_en), .dout(f2_dout), .empty(f2_empty), .cnt(f2_cnt));

    // ---------------- CIC x R ----------------
    wire        c_empty = cfg_hb_en ? f2_empty : f1_empty;
    wire [47:0] c_dout  = cfg_hb_en ? f2_dout : f1_dout;
    wire        f3_empty, cic_v, cic_vq, cic_ovf_i, cic_ovf_q;
    wire [6:0]  f3_cnt;
    wire [47:0] f3_dout;
    wire signed [23:0] cic_i, cic_q;
    reg  [12:0] ccnt = 13'd0;                   // 0: il prossimo passo prende un campione nuovo
    reg         c_gap = 1'b0;
    reg  [5:0]  infl3 = 6'd0;
    wire        need = (ccnt == 13'd0);
    wire        step = ~c_gap & (~need | ~c_empty) & ({1'b0, f3_cnt} + {2'b0, infl3} <= 8'd60);
    assign      cic_rd = step & need;
    (* max_fanout = 24, shreg_extract = "no" *) reg [12:0] vsr = 13'd0;
    (* max_fanout = 24, shreg_extract = "no" *) reg [8:0]  psr = 9'd0;
    reg  [23:0] cxi = 24'd0, cxq = 24'd0;
    reg         vok = 1'b0;
    always @(posedge clk) begin
        if (clr) begin
            ccnt <= 13'd0; c_gap <= 1'b0; infl3 <= 6'd0; vsr <= 13'd0; psr <= 9'd0; vok <= 1'b0;
        end else begin
            c_gap <= step;
            if (step) ccnt <= need ? cfg_cic_rm1 : ccnt - 13'd1;
            vsr <= {vsr[11:0], step};
            psr <= {psr[7:0], cic_rd};
            vok <= vsr[12];
            infl3 <= infl3 + {5'd0, step} - {5'd0, cic_v};
        end
        if (cic_rd) begin cxi <= c_dout[47:24]; cxq <= c_dout[23:0]; end
    end
    wire [95:0] vi, vq;
    lsdr_duc_cic_ch i_cci (.clk(clk), .clr(clr), .x(cxi), .psr(psr), .vsr(vsr), .v(vi));
    lsdr_duc_cic_ch i_ccq (.clk(clk), .clr(clr), .x(cxq), .psr(psr), .vsr(vsr), .v(vq));
    lsdr_dsp_cic_scale i_csi (.clk(clk), .clr(clr), .in_valid(vok), .v(vi), .sh(cfg_cic_sh), .c(cfg_cic_c),
                              .out_valid(cic_v), .out(cic_i), .ovf(cic_ovf_i));
    lsdr_dsp_cic_scale i_csq (.clk(clk), .clr(clr), .in_valid(vok), .v(vq), .sh(cfg_cic_sh), .c(cfg_cic_c),
                              .out_valid(cic_vq), .out(cic_q), .ovf(cic_ovf_q));
    lsdr_duc_fifo #(.W(48), .AW(6)) i_f3 (.clk(clk), .clr(clr), .wr(cic_v), .din({cic_i, cic_q}),
        .rd(mix_rd), .dout(f3_dout), .empty(f3_empty), .cnt(f3_cnt));

    // ---------------- NCO + mixer, 12 bit ----------------
    wire        f4_empty, mix_v, mix_ovf;
    wire [4:0]  f4_cnt;
    wire [23:0] f4_dout;
    wire signed [11:0] mx_i, mx_q;
    reg  [4:0]  infl4 = 5'd0;
    assign      mix_rd = ~f3_empty & ({1'b0, f4_cnt} + {1'b0, infl4} <= 6'd12);
    always @(posedge clk)
        if (clr) infl4 <= 5'd0;
        else infl4 <= infl4 + {4'd0, mix_rd} - {4'd0, mix_v};
    lsdr_duc_mix i_mix (.clk(clk), .rstn(rstn), .nco_inc(cfg_nco_inc), .nco_poff(cfg_nco_poff),
        .in_valid(mix_rd), .in_i($signed(f3_dout[47:24])), .in_q($signed(f3_dout[23:0])),
        .out_valid(mix_v), .out_i(mx_i), .out_q(mx_q), .ovf(mix_ovf));
    lsdr_duc_fifo #(.W(24), .AW(4)) i_f4 (.clk(clk), .clr(clr), .wr(mix_v), .din({mx_i, mx_q}),
        .rd(req & ~f4_empty), .dout(f4_dout), .empty(f4_empty), .cnt(f4_cnt));

    // ---------------- uscita ----------------
    always @(posedge clk) begin
        underrun <= 1'b0;
        if (clr) begin
            out_i <= 12'sd0; out_q <= 12'sd0;
        end else if (req) begin
            if (f4_empty) begin
                out_i <= 12'sd0; out_q <= 12'sd0; underrun <= 1'b1;
            end else begin
                out_i <= f4_dout[23:12]; out_q <= f4_dout[11:0];
            end
        end
    end

    assign ovf = {mix_ovf, cic_ovf_i | cic_ovf_q, hb_ovf_i | hb_ovf_q, fir_ovf};
endmodule
