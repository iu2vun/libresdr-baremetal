// lsdr_dsp_hb.v - filtro semibanda a 47 tap con decimazione per 2, I/Q a 24 bit.
// Coefficienti fissi (rtl/lsdr_dsp_hb_coef.vh, generato da tools/gen_hb_coef.py), Q2.16, guadagno in continua 1.
// Banda utile 0..0.2 fs_in, arresto >= 0.3 fs_in (circa -78 dB). 12 moltiplicatori 25x18 per canale (pre-somma simmetrica).
// Un'uscita ogni 2 ingressi (sul secondo di ogni coppia: y[m] = sum h[k] x[2m+1-k]). Ingressi spaziati >= 2 clock.
// Uscita arrotondata (+2^15, >>>16) e saturata a 24 bit con flag ovf. Latenza in_valid -> out_valid: 8 cicli.
`timescale 1ns / 1ps
module lsdr_dsp_hb_ch (
    input  wire              clk,
    input  wire              clr,
    input  wire              in_valid,
    input  wire signed [23:0] in_x,
    output reg               out_valid,
    output reg  signed [23:0] out_y,
    output reg               ovf
);
    `include "lsdr_dsp_hb_coef.vh"
    localparam NP = 12;
    reg signed [23:0] d [0:46];
    reg ph;
    reg signed [24:0] pa [0:NP-1];
    reg signed [42:0] prod [0:NP-1];
    reg signed [44:0] s1 [0:5];
    reg signed [45:0] s2 [0:2];
    reg signed [23:0] cen_a, cen_b, cen_c;
    reg signed [24:0] cen_d;               // termine centrale + 1 (arrotondamento: 2^15 = 1 << 15)
    reg signed [45:0] s2r [0:2];          // copia in logica delle uscite dei DSP (P -> somma lunga)
    reg signed [24:0] cen_e;
    reg signed [47:0] e0, e1;
    reg t1, tA, tB, tC, tD, tE, tE2;
    integer k;

    always @(posedge clk) begin
        if (in_valid) begin
            d[0] <= in_x;
            for (k = 1; k < 47; k = k + 1) d[k] <= d[k-1];
        end
        // stadio A: pre-somma simmetrica (d stabile: il prossimo scorrimento arriva dopo >= 2 clock)
        for (k = 0; k < NP; k = k + 1) pa[k] <= d[2*k] + d[46-2*k];
        cen_a <= d[23];
        // stadio B: prodotti
        for (k = 0; k < NP; k = k + 1) prod[k] <= pa[k] * hbc(k);
        cen_b <= cen_a;
        // stadio C: somme a coppie
        for (k = 0; k < 6; k = k + 1) s1[k] <= prod[2*k] + prod[2*k+1];
        cen_c <= cen_b;
        // stadio D
        for (k = 0; k < 3; k = k + 1) s2[k] <= s1[2*k] + s1[2*k+1];
        cen_d <= cen_c + 25'sd1;
        // stadio D2: registro in logica tra le uscite dei DSP e la somma a 48 bit
        for (k = 0; k < 3; k = k + 1) s2r[k] <= s2[k];
        cen_e <= cen_d;
        // stadio E: due somme parziali; centrale 0.5 * x = x << 15 in Q16, piu' 2^15 di arrotondamento
        e0 <= s2r[0] + s2r[1];
        e1 <= s2r[2] + $signed({{8{cen_e[24]}}, cen_e, 15'b0});
    end

    // uscita in due stadi: (1) somma di arrotondamento, (2) saturazione e scelta dei bit
    reg signed [47:0] rnd;
    reg tF;
    wire sat_hi = ~rnd[47] & (|rnd[46:39]);
    wire sat_lo =  rnd[47] & ~(&rnd[46:39]);
    always @(posedge clk) rnd <= e0 + e1;     // = somma totale + 2^15

    always @(posedge clk) begin
        if (clr) begin
            ph <= 1'b0; t1 <= 1'b0; tA <= 1'b0; tB <= 1'b0; tC <= 1'b0; tD <= 1'b0; tE <= 1'b0; tE2 <= 1'b0; tF <= 1'b0;
            out_valid <= 1'b0; ovf <= 1'b0;
        end else begin
            if (in_valid) ph <= ~ph;
            t1 <= in_valid & ph;
            tA <= t1; tB <= tA; tC <= tB; tD <= tC; tE <= tD; tE2 <= tE; tF <= tE2;
            out_valid <= tF;
            if (tF) begin
                out_y <= sat_hi ? 24'sh7FFFFF : sat_lo ? 24'sh800000 : rnd[39:16];
                if (sat_hi | sat_lo) ovf <= 1'b1;
            end
        end
    end

    initial begin
        for (k = 0; k < 47; k = k + 1) d[k] = 0;
        ph = 0; t1 = 0; tA = 0; tB = 0; tC = 0; tD = 0; tE = 0; tE2 = 0; tF = 0; out_valid = 0; ovf = 0;
    end
endmodule

module lsdr_dsp_hb (
    input  wire              clk,
    input  wire              clr,
    input  wire              in_valid,
    input  wire signed [23:0] in_i,
    input  wire signed [23:0] in_q,
    output wire              out_valid,
    output wire signed [23:0] out_i,
    output wire signed [23:0] out_q,
    output wire              ovf
);
    wire vi, vq, oi, oq;
    lsdr_dsp_hb_ch chi (.clk(clk), .clr(clr), .in_valid(in_valid), .in_x(in_i), .out_valid(vi), .out_y(out_i), .ovf(oi));
    lsdr_dsp_hb_ch chq (.clk(clk), .clr(clr), .in_valid(in_valid), .in_x(in_q), .out_valid(vq), .out_y(out_q), .ovf(oq));
    assign out_valid = vi;
    assign ovf = oi | oq;
endmodule
