// tb_stream.v - lsdr_stream da solo (VERSION 3, solo I/Q): AXI3 slave con memoria (ritardi casuali), sorgente I/Q
// in l_clk da iqin.hex ({I24, Q24}), consumatore che legge WP, copia il buffer in sout.txt (una parola da 64 bit
// per riga, esadecimale) e aggiorna RP.
// +fmt= +sh= +lw= +niq=<campioni> +gap=<cicli l_clk tra campioni - 1, minimo 1> +rnd=<1: +0/+1 ciclo casuale>
// +cper=<periodo del consumatore in cicli clk> +cstop0= +cstop1=<pausa del consumatore tra questi cicli>
// +lclk=<semiperiodo di l_clk in ps>
`timescale 1ns / 1ps
module tb_stream;
    reg clk = 0, l_clk = 0;
    always #5 clk = ~clk;
    integer lhp = 6510;
    initial begin
        if (!$value$plusargs("lclk=%d", lhp)) lhp = 6510;
        forever #(lhp / 1000.0) l_clk = ~l_clk;
    end
    reg rstn = 0;

    reg [18:0] bus_addr = 0; reg [31:0] bus_wdata = 0; reg bus_wr = 0, bus_rd = 0;
    wire bus_ack; wire [31:0] bus_rdata;
    reg s_valid = 0; reg [47:0] s_data = 0;
    wire [31:0] awaddr; wire [3:0] awlen; wire awvalid; reg awready = 0;
    wire [63:0] wdata; wire wlast, wvalid; reg wready = 0;
    reg [1:0] bresp = 0; reg bvalid = 0; wire bready;
    wire [4:0] l_rsel;
    lsdr_stream dut (.clk(clk), .rstn(rstn), .bus_addr(bus_addr), .bus_wdata(bus_wdata), .bus_wr(bus_wr), .bus_rd(bus_rd),
        .bus_ack(bus_ack), .bus_rdata(bus_rdata), .rsel(5'd3), .l_rsel(l_rsel),
        .l_clk(l_clk), .s_valid(s_valid), .s_data(s_data),
        .m_awaddr(awaddr), .m_awlen(awlen), .m_awvalid(awvalid), .m_awready(awready),
        .m_wdata(wdata), .m_wlast(wlast), .m_wvalid(wvalid), .m_wready(wready),
        .m_bresp(bresp), .m_bvalid(bvalid), .m_bready(bready));

    localparam BASE = 32'h3E000000, RL = 16;
    reg [63:0] mem [0:(1 << (RL - 3)) - 1];
    reg [47:0] iqin [0:200000];
    integer fmt = 1, sh = 8, lw = 6, niq = 5000, gap = 3, rnd = 1;
    integer cper = 200, cstop0 = -1, cstop1 = -1, axerr = 0;

    // ---- slave AXI3: un burst alla volta ----
    reg [31:0] a_addr; reg [4:0] a_beats, a_cnt; reg in_b = 0; integer bd;
    always @(posedge clk) begin
        awready <= ($random & 3) != 0;
        wready  <= ($random & 3) != 0;
        if (awvalid && awready) begin
            a_addr <= awaddr; a_beats <= awlen + 5'd1; a_cnt <= 0;
            if ((awaddr & 32'hFFF) + ((awlen + 1) * 8) > 32'h1000) begin $display("ERRORE: burst attraversa 4 KB"); axerr = axerr + 1; end
            if (awaddr < BASE || awaddr + (awlen + 1) * 8 > BASE + (1 << RL)) begin $display("ERRORE: indirizzo fuori dal buffer %h", awaddr); axerr = axerr + 1; end
        end
        if (wvalid && wready) begin
            mem[((a_addr - BASE) >> 3) + a_cnt] <= wdata;
            a_cnt <= a_cnt + 1;
            if (wlast != (a_cnt + 1 == a_beats)) begin $display("ERRORE: WLAST"); axerr = axerr + 1; end
            if (wlast) begin in_b <= 1; bd = $random & 15; end
        end
        if (in_b && !bvalid) begin
            if (bd == 0) bvalid <= 1; else bd = bd - 1;
        end
        if (bvalid && bready) begin bvalid <= 0; in_b <= 0; end
    end

    task wr(input [18:0] a, input [31:0] d);
        begin
            @(posedge clk); bus_addr <= a; bus_wdata <= d; bus_wr <= 1;
            @(posedge clk); bus_wr <= 0;
            while (!bus_ack) @(posedge clk);
        end
    endtask
    task rd(input [18:0] a, output [31:0] d);
        begin
            @(posedge clk); bus_addr <= a; bus_rd <= 1;
            @(posedge clk); bus_rd <= 0;
            while (!bus_ack) @(posedge clk);
            d = bus_rdata;
        end
    endtask

    // ---- sorgente I/Q ----
    reg iq_run = 0; integer iq_i = 0, gcnt = 0;
    always @(posedge l_clk) begin
        s_valid <= 0; s_data <= {$random, $random};
        if (iq_run && iq_i < niq) begin
            if (gcnt == 0) begin s_valid <= 1; s_data <= iqin[iq_i]; iq_i <= iq_i + 1; gcnt <= gap + (rnd ? ({$random} % 2) : 0); end
            else gcnt <= gcnt - 1;
        end
    end

    // ---- consumatore ----
    integer fo, cyc = 0; reg [31:0] wpv, rpv, v; reg cons_on = 0, cons_busy = 0;
    always @(posedge clk) cyc <= cyc + 1;
    task consume;
        begin
            rd(19'h0501C, wpv);
            while (rpv != wpv) begin
                $fwrite(fo, "%016h\n", mem[(rpv & ((1 << RL) - 1)) >> 3]);
                rpv = rpv + 8;
            end
            wr(19'h05020, rpv);
        end
    endtask
    initial begin
        rpv = 0;
        wait (cons_on);
        forever begin
            repeat (cper) @(posedge clk);
            if (!(cyc >= cstop0 && cyc < cstop1) && cons_on) begin cons_busy = 1; consume; cons_busy = 0; end
        end
    end

    initial begin
        if (!$value$plusargs("fmt=%d", fmt)) fmt = 1;
        if (!$value$plusargs("sh=%d", sh)) sh = 8;
        if (!$value$plusargs("lw=%d", lw)) lw = 6;
        if (!$value$plusargs("niq=%d", niq)) niq = 5000;
        if (!$value$plusargs("gap=%d", gap)) gap = 3;
        if (!$value$plusargs("cper=%d", cper)) cper = 200;
        if (!$value$plusargs("cstop0=%d", cstop0)) cstop0 = -1;
        if (!$value$plusargs("cstop1=%d", cstop1)) cstop1 = -1;
        if (!$value$plusargs("rnd=%d", rnd)) rnd = 1;
        $readmemh("iqin.hex", iqin);
        fo = $fopen("sout.txt", "w");
        repeat (10) @(posedge clk); rstn <= 1; repeat (5) @(posedge clk);
        rd(19'h05000, v); $display("id=%h", v);
        rd(19'h05004, v); $display("ver=%h", v);
        rd(19'h05FFC, v); $display("caps=%h", v);
        wr(19'h05014, BASE); wr(19'h05018, RL);
        wr(19'h05008, 1 | (fmt << 2) | (sh << 4) | (lw << 12));
        wr(19'h0500C, 3);
        v = 3; while (v[0] | v[3]) rd(19'h05024, v);
        wr(19'h05020, 0);
        cons_on <= 1;
        iq_run <= 1;
        wait (iq_i >= niq);
        repeat (3000) @(posedge clk);
        cons_on <= 0;
        @(posedge clk); while (cons_busy) @(posedge clk);
        v = 2; while (v[1]) begin rd(19'h05024, v); consume; end
        consume;
        $fclose(fo);
        rd(19'h0501C, v); $display("wp=%0d", v);
        rd(19'h05028, v); $display("pkts=%0d", v);
        rd(19'h0502C, v); $display("iq_drop=%0d", v);
        rd(19'h05034, v); $display("iq_pkts=%0d", v);
        rd(19'h05024, v); $display("status=%h", v);
        $display("iq_in=%0d axerr=%0d", iq_i, axerr);
        $finish;
    end
endmodule
