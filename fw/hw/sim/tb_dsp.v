// tb_dsp.v - testbench del blocco lsdr_dsp pilotato dal bus registri (clk 100 MHz) con l_clk asincrono.
// Legge in.hex ({I12,Q12}) e coef.hex. Scrive out.txt (campioni catturati: I Q).
// +inc= +poff= +rm1= +sh= +c= +hb= +ch= +en= +src=<sorgente router> +len= +ncoef= +n= +gap=<clock l_clk tra campioni>
// +src2= +len2=: seconda cattura (out2.txt) con un'altra sorgente, catena e flusso in corsa
`timescale 1ns / 1ps
module tb_dsp;
    reg clk = 0, l_clk = 0;
    always #5 clk = ~clk;
    always #2.035 l_clk = ~l_clk;
    reg rstn = 0;
    reg [18:0] bus_addr = 0;
    reg [31:0] bus_wdata = 0;
    reg bus_wr = 0, bus_rd = 0;
    wire bus_ack;
    wire [31:0] bus_rdata;
    reg rx_valid = 0;
    reg signed [11:0] i1 = 0, q1 = 0;

    reg [31:0] inc = 0, poff = 0, c = 32'h20000, rm1 = 0, sh = 0, hb = 1, ch = 0, en = 1, src = 6, len = 100, gap = 3, src2 = 99, len2 = 0;
    integer ncoef = 0, nsamp = 1000;
    reg [23:0] inmem [0:262143];
    reg [17:0] cmem [0:63];
    reg run_stream = 0;
    integer n, k, fo, tmo, tw;
    reg [31:0] v;

    lsdr_dsp dut (.clk(clk), .rstn(rstn), .bus_addr(bus_addr), .bus_wdata(bus_wdata), .bus_wr(bus_wr),
        .bus_rd(bus_rd), .bus_ack(bus_ack), .bus_rdata(bus_rdata),
        .l_clk(l_clk), .rx_valid(rx_valid), .rx1_i(i1), .rx1_q(q1), .rx2_i(q1), .rx2_q(i1));

    task wr(input [18:0] a, input [31:0] d);
        begin
            @(posedge clk); bus_addr <= a; bus_wdata <= d; bus_wr <= 1;
            @(posedge clk); bus_wr <= 0;
            tw = 0;
            while (!bus_ack && tw < 20) begin @(posedge clk); tw = tw + 1; end
        end
    endtask
    task rd(input [18:0] a, output [31:0] d);
        begin
            @(posedge clk); bus_addr <= a; bus_rd <= 1;
            @(posedge clk); bus_rd <= 0;
            tw = 0;
            @(posedge clk);
            while (!bus_ack && tw < 20) begin @(posedge clk); tw = tw + 1; end
            d = bus_rdata;
        end
    endtask

    // flusso d'ingresso nel dominio l_clk: un campione ogni gap+1 clock
    integer sidx = 0, gcnt = 0;
    always @(posedge l_clk) begin
        rx_valid <= 0;
        if (run_stream && sidx < nsamp) begin
            if (gcnt == 0) begin
                rx_valid <= 1; i1 <= inmem[sidx][23:12]; q1 <= inmem[sidx][11:0];
                sidx <= sidx + 1; gcnt <= gap;
            end else gcnt <= gcnt - 1;
        end
    end

    initial begin
        if (!$value$plusargs("inc=%d", inc)) inc = 0;
        if (!$value$plusargs("poff=%d", poff)) poff = 0;
        if (!$value$plusargs("rm1=%d", rm1)) rm1 = 0;
        if (!$value$plusargs("sh=%d", sh)) sh = 0;
        if (!$value$plusargs("c=%d", c)) c = 32'h20000;
        if (!$value$plusargs("hb=%d", hb)) hb = 1;
        if (!$value$plusargs("ch=%d", ch)) ch = 0;
        if (!$value$plusargs("en=%d", en)) en = 1;
        if (!$value$plusargs("src=%d", src)) src = 6;
        if (!$value$plusargs("src2=%d", src2)) src2 = 99;
        if (!$value$plusargs("len2=%d", len2)) len2 = 0;
        if (!$value$plusargs("len=%d", len)) len = 100;
        if (!$value$plusargs("gap=%d", gap)) gap = 3;
        if (!$value$plusargs("ncoef=%d", ncoef)) ncoef = 0;
        if (!$value$plusargs("n=%d", nsamp)) nsamp = 1000;
        $readmemh("in.hex", inmem);
        if (ncoef > 0) $readmemh("coef.hex", cmem);
        fo = $fopen("out.txt", "w");
        repeat (10) @(posedge clk);
        rstn <= 1;
        repeat (5) @(posedge clk);
        rd(19'h02000, v); $display("id=%h", v);
        rd(19'h02008, v); $display("caps=%h", v);
        rd(19'h02004, v); $display("dspver=%h", v);
        rd(19'h03000, v); $display("rid=%h", v);
        rd(19'h03008, v); $display("rcaps=%h", v);
        rd(19'h0300C, v); $display("srcp=%h", v);
        rd(19'h03010, v); $display("dstp=%h", v);
        rd(19'h03040, v); $display("sel0_reset=%0d", v);
        wr(19'h0305C, 32'd17); rd(19'h0305C, v); $display("sel7=%0d", v);
        wr(19'h0200C, {29'd0, ch[0], hb[0], en[0]});
        wr(19'h02020, inc); wr(19'h02024, poff);
        wr(19'h02028, rm1); wr(19'h0202C, sh); wr(19'h02030, c);
        for (k = 0; k < ncoef; k = k + 1) wr(19'h02080 + 4 * k, {14'd0, cmem[k]});
        wr(19'h02044, len); wr(19'h03040, src);
        rd(19'h02084, v); $display("coef1=%0d", $signed(v));
        rd(19'h02044, v); $display("len=%0d", v);
        wr(19'h02010, 1);
        repeat (3) @(posedge clk);
        v = 2;
        tmo = 0;
        while (v[1] && tmo < 200) begin rd(19'h02014, v); tmo = tmo + 1; end
        $display("apply_busy_poll=%0d", tmo);
        rd(19'h02014, v); $display("status_after_apply=%h", v);
        wr(19'h02040, 1);
        repeat (20) @(posedge clk);
        rd(19'h0204C, v); $display("cap_busy=%0d", v[0]);
        run_stream <= 1;
        v = 1; tmo = 0;
        while (v[0] && tmo < 4000) begin rd(19'h0204C, v); tmo = tmo + 1; repeat (20) @(posedge clk); end
        $display("cap_wait_poll=%0d busy=%0d", tmo, v[0]);
        rd(19'h02014, v); $display("status_end=%h", v);
        if (!v[0] || tmo >= 4000) $display("NOTE: catena ferma o cattura non completata");
        for (k = 0; k < len && !(tmo >= 4000); k = k + 1) begin
            rd(19'h10000 + 8 * k, v);       $fwrite(fo, "%0d ", $signed(v));
            rd(19'h10000 + 8 * k + 4, v);   $fwrite(fo, "%0d\n", $signed(v));
        end
        $fclose(fo);
        if (len2 > 0 && tmo < 4000) begin
            // seconda cattura: nuova sorgente con la catena in funzione e il flusso che continua
            fo = $fopen("out2.txt", "w");
            wr(19'h03040, src2); wr(19'h02044, len2);
            wr(19'h02040, 1);
            v = 1; tmo = 0;
            repeat (20) @(posedge clk);
            while (v[0] && tmo < 4000) begin rd(19'h0204C, v); tmo = tmo + 1; repeat (20) @(posedge clk); end
            $display("cap2_wait_poll=%0d busy=%0d", tmo, v[0]);
            for (k = 0; k < len2 && !(tmo >= 4000); k = k + 1) begin
                rd(19'h10000 + 8 * k, v);       $fwrite(fo, "%0d ", $signed(v));
                rd(19'h10000 + 8 * k + 4, v);   $fwrite(fo, "%0d\n", $signed(v));
            end
            $fclose(fo);
        end
        $display("fine");
        $finish;
    end
endmodule
