// lsdr_fft_core.v - FFT/IFFT a flusso continuo, pipeline SDF radix-2^2 DIF, N = 2^L con L = 6..13.
// Modello di riferimento bit-exact: tools/fft_model.py (stessi stadi, stessi arrotondamenti).
//
// Ingresso: un campione complesso a 24 bit per impulso di in_valid, anche a cicli consecutivi
// (il nucleo gira sul clock a meta' frequenza di lsdr_fft). Ogni campione porta un'etichetta "tag" = posizione nel flusso
// (mod 8192): ogni stadio con ritardo d emette il campione di posizione tag - d, quindi controlli,
// rotazioni e indirizzi d'uscita si ricavano dall'etichetta, senza contatori da allineare.
// Stadi (ritardo d in campioni): p0 BF2II 4096 + MUL T8192 | p1 BF2I 2048, BF2II 1024 + MUL T4096 |
// p2 512, 256 + T1024 | p3 128, 64 + T256 | p4 32, 16 + T64 | p5 8, 4 + T16 | p6 2, 1.
// Sono attivi gli stadi con d <= N/2; se L e' dispari il primo BF2II attivo lavora in modo radix-2.
// Uscita: X[bitrev(j)] con j = out_tag mod N (ordine bit-reverse), 38 bit con segno per componente.
// Larghezze: dopo s farfalle 25 + s bit (limite |componente| <= 2^s * sqrt(2) * 2^23).
`timescale 1ns / 1ps

// ---------------------------------------------------------------------------------------------
// Farfalla radix-2 SDF con ritardo DL (potenza di 2). JMODE = 1: BF2II (moltiplica per -j gli
// ingressi nell'ultimo quarto del blocco di 4*DL, salvo in modo radix-2).
// ---------------------------------------------------------------------------------------------
module lsdr_fft_bf #(
    parameter DL = 1,
    parameter WI = 24,
    parameter WO = 25,
    parameter JMODE = 0
) (
    input  wire                 clk,
    input  wire                 rst,
    input  wire                 en,
    input  wire                 r2,
    input  wire                 v_in,
    input  wire [12:0]          tag_in,
    input  wire signed [WI-1:0] xr,
    input  wire signed [WI-1:0] xi,
    output reg                  v_out,
    output reg  [12:0]          tag_out,
    output reg  signed [WO-1:0] yr,
    output reg  signed [WO-1:0] yi
);
    localparam LD = $clog2(DL);

    wire fill = ~tag_in[LD];                                 // (pos mod 2DL) < DL
    wire jq;
    generate
        if (JMODE && (LD + 1 < 13)) begin : gj
            assign jq = ~r2 & tag_in[LD+1] & tag_in[LD];     // (pos mod 4DL) >= 3DL
        end else begin : gnj
            assign jq = 1'b0;
        end
    endgenerate

    wire signed [WO-1:0] er = xr;                            // estensione di segno
    wire signed [WO-1:0] ei = xi;
    wire signed [WO-1:0] br = jq ? ei : er;                  // (a + jb)(-j) = b - ja
    wire signed [WO-1:0] bi = jq ? -er : ei;

    // linea di ritardo circolare di DL campioni (lettura anticipata: dato pronto dopo 1 ciclo)
    wire signed [WO-1:0] ar, ai;
    wire signed [WO-1:0] sr = ar + br, si = ai + bi;
    wire signed [WO-1:0] dr = ar - br, di = ai - bi;
    wire [2*WO-1:0] din = fill ? {br, bi} : {dr, di};
    wire we = v_in & en;

    generate
        if (DL == 1) begin : g1
            reg [2*WO-1:0] m = {2*WO{1'b0}};
            always @(posedge clk) if (we) m <= din;
            assign ar = m[2*WO-1:WO];
            assign ai = m[WO-1:0];
        end else if (DL < 64) begin : gm
            // RAM distribuita, lettura registrata con indirizzo anticipato: nel ciclo della scrittura si legge
            // gia' la posizione successiva (wp + 1), pronta per un campione al ciclo dopo
            reg [2*WO-1:0] mem [0:DL-1];
            reg [LD-1:0]   wp = {LD{1'b0}};
            reg [2*WO-1:0] rd = {2*WO{1'b0}};
            wire [LD-1:0]  ra = we ? wp + 1'b1 : wp;
            always @(posedge clk) begin
                if (we) begin
                    mem[wp] <= din;
                    wp <= wp + 1'b1;
                end
                rd <= mem[ra];
            end
            assign ar = rd[2*WO-1:WO];
            assign ai = rd[WO-1:0];
            integer k;
            initial for (k = 0; k < DL; k = k + 1) mem[k] = {2*WO{1'b0}};
        end else begin : gb
            // BRAM a doppia porta semplice, latenza di lettura 1 ciclo (senza registro d'uscita: a meta'
            // frequenza il clock-to-out della BRAM sta nel periodo). Indirizzo anticipato come sopra.
            (* ram_style = "block" *) reg [2*WO-1:0] mem [0:DL-1];
            reg [LD-1:0]   wp = {LD{1'b0}};
            reg [2*WO-1:0] rd = {2*WO{1'b0}};
            wire [LD-1:0]  ra = we ? wp + 1'b1 : wp;
            always @(posedge clk) begin
                if (we) begin
                    mem[wp] <= din;
                    wp <= wp + 1'b1;
                end
                rd <= mem[ra];
            end
            assign ar = rd[2*WO-1:WO];
            assign ai = rd[WO-1:0];
            integer k;
            initial for (k = 0; k < DL; k = k + 1) mem[k] = {2*WO{1'b0}};
        end
    endgenerate

    always @(posedge clk) begin
        v_out <= v_in & ~rst;
        if (en) begin
            tag_out <= tag_in - DL[12:0];
            yr <= fill ? ar : sr;
            yi <= fill ? ai : si;
        end else begin
            tag_out <= tag_in;
            yr <= er;
            yi <= ei;
        end
    end
    initial v_out = 1'b0;
endmodule

// ---------------------------------------------------------------------------------------------
// Rotazione dopo un BF2II con ritardo D: y = round(x * W_T^e), twiddle a 25 bit (1.0 = 2^23),
// tabella del quarto d'onda (T/4 voci) piu' rotazione di q quarti di giro sul twiddle.
//   radix-2^2: o = tag, k1 = o[LD+1], k2 = o[LD], n3 = o mod D, e = n3 * (k1 + 2 k2)
//   radix-2  : k = o[LD], n = o mod D, e = k * n * T / (2D)
// en = 0: e = 0 (identita' esatta). Latenza fissa LAT cicli (nessun ritardo in campioni).
// Prodotti larghi: x diviso in parti da 17 bit (NCH = 2 o 3), un DSP48E1 per parte e componente.
// ---------------------------------------------------------------------------------------------
module lsdr_fft_mul #(
    parameter D = 1024,
    parameter T = 4096,
    parameter W = 28,
    parameter ROMFILE = "lsdr_fft_tw4096.mem"
) (
    input  wire                clk,
    input  wire                rst,
    input  wire                en,
    input  wire                r2,
    input  wire                v_in,
    input  wire [12:0]         tag_in,
    input  wire signed [W-1:0] xr,
    input  wire signed [W-1:0] xi,
    output wire                v_out,
    output wire [12:0]         tag_out,
    output reg  signed [W-1:0] yr,
    output reg  signed [W-1:0] yi
);
    localparam LD  = $clog2(D);
    localparam LT  = $clog2(T);
    localparam SH  = LT - 1 - LD;                // log2(T / 2D): 0 per T = 2D, 1 per T = 4D
    localparam NCH = (W > 34) ? 3 : 2;
    localparam LAT = (NCH == 3) ? 12 : 11;

    // ---- c0: esponente ----
    wire [LT-1:0] n  = tag_in[LD-1:0];
    wire          k2 = tag_in[LD];
    wire          k1;
    generate
        if (LD + 1 < 13) begin : gk1
            assign k1 = tag_in[LD+1];
        end else begin : gk0
            assign k1 = 1'b0;
        end
    endgenerate
    wire [LT-1:0] e_r2 = k2 ? (n << SH) : {LT{1'b0}};
    wire [LT-1:0] e_44 = (k1 ? n : {LT{1'b0}}) + (k2 ? (n << 1) : {LT{1'b0}});
    reg  [LT-1:0] e0;
    reg  signed [W-1:0] x0r, x0i;
    always @(posedge clk) begin
        e0  <= ~en ? {LT{1'b0}} : r2 ? e_r2 : e_44;
        x0r <= xr; x0i <= xi;
    end

    // ---- c1..c3: tabella e rotazione del twiddle ----
    reg [49:0] rom [0:T/4-1];
    initial $readmemh(ROMFILE, rom);
    reg [1:0]  q1 = 2'd0, q2 = 2'd0, q3 = 2'd0;
    reg [LT-3:0] a1;
    reg [49:0] w2, w3;
    reg signed [24:0] tr, ti;
    reg signed [W-1:0] x1r, x1i, x2r, x2i, x3r, x3i, x4r, x4i;
    always @(posedge clk) begin
        q1 <= e0[LT-1:LT-2];  a1 <= e0[LT-3:0];  x1r <= x0r; x1i <= x0i;
        w2 <= rom[a1];        q2 <= q1;          x2r <= x1r; x2i <= x1i;
        w3 <= w2;             q3 <= q2;          x3r <= x2r; x3i <= x2i;
        case (q3)                                // W^e = (-j)^q * W^r
        2'd0: begin tr <=  $signed(w3[49:25]); ti <=  $signed(w3[24:0]);  end
        2'd1: begin tr <=  $signed(w3[24:0]);  ti <= -$signed(w3[49:25]); end
        2'd2: begin tr <= -$signed(w3[49:25]); ti <= -$signed(w3[24:0]);  end
        default: begin tr <= -$signed(w3[24:0]); ti <= $signed(w3[49:25]); end
        endcase
        x4r <= x3r; x4i <= x3i;
    end

    // ---- c5..c7: prodotti parziali (registri A/B, M, P nei DSP) ----
    // parte k: 0 = bit 16:0 (senza segno), 1 = bit 33:17 (senza segno, se NCH = 3) o bit W-1:17,
    // 2 = bit W-1:34 (con segno)
    wire signed [17:0] cr0 = {1'b0, x4r[16:0]};
    wire signed [17:0] ci0 = {1'b0, x4i[16:0]};
    wire signed [17:0] cr1, ci1, cr2, ci2;
    generate
        if (NCH == 2) begin : gc2
            assign cr1 = $signed(x4r[W-1:17]);
            assign ci1 = $signed(x4i[W-1:17]);
            assign cr2 = 18'sd0;
            assign ci2 = 18'sd0;
        end else begin : gc3
            assign cr1 = {1'b0, x4r[33:17]};
            assign ci1 = {1'b0, x4i[33:17]};
            assign cr2 = $signed(x4r[W-1:34]);
            assign ci2 = $signed(x4i[W-1:34]);
        end
    endgenerate

    // somme per parte (vettori piatti, una fetta da 44 bit per parte)
    reg [3*44-1:0] sre = {3*44{1'b0}};           // parte reale:      xr_k*tr - xi_k*ti
    reg [3*44-1:0] sim = {3*44{1'b0}};           // parte immaginaria: xr_k*ti + xi_k*tr
    genvar g;
    generate
        for (g = 0; g < NCH; g = g + 1) begin : gp
            reg signed [17:0] a_rr, a_ii, a_ri, a_ir;
            reg signed [24:0] b_rr, b_ii, b_ri, b_ir;
            reg signed [42:0] m_rr, m_ii, m_ri, m_ir, p_rr, p_ii, p_ri, p_ir;
            wire signed [17:0] cg_r = (g == 0) ? cr0 : (g == 1) ? cr1 : cr2;
            wire signed [17:0] cg_i = (g == 0) ? ci0 : (g == 1) ? ci1 : ci2;
            always @(posedge clk) begin
                a_rr <= cg_r; b_rr <= tr;   a_ii <= cg_i; b_ii <= ti;
                a_ri <= cg_r; b_ri <= ti;   a_ir <= cg_i; b_ir <= tr;
                m_rr <= a_rr * b_rr;  m_ii <= a_ii * b_ii;  m_ri <= a_ri * b_ri;  m_ir <= a_ir * b_ir;
                p_rr <= m_rr;  p_ii <= m_ii;  p_ri <= m_ri;  p_ir <= m_ir;
                sre[44*g +: 44] <= p_rr - p_ii;
                sim[44*g +: 44] <= p_ri + p_ir;
            end
        end
    endgenerate

    // ---- somma delle parti e arrotondamento: y = (S + 2^22) >>> 23 ----
    localparam SW = W + 25;                      // larghezza sufficiente per S
    reg signed [SW-1:0] s1r, s1i, s2r, s2i;
    wire signed [SW-1:0] z0r = $signed(sre[43:0]),   z0i = $signed(sim[43:0]);
    wire signed [SW-1:0] z1r = $signed(sre[87:44]),  z1i = $signed(sim[87:44]);
    wire signed [SW-1:0] z2r = $signed(sre[131:88]), z2i = $signed(sim[131:88]);
    generate
        if (NCH == 2) begin : gs2
            always @(posedge clk) begin
                s2r <= z0r + (z1r <<< 17);
                s2i <= z0i + (z1i <<< 17);
            end
        end else begin : gs3
            reg signed [SW-1:0] h2r, h2i;            // parte alta ritardata come s1
            always @(posedge clk) begin
                s1r <= z0r + (z1r <<< 17);
                s1i <= z0i + (z1i <<< 17);
                h2r <= z2r;
                h2i <= z2i;
                s2r <= s1r + (h2r <<< 34);
                s2i <= s1i + (h2i <<< 34);
            end
        end
    endgenerate
    wire signed [SW-23:0] hr = s2r[SW-1:22];     // floor(S / 2^22)
    wire signed [SW-23:0] hi = s2i[SW-1:22];
    wire signed [SW-23:0] rr = hr + 2'sd1;
    wire signed [SW-23:0] ri = hi + 2'sd1;
    always @(posedge clk) begin
        yr <= rr[W:1];                           // (floor(S/2^22) + 1) >>> 1
        yi <= ri[W:1];
    end

    // ---- valid ed etichetta ----
    reg [LAT-1:0] vp = {LAT{1'b0}};
    reg [12:0] tp [0:LAT-1];
    integer i;
    always @(posedge clk) begin
        vp <= {vp[LAT-2:0], v_in & ~rst};
        tp[0] <= tag_in;
        for (i = 1; i < LAT; i = i + 1) tp[i] <= tp[i-1];
    end
    assign v_out   = vp[LAT-1];
    assign tag_out = tp[LAT-1];
endmodule

// ---------------------------------------------------------------------------------------------
// Pipeline completa (dopo la finestra). Ingresso 24 bit, uscita 38 bit, ordine bit-reverse.
// ---------------------------------------------------------------------------------------------
module lsdr_fft_core (
    input  wire               clk,
    input  wire               rst,
    input  wire [3:0]         log2n,          // 6..13
    input  wire               v_in,
    input  wire [12:0]        tag_in,
    input  wire signed [23:0] xr,
    input  wire signed [23:0] xi,
    output wire               v_out,
    output wire [12:0]        tag_out,
    output wire signed [37:0] yr,
    output wire signed [37:0] yi
);
    // stadio con ritardo 2^ld attivo se ld <= L - 1; BF2II in modo radix-2 se ld == L - 1
    wire [12:0] act, isr2;
    genvar ga;
    generate for (ga = 0; ga < 13; ga = ga + 1) begin : gact
        assign act[ga]  = (log2n >= ga + 1);
        assign isr2[ga] = (log2n == ga + 1);
    end endgenerate

    // p0: BF2II 4096 + MUL T8192
    wire v0a, v0b; wire [12:0] t0a, t0b;
    wire signed [25:0] r0a, i0a, r0b, i0b;
    lsdr_fft_bf  #(.DL(4096), .WI(24), .WO(26), .JMODE(1)) b0b (.clk(clk), .rst(rst), .en(act[12]), .r2(1'b1),
        .v_in(v_in), .tag_in(tag_in), .xr(xr), .xi(xi), .v_out(v0a), .tag_out(t0a), .yr(r0a), .yi(i0a));
    lsdr_fft_mul #(.D(4096), .T(8192), .W(26), .ROMFILE("lsdr_fft_tw8192.mem")) m0 (.clk(clk), .rst(rst),
        .en(act[12]), .r2(1'b1), .v_in(v0a), .tag_in(t0a), .xr(r0a), .xi(i0a), .v_out(v0b), .tag_out(t0b), .yr(r0b), .yi(i0b));

    // p1: BF2I 2048, BF2II 1024 + MUL T4096
    wire v1a, v1b, v1c; wire [12:0] t1a, t1b, t1c;
    wire signed [26:0] r1a, i1a;
    wire signed [27:0] r1b, i1b, r1c, i1c;
    lsdr_fft_bf  #(.DL(2048), .WI(26), .WO(27), .JMODE(0)) b1a (.clk(clk), .rst(rst), .en(act[11]), .r2(1'b0),
        .v_in(v0b), .tag_in(t0b), .xr(r0b), .xi(i0b), .v_out(v1a), .tag_out(t1a), .yr(r1a), .yi(i1a));
    lsdr_fft_bf  #(.DL(1024), .WI(27), .WO(28), .JMODE(1)) b1b (.clk(clk), .rst(rst), .en(act[10]), .r2(isr2[10]),
        .v_in(v1a), .tag_in(t1a), .xr(r1a), .xi(i1a), .v_out(v1b), .tag_out(t1b), .yr(r1b), .yi(i1b));
    lsdr_fft_mul #(.D(1024), .T(4096), .W(28), .ROMFILE("lsdr_fft_tw4096.mem")) m1 (.clk(clk), .rst(rst),
        .en(act[10]), .r2(isr2[10]), .v_in(v1b), .tag_in(t1b), .xr(r1b), .xi(i1b), .v_out(v1c), .tag_out(t1c), .yr(r1c), .yi(i1c));

    // p2: 512, 256 + T1024
    wire v2a, v2b, v2c; wire [12:0] t2a, t2b, t2c;
    wire signed [28:0] r2a, i2a;
    wire signed [29:0] r2b, i2b, r2c, i2c;
    lsdr_fft_bf  #(.DL(512), .WI(28), .WO(29), .JMODE(0)) b2a (.clk(clk), .rst(rst), .en(act[9]), .r2(1'b0),
        .v_in(v1c), .tag_in(t1c), .xr(r1c), .xi(i1c), .v_out(v2a), .tag_out(t2a), .yr(r2a), .yi(i2a));
    lsdr_fft_bf  #(.DL(256), .WI(29), .WO(30), .JMODE(1)) b2b (.clk(clk), .rst(rst), .en(act[8]), .r2(isr2[8]),
        .v_in(v2a), .tag_in(t2a), .xr(r2a), .xi(i2a), .v_out(v2b), .tag_out(t2b), .yr(r2b), .yi(i2b));
    lsdr_fft_mul #(.D(256), .T(1024), .W(30), .ROMFILE("lsdr_fft_tw1024.mem")) m2 (.clk(clk), .rst(rst),
        .en(act[8]), .r2(isr2[8]), .v_in(v2b), .tag_in(t2b), .xr(r2b), .xi(i2b), .v_out(v2c), .tag_out(t2c), .yr(r2c), .yi(i2c));

    // p3: 128, 64 + T256
    wire v3a, v3b, v3c; wire [12:0] t3a, t3b, t3c;
    wire signed [30:0] r3a, i3a;
    wire signed [31:0] r3b, i3b, r3c, i3c;
    lsdr_fft_bf  #(.DL(128), .WI(30), .WO(31), .JMODE(0)) b3a (.clk(clk), .rst(rst), .en(act[7]), .r2(1'b0),
        .v_in(v2c), .tag_in(t2c), .xr(r2c), .xi(i2c), .v_out(v3a), .tag_out(t3a), .yr(r3a), .yi(i3a));
    lsdr_fft_bf  #(.DL(64), .WI(31), .WO(32), .JMODE(1)) b3b (.clk(clk), .rst(rst), .en(act[6]), .r2(isr2[6]),
        .v_in(v3a), .tag_in(t3a), .xr(r3a), .xi(i3a), .v_out(v3b), .tag_out(t3b), .yr(r3b), .yi(i3b));
    lsdr_fft_mul #(.D(64), .T(256), .W(32), .ROMFILE("lsdr_fft_tw256.mem")) m3 (.clk(clk), .rst(rst),
        .en(act[6]), .r2(isr2[6]), .v_in(v3b), .tag_in(t3b), .xr(r3b), .xi(i3b), .v_out(v3c), .tag_out(t3c), .yr(r3c), .yi(i3c));

    // p4: 32, 16 + T64
    wire v4a, v4b, v4c; wire [12:0] t4a, t4b, t4c;
    wire signed [32:0] r4a, i4a;
    wire signed [33:0] r4b, i4b, r4c, i4c;
    lsdr_fft_bf  #(.DL(32), .WI(32), .WO(33), .JMODE(0)) b4a (.clk(clk), .rst(rst), .en(act[5]), .r2(1'b0),
        .v_in(v3c), .tag_in(t3c), .xr(r3c), .xi(i3c), .v_out(v4a), .tag_out(t4a), .yr(r4a), .yi(i4a));
    lsdr_fft_bf  #(.DL(16), .WI(33), .WO(34), .JMODE(1)) b4b (.clk(clk), .rst(rst), .en(act[4]), .r2(isr2[4]),
        .v_in(v4a), .tag_in(t4a), .xr(r4a), .xi(i4a), .v_out(v4b), .tag_out(t4b), .yr(r4b), .yi(i4b));
    lsdr_fft_mul #(.D(16), .T(64), .W(34), .ROMFILE("lsdr_fft_tw64.mem")) m4 (.clk(clk), .rst(rst),
        .en(act[4]), .r2(isr2[4]), .v_in(v4b), .tag_in(t4b), .xr(r4b), .xi(i4b), .v_out(v4c), .tag_out(t4c), .yr(r4c), .yi(i4c));

    // p5: 8, 4 + T16
    wire v5a, v5b, v5c; wire [12:0] t5a, t5b, t5c;
    wire signed [34:0] r5a, i5a;
    wire signed [35:0] r5b, i5b, r5c, i5c;
    lsdr_fft_bf  #(.DL(8), .WI(34), .WO(35), .JMODE(0)) b5a (.clk(clk), .rst(rst), .en(act[3]), .r2(1'b0),
        .v_in(v4c), .tag_in(t4c), .xr(r4c), .xi(i4c), .v_out(v5a), .tag_out(t5a), .yr(r5a), .yi(i5a));
    lsdr_fft_bf  #(.DL(4), .WI(35), .WO(36), .JMODE(1)) b5b (.clk(clk), .rst(rst), .en(act[2]), .r2(isr2[2]),
        .v_in(v5a), .tag_in(t5a), .xr(r5a), .xi(i5a), .v_out(v5b), .tag_out(t5b), .yr(r5b), .yi(i5b));
    lsdr_fft_mul #(.D(4), .T(16), .W(36), .ROMFILE("lsdr_fft_tw16.mem")) m5 (.clk(clk), .rst(rst),
        .en(act[2]), .r2(isr2[2]), .v_in(v5b), .tag_in(t5b), .xr(r5b), .xi(i5b), .v_out(v5c), .tag_out(t5c), .yr(r5c), .yi(i5c));

    // p6: 2, 1
    wire v6a; wire [12:0] t6a;
    wire signed [36:0] r6a, i6a;
    lsdr_fft_bf  #(.DL(2), .WI(36), .WO(37), .JMODE(0)) b6a (.clk(clk), .rst(rst), .en(act[1]), .r2(1'b0),
        .v_in(v5c), .tag_in(t5c), .xr(r5c), .xi(i5c), .v_out(v6a), .tag_out(t6a), .yr(r6a), .yi(i6a));
    lsdr_fft_bf  #(.DL(1), .WI(37), .WO(38), .JMODE(1)) b6b (.clk(clk), .rst(rst), .en(act[0]), .r2(isr2[0]),
        .v_in(v6a), .tag_in(t6a), .xr(r6a), .xi(i6a), .v_out(v_out), .tag_out(tag_out), .yr(yr), .yi(yi));
endmodule
