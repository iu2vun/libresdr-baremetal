// lsdr_dsp_cic.v
// Decimatore CIC a 5 stadi, ingresso/uscita I/Q a 24 bit, fattore R = 1..8192.
//
// Architettura: integratori e pettini a 96 bit (crescita massima 24 + 5*13 = 89 bit,
// quindi nessuna perdita) scomposti in 4 blocchi da 24 bit "sfalsati" di un ciclo
// ciascuno (pipeline con riporto registrato): ogni sommatore e' lungo solo 24 bit,
// il blocco chiude a 245,76 MHz. Un nuovo campione puo' arrivare ogni 2 cicli di
// clk al minimo (in_valid mai su due cicli consecutivi).
//
// Scala in uscita: out = saturazione_24( (v * 2^(-sh+8)) * C / 2^25 ), con v la
// somma a pieno precisione dopo i pettini. Con R^5 = guadagno CIC, g = guadagno
// digitale desiderato in potenze di 2 (g = 0: guadagno unitario):
//     sh = ceil(log2(R^5)) - g          (0..127)
//     C  = round(2^(ceil(log2(R^5)) + 17) / R^5)     (18 bit, 2^17 .. 2^18-1)
// Configurazione: scrivere cfg_*, poi dare 'clr' per almeno 16 cicli.
//
// Uscita: out_valid con out_i/out_q a 24 bit; 'ovf' si alza (persistente fino a
// clr) se una saturazione ha tagliato un campione.
// Latenza da in_valid a out_valid: 14 cicli (CIC) + 12 (scala) circa.

