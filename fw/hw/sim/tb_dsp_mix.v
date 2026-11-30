// tb_dsp_mix.v - testbench del mixer: legge in.hex, scrive out.txt
// +inc=<dec> +poff=<dec> +mode=<0: valid ogni 4 clk, 1: valid a ogni clk, 2: gap casuali> +n=<campioni>
`timescale 1ns / 1ps
module tb_dsp_mix;
    reg clk = 0;
    always #4 clk = ~clk;
    reg rstn = 0;
    reg [31:0] inc = 0, poff = 0;
    integer mode = 0, nsamp = 65536;
    reg        in_valid = 0;
    reg signed [11:0] in_i = 0, in_q = 0;
    wire       out_valid;
    wire signed [23:0] out_i, out_q;
    reg [23:0] inmem [0:65535];
    integer fo, n, g, cyc = 0, first_in = -1, first_out = -1;
    reg [15:0] lfsr = 16'hACE1;

    lsdr_dsp_mix dut (.clk(clk), .rstn(rstn), .nco_inc(inc), .nco_poff(poff),
        .in_valid(in_valid), .in_i(in_i), .in_q(in_q),
        .out_valid(out_valid), .out_i(out_i), .out_q(out_q));

    always @(posedge clk) begin
        cyc <= cyc + 1;
        if (out_valid) begin
            if (first_out < 0) first_out = cyc;
            $fwrite(fo, "%0d %0d\n", out_i, out_q);
        end
    end

    initial begin
        if (!$value$plusargs("inc=%d", inc))   inc = 0;
        if (!$value$plusargs("poff=%d", poff)) poff = 0;
        if (!$value$plusargs("mode=%d", mode)) mode = 0;
        if (!$value$plusargs("n=%d", nsamp))   nsamp = 65536;
        $readmemh("in.hex", inmem);
        fo = $fopen("out.txt", "w");
        repeat (10) @(posedge clk);
        rstn <= 1;
        repeat (5) @(posedge clk);
        for (n = 0; n < nsamp; n = n + 1) begin
            in_valid <= 1; in_i <= inmem[n][23:12]; in_q <= inmem[n][11:0];
            if (first_in < 0) first_in = cyc;
            @(posedge clk);
            in_valid <= 0; in_i <= 12'sd0; in_q <= 12'sd0;
            lfsr = {lfsr[14:0], lfsr[15] ^ lfsr[13] ^ lfsr[12] ^ lfsr[10]};
            case (mode)
                0: g = 3;
                1: g = 0;
                default: g = lfsr[2:0];
            endcase
            repeat (g) @(posedge clk);
        end
        repeat (30) @(posedge clk);
        $fclose(fo);
        $display("latenza in_valid->out_valid: %0d cicli", first_out - first_in);
        $finish;
    end
endmodule
