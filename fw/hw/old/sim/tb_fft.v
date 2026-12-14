// tb_fft.v - blocco lsdr_fft pilotato dal bus registri (clk 100 MHz), flusso in l_clk asincrono.
// fin.hex: campioni {I24,Q24}; win.hex: finestra (17 bit). Scrive fout.txt (bin letti: I Q).
// +L= +inv= +win= +single= +fsh=<fftshift> +sh=<OUT_SHIFT> +gap= +n= +frames=<attesa minima blocchi>
// +hold2=1: seconda lettura dopo altri blocchi (fout2.txt)
// +tmode= +tk= +tstop=: traccia (letta con HOLD in tout.txt / tout2.txt, parole a 32 bit = 2 bin)
`timescale 1ns / 1ps
module tb_fft;
    reg clk = 0, l_clk = 0;
    always #5 clk = ~clk;
    always #2.035 l_clk = ~l_clk;
    reg rstn = 0;
    reg [18:0] bus_addr = 0;
    reg [31:0] bus_wdata = 0;
    reg bus_wr = 0, bus_rd = 0;
    wire bus_ack;
    wire [31:0] bus_rdata;
    reg s_valid = 0;
    reg [47:0] s_data = 0;
    wire [4:0] l_rsel;
    lsdr_fft dut (.clk(clk), .rstn(rstn), .bus_addr(bus_addr), .bus_wdata(bus_wdata), .bus_wr(bus_wr),
        .bus_rd(bus_rd), .bus_ack(bus_ack), .bus_rdata(bus_rdata), .rsel(5'd5), .l_rsel(l_rsel),
        .l_clk(l_clk), .s_valid(s_valid), .s_data(s_data));

    integer L = 6, inv = 0, win = 0, single = 0, fsh = 0, sh = 0, gap = 1, nsamp = 64, frames = 1, hold2 = 0;
    integer tmode = 0, tk = 1, tstop = 0;
    reg [47:0] mem [0:131071];
    reg [16:0] wmem [0:8191];
    integer k, fo, tw, tmo, N;
    reg [31:0] v, f1;

    task wr(input [18:0] a, input [31:0] d);
        begin
            @(posedge clk); bus_addr <= a; bus_wdata <= d; bus_wr <= 1;
            @(posedge clk); bus_wr <= 0;
            tw = 0; while (!bus_ack && tw < 20) begin @(posedge clk); tw = tw + 1; end
        end
    endtask
    task rd(input [18:0] a, output [31:0] d);
        begin
            @(posedge clk); bus_addr <= a; bus_rd <= 1;
            @(posedge clk); bus_rd <= 0;
            tw = 0; @(posedge clk);
            while (!bus_ack && tw < 20) begin @(posedge clk); tw = tw + 1; end
            d = bus_rdata;
        end
    endtask
    task dump(input integer fd);
        begin
            for (k = 0; k < N; k = k + 1) begin
                rd(19'h40000 + 8 * k, v);     $fwrite(fd, "%0d ", $signed(v));
                rd(19'h40000 + 8 * k + 4, v); $fwrite(fd, "%0d\n", $signed(v));
            end
        end
    endtask
    task tdump(input integer fd);
        begin
            for (k = 0; k < N / 2; k = k + 1) begin
                rd(19'h50000 + 4 * k, v); $fwrite(fd, "%0d\n%0d\n", v[15:0], v[31:16]);
            end
        end
    endtask

    // flusso: un campione ogni gap+1 cicli di l_clk (gap = -1: casuale tra 2 e 4 cicli)
    integer sidx = 0, gcnt = 0;
    reg run_stream = 0;
    always @(posedge l_clk) begin
        s_valid <= 0;
        s_data  <= {$random, $random};          // valori casuali fuori dai campioni validi
        if (run_stream && sidx < nsamp) begin
            if (gcnt == 0) begin s_valid <= 1; s_data <= mem[sidx]; sidx <= sidx + 1; gcnt <= (gap < 0) ? 1 + ({$random} % 3) : gap; end
            else gcnt <= gcnt - 1;
        end
    end

    initial begin
        if (!$value$plusargs("L=%d", L)) L = 6;
        if (!$value$plusargs("inv=%d", inv)) inv = 0;
        if (!$value$plusargs("win=%d", win)) win = 0;
        if (!$value$plusargs("single=%d", single)) single = 0;
        if (!$value$plusargs("fsh=%d", fsh)) fsh = 0;
        if (!$value$plusargs("sh=%d", sh)) sh = 0;
        if (!$value$plusargs("gap=%d", gap)) gap = 1;
        if (!$value$plusargs("n=%d", nsamp)) nsamp = 64;
        if (!$value$plusargs("frames=%d", frames)) frames = 1;
        if (!$value$plusargs("hold2=%d", hold2)) hold2 = 0;
        if (!$value$plusargs("tmode=%d", tmode)) tmode = 0;
        if (!$value$plusargs("tk=%d", tk)) tk = 1;
        if (!$value$plusargs("tstop=%d", tstop)) tstop = 0;
        N = 1 << L;
        $readmemh("fin.hex", mem);
        if (win) $readmemh("win.hex", wmem);
        repeat (10) @(posedge clk); rstn <= 1; repeat (5) @(posedge clk);
        rd(19'h04000, v); $display("id=%h", v);
        rd(19'h04008, v); $display("caps=%h", v);
        if (win) begin
            wr(19'h04024, 0);
            for (k = 0; k < N; k = k + 1) wr(19'h04028, wmem[k]);
            rd(19'h04024, v); $display("waddr_after=%0d", v);
        end
        wr(19'h04018, L); wr(19'h0401C, sh);
        wr(19'h04030, tmode | (tstop << 4)); wr(19'h04034, tk);
        wr(19'h0400C, 1 | (inv << 1) | (win << 2) | (single << 3) | (fsh << 4));
        wr(19'h04010, 1);
        v = 2; tmo = 0;
        while (v[1] && tmo < 200) begin rd(19'h04014, v); tmo = tmo + 1; end
        $display("status_after_apply=%h rsel=%0d", v, l_rsel);
        run_stream <= 1;
        if (single) begin
            v = 0; tmo = 0;
            while (!v[2] && tmo < 100000) begin rd(19'h04014, v); tmo = tmo + 1; repeat (20) @(posedge clk); end
            rd(19'h04020, f1); $display("single_done=%0d", v[2]); $display("frames=%0d", f1);
        end else begin
            v = 0; tmo = 0;
            while (v < frames && tmo < 100000) begin rd(19'h04020, v); tmo = tmo + 1; repeat (20) @(posedge clk); end
            wr(19'h0400C, 1 | (inv << 1) | (win << 2) | (fsh << 4) | (1 << 5));     // HOLD
            v = 0; while (!v[3]) rd(19'h04014, v);
            repeat (30) @(posedge clk);
            rd(19'h04020, f1); $display("frame_letto=%0d", f1);
            rd(19'h0402C, v);  $display("seq=%0d", v);
        end
        fo = $fopen("fout.txt", "w"); dump(fo); $fclose(fo);
        rd(19'h04044, v); $display("tseq=%0d", v);
        rd(19'h0403C, v); $display("tstat=%h", v);
        rd(19'h04040, v); $display("tframes=%0d", v);
        fo = $fopen("tout.txt", "w"); tdump(fo); $fclose(fo);
        rd(19'h04014, v); $display("status_end=%h", v);
        if (hold2) begin
            wr(19'h0400C, 1 | (inv << 1) | (win << 2) | (fsh << 4));                 // rilascia HOLD
            v = f1; tmo = 0;
            while (v < f1 + 2 && tmo < 100000) begin rd(19'h04020, v); tmo = tmo + 1; repeat (20) @(posedge clk); end
            wr(19'h0400C, 1 | (inv << 1) | (win << 2) | (fsh << 4) | (1 << 5));
            v = 0; while (!v[3]) rd(19'h04014, v);
            repeat (30) @(posedge clk);
            rd(19'h04020, f1); $display("frame_letto2=%0d", f1);
            rd(19'h0402C, v);  $display("seq2=%0d", v);
            fo = $fopen("fout2.txt", "w"); dump(fo); $fclose(fo);
            rd(19'h04044, v); $display("tseq2=%0d", v);
            fo = $fopen("tout2.txt", "w"); tdump(fo); $fclose(fo);
        end
        $display("fine");
        $finish;
    end
endmodule
