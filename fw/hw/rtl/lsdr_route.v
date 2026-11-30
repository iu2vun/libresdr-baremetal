// lsdr_route.v - router dei punti di prelievo (dominio l_clk).
// NSRC sorgenti nel formato comune {valid, I24, Q24}, NDST destinazioni; la destinazione d prende
// dalla sorgente sel[d] (indice a 5 bit). Indici oltre NSRC-1 (e la sorgente 0, cablata a
// valid = 0) danno una destinazione ferma.
// Multiplexer registrato in due livelli: gruppo di 8 sorgenti (sel[2:0]), poi gruppo (sel[4:3]).
// Latenza 2 cicli di l_clk, uguale per tutte le sorgenti. Un cambio di sel ha effetto completo
// sull'uscita dopo 2 cicli (chi usa l'uscita deve attendere almeno 2 cicli dopo il cambio).
`timescale 1ns / 1ps
module lsdr_route #(
    parameter NSRC = 7,                 // 1..32
    parameter NDST = 1
) (
    input  wire                 clk,
    input  wire [NSRC-1:0]      src_valid,
    input  wire [NSRC*48-1:0]   src_data,       // sorgente k: bit [48k+47 : 48k] = {I24, Q24}
    input  wire [NDST*5-1:0]    sel,
    output reg  [NDST-1:0]      dst_valid,
    output reg  [NDST*48-1:0]   dst_data
);
    // vettori estesi a 32 sorgenti: quelle mancanti hanno valid = 0
    wire [31:0]      v_all = {{(32-NSRC){1'b0}}, src_valid};
    wire [32*48-1:0] d_all = {{((32-NSRC)*48){1'b0}}, src_data};

    genvar d, g;
    generate
        for (d = 0; d < NDST; d = d + 1) begin : gd
            wire [4:0]      s = sel[5*d +: 5];
            reg  [3:0]      g_v;
            reg  [4*48-1:0] g_d;
            reg  [1:0]      g_s;
            for (g = 0; g < 4; g = g + 1) begin : gg
                always @(posedge clk) begin
                    g_v[g]          <= v_all[8*g + s[2:0]];
                    g_d[48*g +: 48] <= d_all[48*(8*g + s[2:0]) +: 48];
                end
            end
            always @(posedge clk) begin
                g_s                  <= s[4:3];
                dst_valid[d]         <= g_v[g_s];
                dst_data[48*d +: 48] <= g_d[48*g_s +: 48];
            end
        end
    endgenerate
endmodule
