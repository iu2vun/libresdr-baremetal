// lsdr_dsp_nco.v
// NCO a 32 bit con tabella del quarto d'onda (8192 voci x 17 bit).
//   fase   = acc + poff  (acc avanza di 'inc' a ogni 'en')
//   uscite = cos e sin a 18 bit con segno, fondo scala +/-131071
// Fase troncata a 15 bit: spurie di troncamento circa -90 dBc.
// Latenza: 5 cicli di clk tra 'en' e 'v_out'; la pipeline avanza a ogni clk,
// 'en' puo' essere qualunque (anche non periodico).

`timescale 1ns / 1ps

module lsdr_dsp_nco (
    input  wire               clk,
    input  wire               rstn,
    input  wire               en,        // un campione: avanza la fase
    input  wire        [31:0] inc,
    input  wire        [31:0] poff,      // offset di fase (stesso scaling di acc)
    output reg                v_out,
    output reg  signed [17:0] cos_o,
    output reg  signed [17:0] sin_o
);

    (* rom_style = "block", ram_style = "block" *) reg [16:0] qrom [0:8191];
    initial $readmemh("lsdr_qsin8192.mem", qrom);

    reg [31:0] acc = 32'd0;
    reg [31:0] ph  = 32'd0;
    reg        v0 = 1'b0, v1 = 1'b0, v2 = 1'b0, v3 = 1'b0;

    // stadio 1: indirizzi ROM e segni
    (* DONT_TOUCH = "TRUE" *) reg [12:0] ra_s = 13'd0, ra_c = 13'd0;
    reg ns1 = 1'b0, nc1 = 1'b0, ns2 = 1'b0, nc2 = 1'b0;

    // stadio 2: uscite ROM
    reg [16:0] rd_s = 17'd0, rd_c = 17'd0;
    // stadio 3: registro d'uscita della BRAM (un solo ciclo tra BRAM e cambio di segno)
    reg [16:0] rq_s = 17'd0, rq_c = 17'd0;
    reg        ns3 = 1'b0, nc3 = 1'b0;

    wire [1:0] q  = ph[31:30];
    wire [1:0] qc = ph[31:30] + 2'd1;
    wire [12:0] idx = ph[29:17];

    always @(posedge clk) begin
        if (!rstn) begin
            acc <= 32'd0;
            v0 <= 1'b0; v1 <= 1'b0; v2 <= 1'b0; v3 <= 1'b0; v_out <= 1'b0;
        end else begin
            // stadio 0
            v0 <= en;
            if (en) begin
                ph  <= acc + poff;
                acc <= acc + inc;
            end
            // stadio 1
            v1   <= v0;
            ra_s <= q[0]  ? ~idx : idx;
            ra_c <= qc[0] ? ~idx : idx;
            ns1  <= q[1];
            nc1  <= qc[1];
            // stadio 2
            v2   <= v1;
            rd_s <= qrom[ra_s];
            rd_c <= qrom[ra_c];
            ns2  <= ns1;
            nc2  <= nc1;
            // stadio 3
            v3   <= v2;
            rq_s <= rd_s;
            rq_c <= rd_c;
            ns3  <= ns2;
            nc3  <= nc2;
            // stadio 4
            v_out <= v3;
            sin_o <= ns3 ? -$signed({1'b0, rq_s}) : $signed({1'b0, rq_s});
            cos_o <= nc3 ? -$signed({1'b0, rq_c}) : $signed({1'b0, rq_c});
        end
    end

endmodule
