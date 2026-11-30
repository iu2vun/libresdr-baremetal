// tb_dsp_fir.v - testbench FIR. Legge in.hex (48 bit {I24,Q24}) e, se +ncoef>0, coef.hex (18 bit).
// Scrive out.txt (I Q). +n= +ncoef= +mode=<0: spaz.4, 1: spaz.1, 2: casuale 1..6>
`timescale 1ns / 1ps
module tb_dsp_fir;
    parameter NT = 15;
    reg clk = 0;
    always #2 clk = ~clk;
    reg clr = 1;
    reg cfg_we = 0;
    reg [5:0] cfg_addr = 0;
    reg signed [17:0] cfg_data = 0;
    integer mode = 0, nsamp = 1000, ncoef = 0;
    reg in_valid = 0;
    reg signed [23:0] in_i = 0, in_q = 0;
    wire ov, ovf;
    wire signed [23:0] out_i, out_q;
    reg [47:0] inmem [0:262143];
    reg [17:0] cmem [0:63];
    integer fo, n, g, nout = 0;
    reg [15:0] lfsr = 16'hACE1;

    lsdr_dsp_fir #(.NTAPS(NT)) dut (.clk(clk), .clr(clr), .cfg_we(cfg_we), .cfg_addr(cfg_addr),
        .cfg_data(cfg_data), .in_valid(in_valid), .in_i(in_i), .in_q(in_q),
        .out_valid(ov), .out_i(out_i), .out_q(out_q), .ovf(ovf));

    always @(posedge clk) if (ov) begin
        $fwrite(fo, "%0d %0d\n", out_i, out_q);
        nout = nout + 1;
    end

    initial begin
        if (!$value$plusargs("mode=%d", mode)) mode = 0;
        if (!$value$plusargs("n=%d", nsamp)) nsamp = 1000;
        if (!$value$plusargs("ncoef=%d", ncoef)) ncoef = 0;
        $readmemh("in.hex", inmem);
        if (ncoef > 0) $readmemh("coef.hex", cmem);
        fo = $fopen("out.txt", "w");
        repeat (10) @(posedge clk);
        clr <= 0;
        repeat (3) @(posedge clk);
        for (n = 0; n < ncoef; n = n + 1) begin
            cfg_we <= 1; cfg_addr <= n; cfg_data <= cmem[n];
            @(posedge clk);
        end
        cfg_we <= 0;
        repeat (4) @(posedge clk);
        for (n = 0; n < nsamp; n = n + 1) begin
            in_valid <= 1; in_i <= inmem[n][47:24]; in_q <= inmem[n][23:0];
            @(posedge clk);
            in_valid <= 0; in_i <= 24'sd0; in_q <= 24'sd0;
            lfsr = {lfsr[14:0], lfsr[15] ^ lfsr[13] ^ lfsr[12] ^ lfsr[10]};
            case (mode)
                0: g = 3;
                1: g = 0;
                default: g = lfsr[2:0] % 6;
            endcase
            if (g > 0) repeat (g) @(posedge clk);
        end
        repeat (20) @(posedge clk);
        $fclose(fo);
        $display("uscite=%0d ovf=%0d", nout, ovf);
        $finish;
    end
endmodule
