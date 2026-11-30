// tb_stream.v - lsdr_stream da solo: AXI3 slave con memoria (ritardi casuali), sorgente I/Q in l_clk da
// iqin.hex ({I24, Q24}), tracce in fclk da trin.hex (frame per frame, bin in ordine naturale nel file,
// emessi in ordine bit-reverse), consumatore che legge WP, copia il buffer in sout.txt (una parola da 64 bit
// per riga, esadecimale) e aggiorna RP.
// +fmt= +sh= +lw= +iq= +tr= +m=<decimazione tracce> +L=<log2 N> +ntr=<tracce> +niq=<campioni> +gap=<cicli l_clk
// tra campioni - 1, minimo 1> +cper=<periodo del consumatore in cicli clk> +cstop0= +cstop1=<pausa del
// consumatore tra questi cicli> +tsp=<cicli fclk tra due bin delle tracce> +tpm=<pausa massima tra le tracce>
`timescale 1ns / 1ps
module tb_stream;
    reg clk = 0, l_clk = 0;
    always #5 clk = ~clk;
    always #2.035 l_clk = ~l_clk;
    reg fce = 0;
    always @(posedge l_clk) fce <= ~fce;
    wire fclk;
    BUFGCE i_bg (.I(l_clk), .CE(fce), .O(fclk));
    reg rstn = 0;

    reg [18:0] bus_addr = 0; reg [31:0] bus_wdata = 0; reg bus_wr = 0, bus_rd = 0;
    wire bus_ack; wire [31:0] bus_rdata;
    reg s_valid = 0; reg [47:0] s_data = 0;
    reg t_v = 0, t_first = 0, t_last = 0; reg [12:0] t_ad = 0; reg [15:0] t_d = 0, t_n = 0; reg [31:0] t_blk = 0;
    reg [3:0] t_l2n = 6;
    wire [31:0] awaddr; wire [3:0] awlen; wire awvalid; reg awready = 0;
    wire [63:0] wdata; wire wlast, wvalid; reg wready = 0;
    reg [1:0] bresp = 0; reg bvalid = 0; wire bready;
    wire [4:0] l_rsel;
    lsdr_stream dut (.clk(clk), .rstn(rstn), .bus_addr(bus_addr), .bus_wdata(bus_wdata), .bus_wr(bus_wr), .bus_rd(bus_rd),
        .bus_ack(bus_ack), .bus_rdata(bus_rdata), .rsel(5'd3), .l_rsel(l_rsel),
        .l_clk(l_clk), .s_valid(s_valid), .s_data(s_data), .fclk(fclk), .fce(fce),
        .t_v(t_v), .t_first(t_first), .t_last(t_last), .t_ad(t_ad), .t_d(t_d), .t_n(t_n), .t_mode(3'd3),
        .t_blk(t_blk), .t_l2n(t_l2n),
        .m_awaddr(awaddr), .m_awlen(awlen), .m_awvalid(awvalid), .m_awready(awready),
        .m_wdata(wdata), .m_wlast(wlast), .m_wvalid(wvalid), .m_wready(wready),
        .m_bresp(bresp), .m_bvalid(bvalid), .m_bready(bready));

    localparam BASE = 32'h3E000000, RL = 16;
    reg [63:0] mem [0:(1 << (RL - 3)) - 1];
    reg [47:0] iqin [0:200000];
    reg [15:0] trin [0:300000];
    integer fmt = 1, sh = 8, lw = 6, iq = 1, tr = 1, m = 1, L = 6, ntr = 10, niq = 5000, gap = 3;
    integer cper = 200, cstop0 = -1, cstop1 = -1, axerr = 0, tsp = 0, tpm = 40;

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
            if (gcnt == 0) begin s_valid <= 1; s_data <= iqin[iq_i]; iq_i <= iq_i + 1; gcnt <= gap + ({$random} % 2); end
            else gcnt <= gcnt - 1;
        end
    end

    // ---- sorgente tracce (fclk) ----
    reg tr_run = 0; integer f, j, g, tr_done = 0; reg [12:0] br;
    initial begin
        wait (tr_run);
        for (f = 0; f < ntr; f = f + 1) begin
            for (j = 0; j < (1 << L); j = j + 1) begin
                for (g = 0; g < L; g = g + 1) br[g] = j[L - 1 - g];
                br = br & ((1 << L) - 1);
                @(posedge fclk);
                t_v <= 1; t_first <= (j == 0); t_last <= (j == (1 << L) - 1); t_ad <= br;
                t_d <= trin[f * (1 << L) + br]; t_n <= f + 1; t_blk <= f;
                if ({$random} % 4 == 0) begin @(posedge fclk); t_v <= 0; t_first <= $random; t_last <= $random; end
                if (tsp > 0) begin @(posedge fclk); t_v <= 0; repeat (tsp - 1) @(posedge fclk); end
            end
            @(posedge fclk); t_v <= 0;
            repeat ({$random} % tpm) @(posedge fclk);
        end
        tr_done = 1;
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
        if (!$value$plusargs("iq=%d", iq)) iq = 1;
        if (!$value$plusargs("tr=%d", tr)) tr = 1;
        if (!$value$plusargs("m=%d", m)) m = 1;
        if (!$value$plusargs("L=%d", L)) L = 6;
        if (!$value$plusargs("ntr=%d", ntr)) ntr = 10;
        if (!$value$plusargs("niq=%d", niq)) niq = 5000;
        if (!$value$plusargs("gap=%d", gap)) gap = 3;
        if (!$value$plusargs("cper=%d", cper)) cper = 200;
        if (!$value$plusargs("cstop0=%d", cstop0)) cstop0 = -1;
        if (!$value$plusargs("cstop1=%d", cstop1)) cstop1 = -1;
        if (!$value$plusargs("tsp=%d", tsp)) tsp = 0;
        if (!$value$plusargs("tpm=%d", tpm)) tpm = 40;
        t_l2n = L;
        $readmemh("iqin.hex", iqin);
        $readmemh("trin.hex", trin);
        fo = $fopen("sout.txt", "w");
        repeat (10) @(posedge clk); rstn <= 1; repeat (5) @(posedge clk);
        rd(19'h05000, v); $display("id=%h", v);
        wr(19'h05014, BASE); wr(19'h05018, RL); wr(19'h05010, m);
        wr(19'h05008, iq | (tr << 1) | (fmt << 2) | (sh << 4) | (lw << 12));
        wr(19'h0500C, 3);
        v = 3; while (v[0] | v[3]) rd(19'h05024, v);
        wr(19'h05020, 0);
        cons_on <= 1;
        iq_run <= iq; tr_run <= tr;
        wait ((iq_i >= niq || !iq) && (tr_done || !tr));
        repeat (3000) @(posedge clk);
        cons_on <= 0;
        @(posedge clk); while (cons_busy) @(posedge clk);
        v = 2; while (v[1]) begin rd(19'h05024, v); consume; end
        consume;
        $fclose(fo);
        rd(19'h0501C, v); $display("wp=%0d", v);
        rd(19'h05028, v); $display("pkts=%0d", v);
        rd(19'h0502C, v); $display("iq_drop=%0d", v);
        rd(19'h05030, v); $display("tr_drop=%0d", v);
        rd(19'h05034, v); $display("iq_pkts=%0d", v);
        rd(19'h05038, v); $display("tr_pkts=%0d", v);
        rd(19'h05024, v); $display("status=%h", v);
        $display("iq_in=%0d axerr=%0d", iq_i, axerr);
        $finish;
    end
endmodule
