// tb_tx_ddr.v (da tb_tx.v) - lsdr_tx con la lettura DDR (sorgente 2): modello AXI in lettura, buffer costante. Come tb_tx.v
// ma con +ddr=1 la sorgente e' il buffer in DDR (campione costante I=+cI Q=+cQ, 16+16); +const= serve per il confronto.
// lsdr_tx da solo: registri via bus (clk 100 MHz), DUC in l_clk, richieste del framer ogni +gap= cicli
// di l_clk (2 = 1R1T al massimo campionamento). Scrive in txout.txt i campioni d'uscita non mancati (I Q, decimali)
// e conta gli svuotamenti dopo il primo campione valido.
// Parametri: +src= +nsh= +const= +hb= +rm1= +sh= +c= +inc= +poff= +n=<campioni da registrare> +gap= (coefficienti in
// txcoef.hex, 15 righe esadecimali a 18 bit)
`timescale 1ns / 1ps
module tb_tx_ddr;
    reg clk = 0, l_clk = 0;
    always #5 clk = ~clk;
    always #4.069 l_clk = ~l_clk;
    reg rstn = 0;
    reg [18:0] bus_addr = 0; reg [31:0] bus_wdata = 0; reg bus_wr = 0, bus_rd = 0;
    wire bus_ack; wire [31:0] bus_rdata;
    reg req = 0;
    wire signed [11:0] tx_i, tx_q;
    wire [31:0] araddr; wire arvalid; reg arready = 0;
    reg [63:0] rdata = 0; reg rlast = 0; reg rvalid = 0;
    lsdr_tx dut (.clk(clk), .rstn(rstn), .bus_addr(bus_addr), .bus_wdata(bus_wdata), .bus_wr(bus_wr), .bus_rd(bus_rd),
        .bus_ack(bus_ack), .bus_rdata(bus_rdata), .l_clk(l_clk), .req(req), .tx_i(tx_i), .tx_q(tx_q),
        .m_araddr(araddr), .m_arvalid(arvalid), .m_arready(arready), .m_rdata(rdata), .m_rlast(rlast), .m_rresp(2'b00),
        .m_rvalid(rvalid));
    // modello AXI di lettura: ogni parola = due campioni uguali {Q, I, Q, I} con I = cst[31:16], Q = cst[15:0]
    integer lat = 0, beats = 0, ast = 0, seed = 7;
    always @(posedge clk) begin
        rvalid <= 0; rlast <= 0;
        case (ast)
        0: begin arready <= ($random(seed) & 3) != 0; if (arvalid && arready) begin arready <= 0; beats = 0; lat = 3 + ($random(seed) & 15); ast <= 1; end end
        1: begin arready <= 0; if (lat > 0) lat = lat - 1; else ast <= 2; end
        2: if (($random(seed) & 7) != 0) begin
               rvalid <= 1; rdata <= {cst[15:0], cst[31:16], cst[15:0], cst[31:16]}; rlast <= (beats == 15); beats = beats + 1;
               if (beats == 16) ast <= 0;
           end
        endcase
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

    integer src = 1, nsh = 4, hb = 1, rm1 = 3, sh = 8, c = 131072, n = 500, gap = 2, k, fo, got = 0, ur_after = 0;
    reg [31:0] cst = 0, inc = 0, poff = 0, v;
    reg [17:0] coef [0:14];
    reg run = 0, req_d = 0, started = 0;
    integer gc = 0;
    always @(posedge l_clk) begin
        req <= 0;
        if (run) begin
            if (gc == 0) begin req <= 1; gc <= gap - 1; end else gc <= gc - 1;
        end
    end
    always @(posedge l_clk) begin
        req_d <= req;
        if (req_d && got < n) begin
            if (dut.i_duc.underrun) begin
                if (started) ur_after = ur_after + 1;
            end else begin
                started = 1;
                $fwrite(fo, "%0d %0d\n", tx_i, tx_q);
                got = got + 1;
            end
        end
    end

    integer fd = 0;
    always @(posedge l_clk) if (fd != 0) begin
        if (dut.i_duc.fir_v) $fwrite(fd, "F %0d %0d\n", dut.i_duc.fir_i, dut.i_duc.fir_q);
        if (dut.i_duc.hb_v)  $fwrite(fd, "H %0d %0d\n", dut.i_duc.hb_i, dut.i_duc.hb_q);
        if (dut.i_duc.cic_v) $fwrite(fd, "C %0d %0d\n", dut.i_duc.cic_i, dut.i_duc.cic_q);
    end
    initial begin
        if (!$value$plusargs("src=%d", src)) src = 1;
        if ($test$plusargs("dbg")) fd = $fopen("txdbg.txt", "w");
        if (!$value$plusargs("nsh=%d", nsh)) nsh = 4;
        if (!$value$plusargs("hb=%d", hb)) hb = 1;
        if (!$value$plusargs("rm1=%d", rm1)) rm1 = 3;
        if (!$value$plusargs("sh=%d", sh)) sh = 8;
        if (!$value$plusargs("c=%d", c)) c = 131072;
        if (!$value$plusargs("const=%h", cst)) cst = 0;
        if (!$value$plusargs("inc=%h", inc)) inc = 0;
        if (!$value$plusargs("poff=%h", poff)) poff = 0;
        if (!$value$plusargs("n=%d", n)) n = 500;
        if (!$value$plusargs("gap=%d", gap)) gap = 2;
        $readmemh("txcoef.hex", coef);
        fo = $fopen("txout.txt", "w");
        repeat (10) @(posedge clk); rstn <= 1; repeat (5) @(posedge clk);
        rd(19'h06000, v); $display("id=%h", v);
        rd(19'h06FF8, v); $display("ver=%h", v);
        rd(19'h06FFC, v); $display("caps=%h", v);
        for (k = 0; k < 15; k = k + 1) wr(19'h06080 + 4 * k, {{14{coef[k][17]}}, coef[k]});
        wr(19'h06020, inc); wr(19'h06024, poff); wr(19'h06028, rm1); wr(19'h0602C, sh); wr(19'h06030, c);
        wr(19'h06034, cst);
        if (src == 2) begin
            wr(19'h06044, 32'h2C000000); wr(19'h06048, 32'd4096); wr(19'h06040, 1 | (1 << 1));   // DMA: ciclico, 16+16
            repeat (100) @(posedge clk);
            rd(19'h06054, v); $display("dma_status=%h", v);
        end
        wr(19'h0600C, 1 | (hb << 1) | (src << 4) | (nsh << 8));
        rd(19'h06084, v); $display("coef1=%0d", $signed(v));
        wr(19'h06010, 1);
        v = 2; while (v[1]) rd(19'h06014, v);
        run <= 1;
        while (got < n) @(posedge clk);
        run <= 0;
        repeat (20) @(posedge clk);
        $fclose(fo);
        rd(19'h06014, v); $display("status=%h", v);
        rd(19'h06018, v); $display("underruns=%0d", v);
        $display("ur_after=%0d", ur_after);
        $finish;
    end
endmodule
