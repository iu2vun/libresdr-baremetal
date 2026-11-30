// tb_dsp_ddc.v - testbench della catena DDC. Legge in.hex (24 bit {I12,Q12}) e, se +ncoef>0, coef.hex.
// Scrive out.txt (I Q dell'uscita finale). +inc= +poff= +rm1= +sh= +c= +hb= +ncoef= +n= +mode=<0: 4 clk, 1: 2 clk, 2: casuale 2..7>
`timescale 1ns / 1ps
module tb_dsp_ddc;
    reg clk = 0;
    always #2 clk = ~clk;
    reg rstn = 0;
    reg [31:0] inc = 0, poff = 0;
    reg [12:0] rm1 = 0;
    reg [6:0]  sh = 0;
    reg [17:0] c = 18'h20000;
    reg hb = 1;
    reg cfg_we = 0;
    reg [5:0] cfg_addr = 0;
    reg signed [17:0] cfg_data = 0;
    integer mode = 0, nsamp = 1000, ncoef = 0;
    reg in_valid = 0;
    reg signed [11:0] in_i = 0, in_q = 0;
    wire ov;
    wire signed [23:0] out_i, out_q;
    wire [2:0] ovf;
    wire mv, cv, fv;
    wire signed [23:0] mi, mq, ci, cq, fi, fq;
    reg [23:0] inmem [0:262143];
    reg [17:0] cmem [0:63];
    integer fo, n, g, nout = 0;
    reg [15:0] lfsr = 16'hACE1;

    lsdr_dsp_ddc dut (.clk(clk), .rstn(rstn),
        .cfg_nco_inc(inc), .cfg_nco_poff(poff), .cfg_cic_rm1(rm1), .cfg_cic_sh(sh), .cfg_cic_c(c),
        .cfg_hb_en(hb), .cfg_fir_we(cfg_we), .cfg_fir_addr(cfg_addr), .cfg_fir_data(cfg_data),
        .in_valid(in_valid), .in_i(in_i), .in_q(in_q),
        .out_valid(ov), .out_i(out_i), .out_q(out_q),
        .mix_valid(mv), .mix_i(mi), .mix_q(mq),
        .cic_valid(cv), .cic_i(ci), .cic_q(cq),
        .fir_valid(fv), .fir_i(fi), .fir_q(fq), .ovf(ovf));

    always @(posedge clk) if (ov) begin
        $fwrite(fo, "%0d %0d\n", out_i, out_q);
        nout = nout + 1;
    end

    initial begin
        if (!$value$plusargs("inc=%d", inc))   inc = 0;
        if (!$value$plusargs("poff=%d", poff)) poff = 0;
        if (!$value$plusargs("rm1=%d", rm1))   rm1 = 0;
        if (!$value$plusargs("sh=%d", sh))     sh = 0;
        if (!$value$plusargs("c=%d", c))       c = 18'h20000;
        if (!$value$plusargs("hb=%d", hb))     hb = 1;
        if (!$value$plusargs("mode=%d", mode)) mode = 0;
        if (!$value$plusargs("n=%d", nsamp))   nsamp = 1000;
        if (!$value$plusargs("ncoef=%d", ncoef)) ncoef = 0;
        $readmemh("in.hex", inmem);
        if (ncoef > 0) $readmemh("coef.hex", cmem);
        fo = $fopen("out.txt", "w");
        repeat (20) @(posedge clk);
        rstn <= 1;
        repeat (3) @(posedge clk);
        for (n = 0; n < ncoef; n = n + 1) begin
            cfg_we <= 1; cfg_addr <= n; cfg_data <= cmem[n];
            @(posedge clk);
        end
        cfg_we <= 0;
        repeat (4) @(posedge clk);
        for (n = 0; n < nsamp; n = n + 1) begin
            in_valid <= 1; in_i <= inmem[n][23:12]; in_q <= inmem[n][11:0];
            @(posedge clk);
            in_valid <= 0; in_i <= 12'sd0; in_q <= 12'sd0;
            lfsr = {lfsr[14:0], lfsr[15] ^ lfsr[13] ^ lfsr[12] ^ lfsr[10]};
            case (mode)
                0: g = 3;
                1: g = 1;
                default: g = 1 + lfsr[2:0] % 6;
            endcase
            repeat (g) @(posedge clk);
        end
        repeat (100) @(posedge clk);
        $fclose(fo);
        $display("uscite=%0d ovf=%0d", nout, ovf);
        $finish;
    end
endmodule
