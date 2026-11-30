// lsdr_dsp_fir.v - FIR di compensazione a coefficienti ricaricabili (forma trasposta), I/Q a 24 bit.
// Dati: 24 bit con segno. Coefficienti: 18 bit con segno, formato Q2.16 (unita' = 65536).
// y[n] = sat24( round( sum_k c[k] * x[n-k] / 65536 ) ), arrotondamento +2^15 poi >>> 16.
// Un campione ogni >= 1 clock. Latenza in_valid -> out_valid: 5 cicli.
// Dopo il reset i coefficienti sono c[0]=65536, c[k>0]=0 (passante). clr azzera solo la linea dati e ovf.
// Caricamento: cfg_we + cfg_addr (0..NTAPS-1) + cfg_data, registrati, poi abilitazione per tap
// decodificata e registrata (le abilitazioni dei registri B dei DSP partono da un flip-flop);
// il coefficiente vale dal campione che entra almeno 4 cicli dopo la scrittura.
`timescale 1ns / 1ps
module lsdr_dsp_fir_ch #(parameter NTAPS = 15) (
    input  wire                      clk,
    input  wire                      clr,
    input  wire signed [NTAPS*18-1:0] coefs,
    input  wire                      in_valid,
    input  wire signed [23:0]        in_x,
    output reg                       out_valid,
    output reg  signed [23:0]        out_y,
    output reg                       ovf
);
    localparam AW = 48;
    reg signed [41:0] prod [0:NTAPS-1];
    reg signed [AW-1:0] acc [0:NTAPS-1];
    reg v0, v1, v2;
    reg signed [23:0] x_r;                // registro d'ingresso (finisce nei registri A dei DSP)
    integer k;
    always @(posedge clk) begin
        x_r <= in_x;
        if (v0)
            for (k = 0; k < NTAPS; k = k + 1)
                prod[k] <= $signed(coefs[k*18 +: 18]) * x_r;
        if (v1)
            for (k = 0; k < NTAPS; k = k + 1)
                acc[k] <= ((k == NTAPS-1) ? 48'sd0 : acc[(k+1 < NTAPS) ? k+1 : 0]) + prod[k];
    end
    // uscita in due stadi: (1) somma di arrotondamento, (2) saturazione e scelta dei bit
    reg signed [AW-1:0] rnd;
    reg v3;
    wire sat_hi = ~rnd[AW-1] & (|rnd[AW-2:39]);
    wire sat_lo =  rnd[AW-1] & ~(&rnd[AW-2:39]);
    always @(posedge clk) begin
        rnd <= acc[0] + 48'sd32768;
        v0 <= in_valid & ~clr;
        v1 <= v0 & ~clr;
        v2 <= v1 & ~clr;
        v3 <= v2 & ~clr;
        out_valid <= v3 & ~clr;
        if (clr) begin
            ovf <= 1'b0;
        end else if (v3) begin
            out_y <= sat_hi ? 24'sh7FFFFF : sat_lo ? 24'sh800000 : rnd[39:16];
            if (sat_hi | sat_lo) ovf <= 1'b1;
        end
    end
    initial begin
        v0 = 0; v1 = 0; v2 = 0; v3 = 0; out_valid = 0; ovf = 0;
        for (k = 0; k < NTAPS; k = k + 1) begin acc[k] = 0; prod[k] = 0; end
    end
endmodule

module lsdr_dsp_fir #(parameter NTAPS = 15) (
    input  wire              clk,
    input  wire              clr,
    input  wire              cfg_we,
    input  wire [5:0]        cfg_addr,
    input  wire signed [17:0] cfg_data,
    input  wire              in_valid,
    input  wire signed [23:0] in_i,
    input  wire signed [23:0] in_q,
    output wire              out_valid,
    output wire signed [23:0] out_i,
    output wire signed [23:0] out_q,
    output wire              ovf
);
    reg signed [17:0] cf [0:NTAPS-1];
    integer j;
    initial begin
        for (j = 0; j < NTAPS; j = j + 1) cf[j] = 18'sd0;
        cf[0] = 18'sd65536;
    end
    reg               we_r = 1'b0;
    reg [5:0]         addr_r = 6'd0;
    reg signed [17:0] data_r = 18'sd0, data_r2 = 18'sd0;
    reg [NTAPS-1:0]   we_k = {NTAPS{1'b0}};
    always @(posedge clk) begin
        we_r    <= cfg_we;
        addr_r  <= cfg_addr;
        data_r  <= cfg_data;
        data_r2 <= data_r;
        for (j = 0; j < NTAPS; j = j + 1) begin
            we_k[j] <= we_r && (addr_r == j);
            if (we_k[j]) cf[j] <= data_r2;
        end
    end

    wire signed [NTAPS*18-1:0] flat;
    genvar g;
    generate for (g = 0; g < NTAPS; g = g + 1) begin : pk
        assign flat[g*18 +: 18] = cf[g];
    end endgenerate

    wire ovi, ovq, vi, vq;
    lsdr_dsp_fir_ch #(.NTAPS(NTAPS)) chi (.clk(clk), .clr(clr), .coefs(flat), .in_valid(in_valid),
        .in_x(in_i), .out_valid(vi), .out_y(out_i), .ovf(ovi));
    lsdr_dsp_fir_ch #(.NTAPS(NTAPS)) chq (.clk(clk), .clr(clr), .coefs(flat), .in_valid(in_valid),
        .in_x(in_q), .out_valid(vq), .out_y(out_q), .ovf(ovq));
    assign out_valid = vi;
    assign ovf = ovi | ovq;
endmodule
