// tb_fft_core.v - nucleo FFT da solo: legge fin.hex ({I24,Q24}), +L= +gap= +n=, scrive fout.txt
// (per ogni uscita valida: tag I Q). Il primo campione d'ingresso ha tag 0.
`timescale 1ns / 1ps
module tb_fft_core;
    reg clk = 0; always #2 clk = ~clk;
    reg rst = 1;
    reg [3:0] L = 6;
    reg v = 0; reg [12:0] tag = 0;
    reg signed [23:0] xr = 0, xi = 0;
    wire vo; wire [12:0] to; wire signed [37:0] yr, yi;
    lsdr_fft_core dut (.clk(clk), .rst(rst), .log2n(L), .v_in(v), .tag_in(tag), .xr(xr), .xi(xi),
        .v_out(vo), .tag_out(to), .yr(yr), .yi(yi));
    reg [47:0] mem [0:65535];
    integer n = 0, nsamp = 0, gap = 1, g, fo, cnt = 0;
    always @(posedge clk) if (vo) begin $fwrite(fo, "%0d %0d %0d\n", to, yr, yi); cnt = cnt + 1; end
    initial begin
        if (!$value$plusargs("L=%d", L)) L = 6;
        if (!$value$plusargs("gap=%d", gap)) gap = 1;
        if (!$value$plusargs("n=%d", nsamp)) nsamp = 64;
        $readmemh("fin.hex", mem);
        fo = $fopen("fout.txt", "w");
        repeat (40) @(posedge clk);
        rst <= 0;
        repeat (5) @(posedge clk);
        for (n = 0; n < nsamp; n = n + 1) begin
            v <= 1; xr <= mem[n][47:24]; xi <= mem[n][23:0]; tag <= n[12:0];
            @(posedge clk); v <= 0;
            // tra un campione valido e l'altro: valori casuali (nessuna dipendenza da dati fermi)
            for (g = 0; g < gap; g = g + 1) begin
                xr <= $random; xi <= $random; tag <= $random;
                @(posedge clk);
            end
        end
        repeat (100) @(posedge clk);
        $fclose(fo);
        $display("uscite=%0d", cnt);
        $finish;
    end
endmodule
