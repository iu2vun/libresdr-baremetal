// tb_fft_trace.v - elaborazione delle tracce da sola. Legge tin.hex ({I32, Q32} per bin, blocchi in ordine
// naturale), consegna i bin di ogni blocco in ordine bit-reverse come il nucleo FFT e, a ogni traccia
// pubblicata, scrive in tout.txt: "seq n done" e poi gli N valori a 16 bit.
// +L= +nblk= +gap=(-1: casuale 0..2) +mode= +k= +stop= +rsblk=(blocco durante il quale ripartire, -1 mai)
// +mode2= +k2= +stop2= +hold0= +hold1=(HOLD attivo per i blocchi hold0..hold1-1)
`timescale 1ns / 1ps
module tb_fft_trace;
    reg clk = 0;  always #2 clk = ~clk;
    reg rclk = 0; always #0.05 rclk = ~rclk;
    reg rst = 1, restart = 0, hold = 0;
    reg [2:0] mode = 0; reg [15:0] kk = 1; reg stop = 0;
    reg v = 0, first = 0, last = 0;
    reg [12:0] ad = 0;
    reg signed [31:0] re = 0, im = 0;
    wire trb, ttog, done;
    wire [31:0] tseq;
    wire [15:0] ng;
    reg  [12:0] raddr = 0;
    wire [31:0] rdata;
    lsdr_fft_trace dut (.clk(clk), .rst(rst), .restart(restart), .cfg_mode(mode), .cfg_k(kk), .cfg_stop(stop),
        .hold(hold), .single(1'b0), .in_v(v), .in_first(first), .in_last(last), .in_ad(ad), .in_re(re), .in_im(im),
        .tr_rb(trb), .tr_tog(ttog), .tr_seq(tseq), .n_gray(ng), .done(done),
        .rclk(rclk), .raddr(raddr), .rdata(rdata));

    reg [63:0] mem [0:262143];
    integer L = 6, N, nblk = 4, gap = 0, m1 = 0, k1 = 1, s1 = 0, rsblk = -1, m2 = 0, k2 = 1, s2 = 0;
    integer hold0 = -1, hold1 = -1, b, j, g, gg, fo, k, npub = 0;
    reg [12:0] br;

    function [15:0] gray2bin(input [15:0] x);
        integer q;
        begin
            gray2bin[15] = x[15];
            for (q = 14; q >= 0; q = q - 1) gray2bin[q] = gray2bin[q + 1] ^ x[q];
        end
    endfunction

    // allineamento dell'uscita per lo streaming: il primo bin (st_first) e' sempre il bin 0
    integer ferr = 0, nfirst = 0;
    always @(posedge clk) if (dut.st_v) begin
        if (dut.st_first) nfirst = nfirst + 1;
        if (dut.st_first != (dut.st_ad == 13'd0)) ferr = ferr + 1;
    end

    // lettura della traccia pubblicata a ogni pubblicazione (clock di lettura molto piu' veloce)
    always @(ttog) begin
        @(posedge rclk);
        $fwrite(fo, "%0d %0d %0d\n", tseq, gray2bin(ng), done);
        for (k = 0; k < N / 2; k = k + 1) begin
            raddr = {trb, k[11:0]};
            @(posedge rclk); @(posedge rclk);
            $fwrite(fo, "%0d\n%0d\n", rdata[15:0], rdata[31:16]);
        end
        npub = npub + 1;
    end

    initial begin
        if (!$value$plusargs("L=%d", L)) L = 6;
        if (!$value$plusargs("nblk=%d", nblk)) nblk = 4;
        if (!$value$plusargs("gap=%d", gap)) gap = 0;
        if (!$value$plusargs("mode=%d", m1)) m1 = 0;
        if (!$value$plusargs("k=%d", k1)) k1 = 1;
        if (!$value$plusargs("stop=%d", s1)) s1 = 0;
        if (!$value$plusargs("rsblk=%d", rsblk)) rsblk = -1;
        if (!$value$plusargs("mode2=%d", m2)) m2 = 0;
        if (!$value$plusargs("k2=%d", k2)) k2 = 1;
        if (!$value$plusargs("stop2=%d", s2)) s2 = 0;
        if (!$value$plusargs("hold0=%d", hold0)) hold0 = -1;
        if (!$value$plusargs("hold1=%d", hold1)) hold1 = -1;
        N = 1 << L;
        $readmemh("tin.hex", mem);
        fo = $fopen("tout.txt", "w");
        mode = m1; kk = k1; stop = s1;
        repeat (10) @(posedge clk);
        rst <= 0;
        repeat (5) @(posedge clk);
        for (b = 0; b < nblk; b = b + 1) begin
            hold <= (b >= hold0 && b < hold1);
            for (j = 0; j < N; j = j + 1) begin
                for (g = 0; g < L; g = g + 1) br[g] = j[L - 1 - g];
                br = br & (N - 1);
                v <= 1; first <= (j == 0); last <= (j == N - 1); ad <= br;
                re <= mem[b * N + br][63:32]; im <= mem[b * N + br][31:0];
                if (b == rsblk && j == N / 2) begin
                    mode <= m2; kk <= k2; stop <= s2; restart <= 1;
                end
                @(posedge clk);
                v <= 0; restart <= 0; re <= $random; im <= $random; ad <= $random; first <= $random; last <= $random;
                gg = (gap < 0) ? ({$random} % 3) : gap;
                for (g = 0; g < gg; g = g + 1) @(posedge clk);
            end
        end
        hold <= 0;
        repeat (2000) @(posedge clk);
        $fclose(fo);
        $display("pubblicate=%0d done=%0d n=%0d st_first=%0d st_err=%0d", npub, done, gray2bin(ng), nfirst, ferr);
        $finish;
    end
endmodule
