// tb_dsp_hb.v - testbench semibanda. Legge in.hex (48 bit {I24,Q24}), scrive out.txt (I Q).
// +n= +mode=<0: spaz.4, 1: spaz.2 (minima), 2: casuale 2..7>
`timescale 1ns / 1ps
module tb_dsp_hb;
    reg clk = 0;
    always #2 clk = ~clk;
    reg clr = 1;
    integer mode = 0, nsamp = 1000;
    reg in_valid = 0;
    reg signed [23:0] in_i = 0, in_q = 0;
    wire ov, ovf;
    wire signed [23:0] out_i, out_q;
    reg [47:0] inmem [0:262143];
    integer fo, n, g, nout = 0;
    reg [15:0] lfsr = 16'hACE1;

    lsdr_dsp_hb dut (.clk(clk), .clr(clr), .in_valid(in_valid), .in_i(in_i), .in_q(in_q),
        .out_valid(ov), .out_i(out_i), .out_q(out_q), .ovf(ovf));

    always @(posedge clk) if (ov) begin
        $fwrite(fo, "%0d %0d\n", out_i, out_q);
        nout = nout + 1;
    end

    initial begin
        if (!$value$plusargs("mode=%d", mode)) mode = 0;
        if (!$value$plusargs("n=%d", nsamp)) nsamp = 1000;
        $readmemh("in.hex", inmem);
        fo = $fopen("out.txt", "w");
        repeat (10) @(posedge clk);
        clr <= 0;
        repeat (3) @(posedge clk);
        for (n = 0; n < nsamp; n = n + 1) begin
            in_valid <= 1; in_i <= inmem[n][47:24]; in_q <= inmem[n][23:0];
            @(posedge clk);
            in_valid <= 0; in_i <= 24'sd0; in_q <= 24'sd0;
            lfsr = {lfsr[14:0], lfsr[15] ^ lfsr[13] ^ lfsr[12] ^ lfsr[10]};
            case (mode)
                0: g = 3;
                1: g = 1;
                default: g = 1 + lfsr[2:0] % 6;
            endcase
            repeat (g) @(posedge clk);
        end
        repeat (30) @(posedge clk);
        $fclose(fo);
        $display("uscite=%0d ovf=%0d", nout, ovf);
        $finish;
    end
endmodule
