// tb_dsp_cic.v - testbench del decimatore CIC. Legge in.hex (48 bit: {I24,Q24}),
// scrive out.txt (I Q per ogni campione di uscita) e stampa ovf.
// +rm1= +sh= +c= +mode=<0: spaziatura 4 clk, 1: spaziatura 2 clk, 2: casuale 2..7> +n=
`timescale 1ns / 1ps
module tb_dsp_cic;
    reg clk = 0;
    always #2 clk = ~clk;
    reg clr = 1;
    reg [12:0] rm1 = 0;
    reg [6:0]  sh = 0;
    reg [17:0] c = 18'h20000;
    integer mode = 0, nsamp = 1000;
    reg in_valid = 0;
    reg signed [23:0] in_i = 0, in_q = 0;
    wire ov, ovf;
    wire signed [23:0] out_i, out_q;
    reg [47:0] inmem [0:262143];
    integer fo, n, g, nout = 0;
    reg [15:0] lfsr = 16'hACE1;

    lsdr_dsp_cic dut (.clk(clk), .clr(clr), .cfg_rm1(rm1), .cfg_sh(sh), .cfg_c(c),
        .in_valid(in_valid), .in_i(in_i), .in_q(in_q),
        .out_valid(ov), .out_i(out_i), .out_q(out_q), .ovf(ovf));

    always @(posedge clk) if (ov) begin
        $fwrite(fo, "%0d %0d\n", out_i, out_q);
        nout = nout + 1;
    end

    initial begin
        if (!$value$plusargs("rm1=%d", rm1)) rm1 = 0;
        if (!$value$plusargs("sh=%d", sh))   sh = 0;
        if (!$value$plusargs("c=%d", c))     c = 18'h20000;
        if (!$value$plusargs("mode=%d", mode)) mode = 0;
        if (!$value$plusargs("n=%d", nsamp)) nsamp = 1000;
        $readmemh("in.hex", inmem);
        fo = $fopen("out.txt", "w");
        repeat (20) @(posedge clk);
        clr <= 0;
        repeat (5) @(posedge clk);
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
        repeat (80) @(posedge clk);
        $fclose(fo);
        $display("uscite=%0d ovf=%0d", nout, ovf);
        $finish;
    end
endmodule
