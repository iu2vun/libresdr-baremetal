// tb_fir_sym.v - lsdr_dsp_fir_sym da solo. Legge fin.hex ({I24, Q24}) e fcoef.hex (NU coefficienti a 18 bit),
// scrive fout.txt (I Q per riga). +n=<campioni> +gap=<cicli in piu' tra i campioni, minimo 1> +rgap=<1: gap
// casuale da gap a gap+2> +load=<1: carica i coefficienti, 0: valori del reset>
`timescale 1ns / 1ps
module tb_fir_sym;
    localparam NU = 64;
    reg clk = 0;
    always #5 clk = ~clk;
    reg clr = 1;
    reg we = 0; reg [5:0] addr = 0; reg signed [17:0] data = 0;
    reg iv = 0; reg signed [23:0] xi = 0, xq = 0;
    wire ov, ovf; wire signed [23:0] yi, yq;
    lsdr_dsp_fir_sym #(.NU(NU)) dut (.clk(clk), .clr(clr), .cfg_we(we), .cfg_addr(addr), .cfg_data(data),
        .in_valid(iv), .in_i(xi), .in_q(xq), .out_valid(ov), .out_i(yi), .out_q(yq), .ovf(ovf));

    reg [47:0] mem [0:65535];
    reg [17:0] cm [0:NU-1];
    integer n = 1000, gap = 1, rgap = 0, load = 1, k, g, fo, nout = 0;
    always @(posedge clk) if (ov) begin $fwrite(fo, "%0d %0d\n", yi, yq); nout = nout + 1; end
    initial begin
        if (!$value$plusargs("n=%d", n)) n = 1000;
        if (!$value$plusargs("gap=%d", gap)) gap = 1;
        if (!$value$plusargs("rgap=%d", rgap)) rgap = 0;
        if (!$value$plusargs("load=%d", load)) load = 1;
        $readmemh("fin.hex", mem);
        if (load) $readmemh("fcoef.hex", cm);
        fo = $fopen("fout.txt", "w");
        repeat (20) @(posedge clk);
        clr <= 0;
        if (load)
            for (k = 0; k < NU; k = k + 1) begin
                @(posedge clk); we <= 1; addr <= k; data <= cm[k];
            end
        @(posedge clk); we <= 0;
        repeat (8) @(posedge clk);
        for (k = 0; k < n; k = k + 1) begin
            @(posedge clk); iv <= 1; xi <= mem[k][47:24]; xq <= mem[k][23:0];
            g = gap + (rgap ? ({$random} % 3) : 0);
            repeat (g) begin @(posedge clk); iv <= 0; xi <= $random; xq <= $random; end
        end
        repeat (40) @(posedge clk);
        $fclose(fo);
        $display("nout=%0d ovf=%0d", nout, ovf);
        $finish;
    end
endmodule