`timescale 1ns / 1ps

module lsdr_dsp_cic_ch (
    input  wire         clk,
    input  wire         clr,
    input  wire [23:0]  x,         // dato, allineato al ciclo 0 (con vsr[0])
    input  wire [7:0]   vsr,       // valid ritardato di 0..7 cicli
    input  wire [13:0]  dsr,       // flag di decimazione ritardato di 0..13 cicli
    output wire [95:0]  v          // risultato a pieno precisione, valido al ciclo 14
);
    // bit di segno ritardato per i blocchi alti (estensione di segno dell'ingresso)
    reg [2:0] sgd = 3'd0;
    always @(posedge clk) begin
        sgd[0] <= x[23];
        sgd[1] <= sgd[0];
        sgd[2] <= sgd[1];
    end

    // ------------------------- integratori -------------------------
    reg [23:0] acc [0:19];
    reg        cry [0:19];
    integer    i;
    initial for (i = 0; i < 20; i = i + 1) begin acc[i] = 24'd0; cry[i] = 1'b0; end

    genvar s, j;
    generate
        for (s = 0; s < 5; s = s + 1) begin : gi_s
            for (j = 0; j < 4; j = j + 1) begin : gi_j
                wire [23:0] a_in;
                wire        ci;
                if (s == 0) begin : g_in0
                    if (j == 0) begin : g_c0
                        assign a_in = x;
                    end else begin : g_cn
                        assign a_in = {24{sgd[j-1]}};
                    end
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
                        acc[s*4 + j] <= 24'd0;
                        cry[s*4 + j] <= 1'b0;
                    end else if (vsr[j + s]) begin
                        acc[s*4 + j] <= sm[23:0];
                        cry[s*4 + j] <= sm[24];
                    end
                end
            end
        end
    endgenerate

    // ------------------------- campionamento -------------------------
    reg [23:0] cap [0:3];
    generate
        for (j = 0; j < 4; j = j + 1) begin : g_cap
            always @(posedge clk) begin
                if (clr) cap[j] <= 24'd0;
                else if (dsr[j + 5]) cap[j] <= acc[16 + j];
            end
        end
    endgenerate

    // ------------------------- pettini -------------------------
    reg [23:0] pv [0:19];     // campione precedente
    reg [23:0] yv [0:19];     // uscita
    reg        cb [0:19];     // riporto
    initial for (i = 0; i < 20; i = i + 1) begin pv[i] = 24'd0; yv[i] = 24'd0; cb[i] = 1'b0; end

    generate
        for (s = 0; s < 5; s = s + 1) begin : gc_s
            for (j = 0; j < 4; j = j + 1) begin : gc_j
                wire [23:0] xin;
                wire        ci;
                if (s == 0) begin : g_x0
                    assign xin = cap[j];
                end else begin : g_xn
                    assign xin = yv[(s-1)*4 + j];
                end
                if (j == 0) begin : g_b0
                    assign ci = 1'b1;
                end else begin : g_bn
                    assign ci = cb[s*4 + j - 1];
                end
                wire [23:0] npv = ~pv[s*4 + j];
                wire [24:0] df  = {1'b0, xin} + {1'b0, npv} + {24'd0, ci};
                always @(posedge clk) begin
                    if (clr) begin
                        pv[s*4 + j] <= 24'd0;
                        yv[s*4 + j] <= 24'd0;
                        cb[s*4 + j] <= 1'b0;
                    end else if (dsr[j + 6 + s]) begin
                        pv[s*4 + j] <= xin;
                        yv[s*4 + j] <= df[23:0];
                        cb[s*4 + j] <= df[24];
                    end
                end
            end
        end
    endgenerate

    // ------------------------- riallineamento dei blocchi -------------------------
    reg [23:0] z0_1, z0_2, z0_3, z1_1, z1_2, z2_1;
    always @(posedge clk) begin
        z0_1 <= yv[16]; z0_2 <= z0_1; z0_3 <= z0_2;
        z1_1 <= yv[17]; z1_2 <= z1_1;
        z2_1 <= yv[18];
    end
    assign v = {yv[19], z2_1, z1_2, z0_3};
endmodule


// ---------------------------------------------------------------------------
// Scala di uscita: shift aritmetico (barrel, pipeline), saturazione a 32 bit,
// moltiplicazione per C, arrotondamento, saturazione a 24 bit.
// ---------------------------------------------------------------------------
module lsdr_dsp_cic_scale (
    input  wire               clk,
    input  wire               clr,
    input  wire               in_valid,
    input  wire signed [95:0] v,
    input  wire        [6:0]  sh,
    input  wire        [17:0] c,
    output reg                out_valid,
    output reg  signed [23:0] out,
    output reg                ovf
);
    reg signed [103:0] u0, u1, u2, u3, u4, u5, u6, u7;
    reg signed [31:0]  w;
    reg signed [31:0]  u8;                    // u7[31:0] ritardato
    reg                fits_r, sgn_r;        // esito del confronto, registrato
    reg signed [15:0]  wh_r;                  // parte alta di w (con segno)
    reg signed [16:0]  wl_r;                  // parte bassa di w (senza segno, estesa)
    reg signed [18:0]  c_r;
    reg signed [34:0]  mh;                    // c * wh
    reg signed [35:0]  ml;                    // c * wl
    reg signed [50:0]  prod, rnd;
    reg [7:0]          vv;                    // valid allineato a u0..u7
    reg                v8, v9, v10, v11, v12, v13, o8, o9, o10, o11, o12, o13;

    wire               fits = (u7[103:31] == {73{u7[31]}});
    wire signed [25:0] qn   = rnd >>> 25;
    wire               qhi  = (qn >  26'sd8388607);
    wire               qlo  = (qn < -26'sd8388608);

    // dati: nessun reset
    always @(posedge clk) begin
        u0   <= {v, 8'd0};
        u1   <= sh[6] ? (u0 >>> 64) : u0;
        u2   <= sh[5] ? (u1 >>> 32) : u1;
        u3   <= sh[4] ? (u2 >>> 16) : u2;
        u4   <= sh[3] ? (u3 >>> 8)  : u3;
        u5   <= sh[2] ? (u4 >>> 4)  : u4;
        u6   <= sh[1] ? (u5 >>> 2)  : u5;
        u7   <= sh[0] ? (u6 >>> 1)  : u6;
        u8     <= u7[31:0];
        fits_r <= fits;
        sgn_r  <= u7[103];
        w    <= fits_r ? u8 : (sgn_r ? 32'sh80000000 : 32'sh7FFFFFFF);
        wh_r <= w[31:16];
        wl_r <= {1'b0, w[15:0]};
        c_r  <= {1'b0, c};
        mh   <= c_r * wh_r;                    // due prodotti 19x16 / 19x17, uno per DSP
        ml   <= c_r * wl_r;
        prod <= ($signed({mh, 16'd0})) + ml;   // w*c = (wh*c)*2^16 + wl*c
        rnd  <= prod + 51'sd16777216;          // 2^24: arrotondamento
        out  <= qhi ? 24'sh7FFFFF : (qlo ? 24'sh800000 : qn[23:0]);
    end

    // controllo: valid e flag di saturazione, azzerati da clr
    always @(posedge clk) begin
        if (clr) begin
            vv <= 8'd0;
            v8 <= 1'b0; v9 <= 1'b0; v10 <= 1'b0; v11 <= 1'b0; v12 <= 1'b0; v13 <= 1'b0;
            o8 <= 1'b0; o9 <= 1'b0; o10 <= 1'b0; o11 <= 1'b0; o12 <= 1'b0; o13 <= 1'b0;
            out_valid <= 1'b0;
            ovf <= 1'b0;
        end else begin
            vv  <= {vv[6:0], in_valid};
            v8  <= vv[7];  o8  <= vv[7] & ~fits;
            v9  <= v8;     o9  <= o8;
            v10 <= v9;     o10 <= o9;
            v11 <= v10;    o11 <= o10;
            v12 <= v11;    o12 <= o11;
            v13 <= v12;    o13 <= o12;
            out_valid <= v13;
            if (o13 | (v13 & (qhi | qlo))) ovf <= 1'b1;
        end
    end
endmodule


// ---------------------------------------------------------------------------
// Top del decimatore: due canali (I e Q) con contatore di decimazione comune.
// ---------------------------------------------------------------------------
module lsdr_dsp_cic (
    input  wire               clk,
    input  wire               clr,          // azzera tutto (tenere >= 16 cicli)
    input  wire        [12:0] cfg_rm1,      // R - 1
    input  wire        [6:0]  cfg_sh,
    input  wire        [17:0] cfg_c,

    input  wire               in_valid,
    input  wire signed [23:0] in_i,
    input  wire signed [23:0] in_q,

    output wire               out_valid,
    output wire signed [23:0] out_i,
    output wire signed [23:0] out_q,
    output wire               ovf
);
    // abilitazioni: fanout alto (fino a ~150 registri per bit) -> repliche, niente SRL
    (* max_fanout = 24, shreg_extract = "no" *) reg        vld_r = 1'b0, dec_r = 1'b0;
    reg [23:0] xi_r, xq_r;
    reg [12:0] cnt = 13'd0;               // contatore all'indietro: R-1 .. 0
    (* max_fanout = 24, shreg_extract = "no" *) reg [7:1]  vsh = 7'd0;
    (* max_fanout = 24, shreg_extract = "no" *) reg [13:1] dsh = 13'd0;

    wire last = (cnt == 13'd0);

    always @(posedge clk) begin
        if (clr) begin
            vld_r <= 1'b0; dec_r <= 1'b0; cnt <= cfg_rm1; vsh <= 7'd0; dsh <= 13'd0;
        end else begin
            vld_r <= in_valid;
            dec_r <= in_valid & last;
            if (in_valid) cnt <= last ? cfg_rm1 : cnt - 13'd1;
            vsh   <= {vsh[6:1], vld_r};
            dsh   <= {dsh[12:1], dec_r};
        end
        xi_r <= in_i;
        xq_r <= in_q;
    end

    wire [7:0]  vsr = {vsh, vld_r};
    wire [13:0] dsr = {dsh, dec_r};

    wire [95:0] vi, vq;
    reg         vok = 1'b0;
    always @(posedge clk) vok <= clr ? 1'b0 : dsh[13];

    lsdr_dsp_cic_ch i_ci (.clk(clk), .clr(clr), .x(xi_r), .vsr(vsr), .dsr(dsr), .v(vi));
    lsdr_dsp_cic_ch i_cq (.clk(clk), .clr(clr), .x(xq_r), .vsr(vsr), .dsr(dsr), .v(vq));

    wire ov_i, ov_q, ovq;
    wire vo_q;
    lsdr_dsp_cic_scale i_si (.clk(clk), .clr(clr), .in_valid(vok), .v(vi), .sh(cfg_sh), .c(cfg_c),
                             .out_valid(out_valid), .out(out_i), .ovf(ov_i));
    lsdr_dsp_cic_scale i_sq (.clk(clk), .clr(clr), .in_valid(vok), .v(vq), .sh(cfg_sh), .c(cfg_c),
                             .out_valid(vo_q), .out(out_q), .ovf(ov_q));
    assign ovf = ov_i | ov_q;
endmodule
