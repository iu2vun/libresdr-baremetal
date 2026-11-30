// tb_lsdr_base.v — testbench del blocco registri lsdr_base
// iverilog -g2005 -o tb ../sim/tb_lsdr_base.v ../rtl/lsdr_base.v ../rtl/lsdr_spi_ad9363.v \
//          ../rtl/lsdr_spi_dac5311.v ../rtl/lsdr_freqmeter.v && vvp tb

`timescale 1ns / 1ps

module tb_lsdr_base;

    reg clk = 0;   always #5    clk   = ~clk;     // 100 MHz
    reg clk40 = 0; always #12.5 clk40 = ~clk40;   // 40 MHz
    reg clk10 = 0; always #50   clk10 = ~clk10;   // 10 MHz
    reg rstn = 0;
    reg pps = 0;

    reg  [11:0] awaddr, araddr;
    reg         awvalid = 0, wvalid = 0, bready = 0, arvalid = 0, rready = 0;
    reg  [31:0] wdata;
    reg  [3:0]  wstrb = 4'hF;
    wire        awready, wready, bvalid, arready, rvalid;
    wire [1:0]  bresp, rresp;
    wire [31:0] rdata;

    wire [1:0] led;
    wire [3:0] gpo, gpoe;
    wire ad_resetb, ad_enable, ad_txnrx, ad_en_agc, ad_sync_in;
    wire [3:0] ad_ctrl_in;
    wire spi_csn, spi_sclk, spi_mosi;
    reg  spi_miso = 0;
    wire dac_syncn, dac_sclk, dac_sdi;

    lsdr_base #(.GATE_DEF(32'd10_000)) dut (
        .s_axi_aclk(clk), .s_axi_aresetn(rstn),
        .s_axi_awaddr(awaddr), .s_axi_awvalid(awvalid), .s_axi_awready(awready),
        .s_axi_wdata(wdata), .s_axi_wstrb(wstrb), .s_axi_wvalid(wvalid), .s_axi_wready(wready),
        .s_axi_bresp(bresp), .s_axi_bvalid(bvalid), .s_axi_bready(bready),
        .s_axi_araddr(araddr), .s_axi_arvalid(arvalid), .s_axi_arready(arready),
        .s_axi_rdata(rdata), .s_axi_rresp(rresp), .s_axi_rvalid(rvalid), .s_axi_rready(rready),
        .pl_led(led), .gpio_o(gpo), .gpio_oe(gpoe), .gpio_i(4'b1010),
        .ad_resetb(ad_resetb), .ad_enable(ad_enable), .ad_txnrx(ad_txnrx),
        .ad_en_agc(ad_en_agc), .ad_sync_in(ad_sync_in), .ad_ctrl_in(ad_ctrl_in),
        .ad_ctrl_out(8'hA5),
        .ad_spi_csn(spi_csn), .ad_spi_sclk(spi_sclk), .ad_spi_mosi(spi_mosi), .ad_spi_miso(spi_miso),
        .dac_syncn(dac_syncn), .dac_sclk(dac_sclk), .dac_sdi(dac_sdi),
        .clk40(clk40), .clk10(clk10), .pps_in(pps)
    );

    integer errors = 0;

    // ---------------- AXI helpers ----------------
    task axi_write(input [11:0] a, input [31:0] d, output [1:0] resp);
        begin
            @(posedge clk);
            awaddr <= a; awvalid <= 1; wdata <= d; wvalid <= 1; bready <= 1;
            // attende l'handshake di entrambi i canali
            while (awvalid || wvalid) begin
                @(posedge clk);
                if (awvalid && awready) awvalid <= 0;
                if (wvalid  && wready)  wvalid  <= 0;
                #1;
            end
            while (!bvalid) @(posedge clk);
            resp = bresp;
            @(posedge clk); bready <= 0;
        end
    endtask

    task axi_read(input [11:0] a, output [31:0] d);
        begin
            @(posedge clk);
            araddr <= a; arvalid <= 1; rready <= 1;
            @(posedge clk);
            while (!arready) @(posedge clk);
            arvalid <= 0;
            while (!rvalid) @(posedge clk);
            d = rdata;
            @(posedge clk); rready <= 0;
        end
    endtask

    task check(input [255:0] name, input [31:0] got, input [31:0] exp);
        begin
            if (got !== exp) begin
                $display("FAIL %0s: letto %08h atteso %08h", name, got, exp);
                errors = errors + 1;
            end else
                $display("ok   %0s = %08h", name, got);
        end
    endtask

    // ---------------- modello slave SPI AD9363 (modo 1) ----------------
    reg [23:0] spi_rx_word;
    reg [7:0]  spi_reply = 8'h0A;          // es. product ID
    integer    spi_bits;
    always @(negedge spi_csn) begin spi_rx_word = 0; spi_bits = 0; end
    always @(negedge spi_sclk) if (!spi_csn) begin
        spi_rx_word = {spi_rx_word[22:0], spi_mosi};
        spi_bits = spi_bits + 1;
    end
    // dopo 16 bit l'AD9363 guida il dato su SPI_DO, aggiornato sul fronte di salita
    always @(posedge spi_sclk) if (!spi_csn && spi_bits >= 16)
        spi_miso <= #3 spi_reply[23 - spi_bits];

    // ---------------- modello DAC5311 ----------------
    reg [15:0] dac_word;
    integer    dac_bits;
    always @(negedge dac_syncn) begin dac_word = 0; dac_bits = 0; end
    always @(negedge dac_sclk) if (!dac_syncn) begin
        dac_word = {dac_word[14:0], dac_sdi};
        dac_bits = dac_bits + 1;
    end

    reg [31:0] r;
    reg [1:0]  resp;
    integer    i;

    initial begin
        $dumpfile("tb_lsdr_base.vcd");
        $dumpvars(0, tb_lsdr_base);

        repeat (10) @(posedge clk);
        rstn = 1;
        repeat (5) @(posedge clk);

        axi_read(12'h000, r); check("ID", r, 32'h4C534452);
        axi_read(12'h001 << 2, r); check("VERSION", r, 32'h0000_0001);

        axi_write(12'h00C, 32'hCAFEBABE, resp); axi_read(12'h00C, r); check("SCRATCH", r, 32'hCAFEBABE);
        wstrb = 4'b0010;
        axi_write(12'h00C, 32'h0000_1200, resp); axi_read(12'h00C, r); check("SCRATCH strb", r, 32'hCAFE12BE);
        wstrb = 4'hF;

        check("AD_CTRL reset", {ad_ctrl_in, ad_sync_in, ad_en_agc, ad_txnrx, ad_enable, ad_resetb}, 0);
        axi_write(12'h020, 32'h0000_0A1F, resp);
        check("AD_CTRL pin", {ad_ctrl_in, ad_sync_in, ad_en_agc, ad_txnrx, ad_enable, ad_resetb}, 9'h15F);

        axi_write(12'h010, 32'h3, resp);   check("LED", led, 2'b11);
        axi_write(12'h014, 32'h5, resp);
        axi_write(12'h018, 32'hF, resp);   check("GPIO out", {gpoe, gpo}, 8'hF5);
        repeat (3) @(posedge clk);
        axi_read(12'h01C, r);              check("GPIO in", r, 32'hA);
        axi_read(12'h024, r);              check("CTRL_OUT", r, 32'hA5);

        // SPI lettura registro 0x037 (product ID): bit15=0 (read), 1 byte, addr 0x037
        axi_write(12'h034, {8'h00, 16'h0037, 8'h00}, resp); check("SPI start resp", resp, 0);
        axi_write(12'h034, {8'h00, 16'h0037, 8'h00}, resp); check("SPI busy -> SLVERR", resp, 2);
        r = 1;
        while (r[0]) axi_read(12'h038, r);
        check("SPI parola inviata", spi_rx_word, 24'h003700);
        check("SPI byte letto", r[15:8], 8'h0A);
        check("SPI CS rilasciato", spi_csn, 1);

        // SPI scrittura: bit15=1, addr 0x3F4, dato 0x5A
        axi_write(12'h034, {8'h00, 16'h83F4, 8'h5A}, resp);
        r = 1;
        while (r[0]) axi_read(12'h038, r);
        check("SPI scrittura", spi_rx_word, 24'h83F45A);

        // DAC VCTCXO
        axi_write(12'h040, 32'h0000_00C3, resp);
        r = 32'h8000_0000;
        while (r[31]) axi_read(12'h040, r);
        check("DAC parola", dac_word, {2'b00, 8'hC3, 6'd0});
        check("DAC bit", dac_bits, 16);
        check("DAC readback", r, 32'h0000_00C3);

        // Frequenzimetro: gate 10000 cicli = 100 us -> 4000 / 1000 attesi (+-1)
        axi_read(12'h05C, r); i = r;
        while (r < i + 2) axi_read(12'h05C, r);
        axi_read(12'h054, r);
        if (r < 3999 || r > 4001) begin $display("FAIL CNT40 %0d", r); errors = errors + 1; end
        else $display("ok   CNT40 = %0d", r);
        axi_read(12'h058, r);
        if (r < 999 || r > 1001) begin $display("FAIL CNT10 %0d", r); errors = errors + 1; end
        else $display("ok   CNT10 = %0d", r);

        // PPS simulato ogni 50 us -> 2000 cicli 40 MHz
        for (i = 0; i < 3; i = i + 1) begin
            pps = 1; #1000; pps = 0; #49000;
        end
        repeat (10) @(posedge clk);
        axi_read(12'h060, r);
        if (r < 1999 || r > 2001) begin $display("FAIL PPS_PERIOD %0d", r); errors = errors + 1; end
        else $display("ok   PPS_PERIOD = %0d", r);
        axi_read(12'h064, r); check("PPS_COUNT", r, 3);
        axi_read(12'h068, r); check("PPS_VALID", r, 1);

        axi_read(12'h0FC, r); check("indirizzo non mappato", r, 32'hDEADBEEF);

        if (errors == 0) $display("\n*** TUTTI I TEST SUPERATI ***");
        else             $display("\n*** %0d ERRORI ***", errors);
        $finish;
    end

    initial begin #5_000_000; $display("TIMEOUT"); $finish; end

endmodule
