// lsdr_dsp_fir_sym.v - FIR a fase lineare (simmetrico, numero di prese dispari) con MAC multiplexati nel tempo.
// Dati I/Q a 24 bit con segno. Coefficienti a 18 bit con segno, formato Q2.16 (unita' = 65536).
//
// Prese: NT = 2*NU - 1 (NU = 64 -> 127). Si caricano i NU coefficienti distinti h[0..NU-1]; h[NU-1] e' la
// presa centrale, h[k] vale anche per la presa NT-1-k.
//   y[n] = sat24( round( sum_{k=0}^{NT-1} h[k] * x[n-k] / 65536 ) ), arrotondamento +2^15 poi >>> 16
// (stessa aritmetica di lsdr_dsp_fir: somma esatta, nessun arrotondamento intermedio).
//
// Ritmo: un campione ogni >= 2 clock (in_valid mai su due cicli consecutivi). Ogni campione impegna 2 cicli:
// l'unita' j (0..NU/2-1) calcola nel ciclo p (0, 1) il termine k = 2j + p con il pre-sommatore del DSP48:
//   h[k] * (x[n-k] + x[n-NT+1+k])     (per k = NU-1, la presa centrale: h[k] * x[n-k])
// e somma i due termini nel proprio accumulatore; un albero di somme registrato (log2(NU/2) livelli) unisce le
// NU/2 unita'. DSP48E1: NU/2 per canale (32 con 127 prese).
// Latenza in_valid -> out_valid: 8 + log2(NU/2) cicli (13 con NU = 64).
// Dopo il reset h[NU-1] = 65536, gli altri 0 (passante, ritardo NU-1 campioni). clr azzera linea dati,
// pipeline e ovf, non i coefficienti.
// Caricamento: cfg_we + cfg_addr (0..NU-1) + cfg_data, registrati; il coefficiente vale dal campione che entra
// almeno 4 cicli dopo la scrittura.
`timescale 1ns / 1ps
module lsdr_dsp_fir_sym_ch #(parameter NU = 64) (
    input  wire                     clk,
    input  wire                     clr,
    input  wire signed [NU*18-1:0]  coefs,
    input  wire                     in_valid,
    input  wire signed [23:0]       in_x,
    output reg                      out_valid = 1'b0,
    output reg  signed [23:0]       out_y = 24'sd0,
    output reg                      ovf = 1'b0
);
    localparam NT = 2 * NU - 1;
    localparam M  = NU / 2;              // unita' MAC
    localparam LV = $clog2(M);           // livelli dell'albero
    localparam TW = 50;                  // larghezza delle somme dell'albero

    // ---- linea di ritardo: dl[k] = x[n-k] dopo lo scorrimento ----
    reg signed [23:0] dl [0:NT-1];
    integer i;
    initial for (i = 0; i < NT; i = i + 1) dl[i] = 24'sd0;
    reg q0 = 1'b0;                       // ciclo della fase 0 (il ciclo dopo in_valid)
    reg [4:0] f = 5'd0;                  // f[0]: operandi fase 0 nei registri A/D; f[1] pre-somma; f[2] prodotto;
                                         // f[3] fase 1 nel prodotto (accumulo); f[4] somma dell'unita' pronta
    always @(posedge clk) begin
        if (clr) begin
            for (i = 0; i < NT; i = i + 1) dl[i] <= 24'sd0;
        end else if (in_valid) begin
            dl[0] <= in_x;
            for (i = 1; i < NT; i = i + 1) dl[i] <= dl[i-1];
        end
        q0 <= in_valid & ~clr;
        f  <= clr ? 5'd0 : {f[3:0], q0};
    end

    // ---- unita' MAC (una per DSP48E1: A/D, pre-somma, B a due registri, M, P con accumulo) ----
    wire signed [47:0] ps [0:M-1];
    genvar j;
    generate for (j = 0; j < M; j = j + 1) begin : u
        localparam integer K0 = 2 * j, K1 = 2 * j + 1;
        reg signed [23:0] ar = 24'sd0, dr = 24'sd0;
        reg signed [17:0] cr = 18'sd0, cr2 = 18'sd0;
        reg signed [24:0] adr = 25'sd0;
        reg signed [42:0] mr = 43'sd0;
        reg signed [47:0] pr = 48'sd0;
        always @(posedge clk) begin
            if (q0) begin
                ar <= dl[K0];
                dr <= dl[NT-1-K0];
                cr <= coefs[K0*18 +: 18];
            end else begin
                ar <= dl[K1];
                dr <= (K1 == NU - 1) ? 24'sd0 : dl[NT-1-K1];
                cr <= coefs[K1*18 +: 18];
            end
            adr <= ar + dr;
            cr2 <= cr;
            mr  <= adr * cr2;
            if (f[2] | f[3])
                pr <= (f[2] ? 48'sd0 : pr) + mr;
        end
        assign ps[j] = pr;
    end endgenerate

    // ---- albero di somme registrato ----
    reg signed [TW-1:0] tr [0:LV][0:M-1];
    reg [LV:0] tv = {(LV+1){1'b0}};
    integer a, b;
    always @(posedge clk) begin
        tv <= clr ? {(LV+1){1'b0}} : {tv[LV-1:0], f[4]};
        for (b = 0; b < M; b = b + 1)
            tr[0][b] <= {{(TW-48){ps[b][47]}}, ps[b]};
        for (a = 1; a <= LV; a = a + 1)
            for (b = 0; b < (M >> a); b = b + 1)
                tr[a][b] <= tr[a-1][2*b] + tr[a-1][2*b+1];
    end

    // ---- uscita: arrotondamento, poi saturazione e scelta dei bit ----
    reg signed [TW-1:0] rnd = {TW{1'b0}};
    reg rv = 1'b0;
    wire sat_hi = ~rnd[TW-1] & (|rnd[TW-2:39]);
    wire sat_lo =  rnd[TW-1] & ~(&rnd[TW-2:39]);
    always @(posedge clk) begin
        rnd <= tr[LV][0] + 32768;
        rv  <= tv[LV] & ~clr;
        out_valid <= rv & ~clr;
        if (clr) begin
            ovf <= 1'b0;
        end else if (rv) begin
            out_y <= sat_hi ? 24'sh7FFFFF : sat_lo ? 24'sh800000 : rnd[39:16];
            if (sat_hi | sat_lo) ovf <= 1'b1;
        end
    end
endmodule

module lsdr_dsp_fir_sym #(parameter NU = 64) (
    input  wire               clk,
    input  wire               clr,
    input  wire               cfg_we,
    input  wire [5:0]         cfg_addr,
    input  wire signed [17:0] cfg_data,
    input  wire               in_valid,
    input  wire signed [23:0] in_i,
    input  wire signed [23:0] in_q,
    output wire               out_valid,
    output wire signed [23:0] out_i,
    output wire signed [23:0] out_q,
    output wire               ovf
);
    reg signed [17:0] cf [0:NU-1];
    integer j;
    initial begin
        for (j = 0; j < NU; j = j + 1) cf[j] = 18'sd0;
        cf[NU-1] = 18'sd65536;
    end
    reg               we_r = 1'b0;
    reg [5:0]         addr_r = 6'd0;
    reg signed [17:0] data_r = 18'sd0, data_r2 = 18'sd0;
    reg [NU-1:0]      we_k = {NU{1'b0}};
    always @(posedge clk) begin
        we_r    <= cfg_we;
        addr_r  <= cfg_addr;
        data_r  <= cfg_data;
        data_r2 <= data_r;
        for (j = 0; j < NU; j = j + 1) begin
            we_k[j] <= we_r && (addr_r == j);
            if (we_k[j]) cf[j] <= data_r2;
        end
    end

    wire signed [NU*18-1:0] flat;
    genvar g;
    generate for (g = 0; g < NU; g = g + 1) begin : pk
        assign flat[g*18 +: 18] = cf[g];
    end endgenerate

    wire ovi, ovq, vi, vq;
    lsdr_dsp_fir_sym_ch #(.NU(NU)) chi (.clk(clk), .clr(clr), .coefs(flat), .in_valid(in_valid),
        .in_x(in_i), .out_valid(vi), .out_y(out_i), .ovf(ovi));
    lsdr_dsp_fir_sym_ch #(.NU(NU)) chq (.clk(clk), .clr(clr), .coefs(flat), .in_valid(in_valid),
        .in_x(in_q), .out_valid(vq), .out_y(out_q), .ovf(ovq));
    assign out_valid = vi;
    assign ovf = ovi | ovq;
endmodule
