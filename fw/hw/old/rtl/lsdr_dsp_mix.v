// lsdr_dsp_mix.v
// Mixer complesso: (xi + j xq) * exp(-j*2*pi*fnco*n/fs) -> uscita a 24 bit.
//   yi = xi*cos + xq*sin
//   yq = xq*cos - xi*sin
// Scala: uscita = (somma prodotti + 32) >> 6. Un tono complesso di ampiezza A
// (ingresso a 12 bit) a frequenza pari a quella dell'NCO esce in continua con
// ampiezza A*2048 (A = 2047 -> circa 2^22). Nessuna saturazione e' possibile:
// il massimo teorico e' 8.388.545 < 2^23.
// Latenza da in_valid a out_valid: 9 cicli di clk (10 contando il ciclo di pilotaggio).

`timescale 1ns / 1ps

module lsdr_dsp_mix (
    input  wire               clk,
    input  wire               rstn,

    input  wire        [31:0] nco_inc,
    input  wire        [31:0] nco_poff,

    input  wire               in_valid,
    input  wire signed [11:0] in_i,
    input  wire signed [11:0] in_q,

    output reg                out_valid,
    output reg  signed [23:0] out_i,
    output reg  signed [23:0] out_q
);

    wire               nv;
    wire signed [17:0] cs, sn;

    lsdr_dsp_nco i_nco (
        .clk(clk), .rstn(rstn), .en(in_valid),
        .inc(nco_inc), .poff(nco_poff),
        .v_out(nv), .cos_o(cs), .sin_o(sn)
    );

    // ritardo dati = latenza NCO (5 cicli): xd[0] e' l'ingresso registrato
    reg signed [11:0] di [0:4];
    reg signed [11:0] dq [0:4];
    integer k;
    always @(posedge clk) begin
        di[0] <= in_i;  dq[0] <= in_q;
        for (k = 1; k < 5; k = k + 1) begin
            di[k] <= di[k-1];
            dq[k] <= dq[k-1];
        end
    end

    // allineamento: in_valid al ciclo t -> NCO v_out al ciclo t+5 (cs/sn validi
    // in quel ciclo); il dato e' disponibile in di[4] al ciclo t+5.
    reg signed [11:0] a_i, a_q;
    reg signed [17:0] a_c, a_s;
    reg               va = 1'b0;

    // stadio A: registri d'ingresso dei moltiplicatori
    always @(posedge clk) begin
        a_i <= di[4]; a_q <= dq[4];
        a_c <= cs;    a_s <= sn;
        va  <= nv;
    end

    // stadio B: prodotti (12 x 18 -> 30 bit)
    reg signed [29:0] p_ic, p_qs, p_qc, p_is;
    reg               vb = 1'b0;
    always @(posedge clk) begin
        p_ic <= a_i * a_c;
        p_qs <= a_q * a_s + 30'sd32;           // +32: arrotondamento di yi (sommato nel DSP)
        p_qc <= a_q * a_c + 30'sd32;           // +32: arrotondamento di yq
        p_is <= a_i * a_s;
        vb   <= va;
    end

    // stadio C: somme
    reg signed [30:0] s_i, s_q;
    reg               vc = 1'b0;
    always @(posedge clk) begin
        s_i <= p_ic + p_qs;
        s_q <= p_qc - p_is;
        vc  <= vb;
    end

    // stadio D: scala (l'arrotondamento +32 e' gia' nelle somme)
    wire signed [30:0] r_i = s_i;
    wire signed [30:0] r_q = s_q;
    always @(posedge clk) begin
        if (!rstn) begin
            out_valid <= 1'b0;
        end else begin
            out_valid <= vc;
            out_i     <= r_i >>> 6;
            out_q     <= r_q >>> 6;
        end
    end

endmodule
