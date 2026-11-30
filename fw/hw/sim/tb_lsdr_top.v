// tb_lsdr_top.v — testbench di sistema: AXI-Lite -> bridge -> base/adif, con TX in
// loopback sull'RX (come se l'AD9363 fosse un filo). Verifica ID, DATA_CLK, PRBS,
// tono e memoria di cattura.
`timescale 1ns / 1ps

module tb_lsdr_top;
    reg rx_clk = 0;
    always #2 rx_clk = ~rx_clk;                 // 250 MHz (periodo 4 ns)

    wire        tx_clk_p, tx_clk_n, tx_fr_p, tx_fr_n;
    wire [5:0]  tx_d_p, tx_d_n;
    reg         rx_fr_p_w, rx_fr_n_w;
    reg  [5:0]  rx_d_p_w, rx_d_n_w;

    // ritardo 3 ns: centra il campionamento dell'IDDR nella finestra dati
    // (ritardo di trasporto: l'assign #3 e' inerziale e filtrerebbe i cambi ogni 2 ns)
    always @(tx_fr_p) rx_fr_p_w <= #3 tx_fr_p;
    always @(tx_fr_n) rx_fr_n_w <= #3 tx_fr_n;
    always @(tx_d_p)  rx_d_p_w  <= #3 tx_d_p;
    always @(tx_d_n)  rx_d_n_w  <= #3 tx_d_n;

    wire [14:0] ddr_addr; wire [2:0] ddr_ba; wire [3:0] ddr_dm, ddr_dqsn, ddr_dqsp;
    wire [31:0] ddr_dq; wire [53:0] mio;
    wire ddr_cas, ddr_ckn, ddr_ckp, ddr_cke, ddr_cs, ddr_odt, ddr_ras, ddr_rst, ddr_we;
    wire vrn, vrp, psclk, porb, srstb, scl, sda;
    wire [1:0] led; wire [3:0] gpio;
    wire rb, en, txnrx, agc, sync, enb, spclk, spdi, dcs, dsclk, dsdi;
    wire [3:0] ctrl_in;

    reg clk40 = 0, clk10 = 0;
    always #12.5 clk40 = ~clk40;
    always #50   clk10 = ~clk10;

    lsdr_top dut (
        .DDR_addr(ddr_addr), .DDR_ba(ddr_ba), .DDR_cas_n(ddr_cas), .DDR_ck_n(ddr_ckn),
        .DDR_ck_p(ddr_ckp), .DDR_cke(ddr_cke), .DDR_cs_n(ddr_cs), .DDR_dm(ddr_dm),
        .DDR_dq(ddr_dq), .DDR_dqs_n(ddr_dqsn), .DDR_dqs_p(ddr_dqsp), .DDR_odt(ddr_odt),
        .DDR_ras_n(ddr_ras), .DDR_reset_n(ddr_rst), .DDR_we_n(ddr_we),
        .FIXED_IO_ddr_vrn(vrn), .FIXED_IO_ddr_vrp(vrp), .FIXED_IO_mio(mio),
        .FIXED_IO_ps_clk(psclk), .FIXED_IO_ps_porb(porb), .FIXED_IO_ps_srstb(srstb),
        .exp_scl(scl), .exp_sda(sda),
        .ad_resetb(rb), .ad_enable(en), .ad_txnrx(txnrx), .ad_en_agc(agc),
        .ad_sync_in(sync), .ad_ctrl_in(ctrl_in), .ad_ctrl_out(8'd0),
        .ad_spi_enb(enb), .ad_spi_clk(spclk), .ad_spi_di(spdi), .ad_spi_do(1'b0),
        .clk40_in(clk40), .clk10_in(clk10), .pps_in(1'b0),
        .dac_csn(dcs), .dac_sclk(dsclk), .dac_sdi(dsdi),
        .pl_led(led), .ext_gpio(gpio),
        .rx_clk_in_p(rx_clk), .rx_clk_in_n(~rx_clk),
        .rx_frame_in_p(rx_fr_p_w), .rx_frame_in_n(rx_fr_n_w),
        .rx_data_in_p(rx_d_p_w), .rx_data_in_n(rx_d_n_w),
        .tx_clk_out_p(tx_clk_p), .tx_clk_out_n(tx_clk_n),
        .tx_frame_out_p(tx_fr_p), .tx_frame_out_n(tx_fr_n),
        .tx_data_out_p(tx_d_p), .tx_data_out_n(tx_d_n)
    );

    // ---------------- driver AXI-Lite (via riferimenti gerarchici) ----------------
    `define W dut.i_system
    integer errors = 0;

    task axi_write(input [31:0] a, input [31:0] d);
        begin
            @(posedge `W.sys_clk);
            `W.M_AXI_LSDR_awaddr <= a; `W.M_AXI_LSDR_awvalid <= 1;
            `W.M_AXI_LSDR_wdata  <= d; `W.M_AXI_LSDR_wvalid  <= 1;
            `W.M_AXI_LSDR_bready <= 1;
            fork
                begin : aw wait (`W.M_AXI_LSDR_awready); @(posedge `W.sys_clk); `W.M_AXI_LSDR_awvalid <= 0; end
                begin : ww wait (`W.M_AXI_LSDR_wready);  @(posedge `W.sys_clk); `W.M_AXI_LSDR_wvalid  <= 0; end
            join
            wait (`W.M_AXI_LSDR_bvalid); @(posedge `W.sys_clk);
            `W.M_AXI_LSDR_bready <= 0;
        end
    endtask

    task axi_read(input [31:0] a, output [31:0] d);
        begin
            @(posedge `W.sys_clk);
            `W.M_AXI_LSDR_araddr <= a; `W.M_AXI_LSDR_arvalid <= 1; `W.M_AXI_LSDR_rready <= 1;
            wait (`W.M_AXI_LSDR_arready); @(posedge `W.sys_clk); `W.M_AXI_LSDR_arvalid <= 0;
            wait (`W.M_AXI_LSDR_rvalid); d = `W.M_AXI_LSDR_rdata; @(posedge `W.sys_clk);
            `W.M_AXI_LSDR_rready <= 0;
        end
    endtask

    task check(input [255:0] name, input [31:0] got, input [31:0] exp);
        begin
            if (got !== exp) begin
                $display("FAIL %0s: got %h expected %h", name, got, exp);
                errors = errors + 1;
            end else
                $display("ok   %0s = %h", name, got);
        end
    endtask

    localparam A_BASE = 32'h0000_0000, A_ADIF = 32'h0000_1000, A_CAP = 32'h0002_0000,
               A_DSP = 32'h0000_2000, A_DCAP = 32'h0001_0000;
    localparam DSP_INC = 32'h0400_0000;
    integer si_d, sq_d, sdc_i, sdc_q, dsp_ok;
    reg signed [63:0] mag2, fmax, fsum;
    integer fbin, tval;
    real texp;

    reg [31:0] r, r2;
    integer n, nz, same;
    reg signed [15:0] si, sq;

    initial begin
        #200 `W.sys_rstn = 1;
        #500;

        axi_read(A_BASE + 32'h000, r);  check("base ID", r, 32'h4C534452);
        axi_write(A_BASE + 32'h00C, 32'hA5A5_1234);
        axi_read(A_BASE + 32'h00C, r);  check("scratch", r, 32'hA5A5_1234);
        axi_read(A_ADIF + 32'h000, r);  check("adif ID", r, 32'h41444946);
        axi_read(32'h0000_7000, r);     check("unmapped", r, 32'hDEADBEEF);

        // ---- mappa dei blocchi (passo 6) ----
        axi_read(A_BASE + 32'h0F0, r);  check("DIR_COUNT", r, 11);
        axi_read(A_BASE + 32'h100 + 16*4 + 12, r);  check("DIR[4] etichetta", r, 32'h46465430);   // "FFT0"
        axi_read(A_BASE + 32'h100 + 16*4, r);       check("DIR[4] offset", r, 32'h4000);
        axi_read(A_BASE + 32'h100 + 16*8 + 4, r);   check("DIR[8] dimensione", r, 32'h10000);
        axi_read(A_BASE + 32'h100 + 16*9 + 8, r);   check("DIR[9] tipo", r, 2);
        axi_read(A_BASE + 32'h100 + 16*10 + 12, r); check("DIR[10] etichetta", r, 32'h54584430);   // "TXD0"
        axi_read(A_BASE + 32'h100 + 16*11, r);      check("DIR[11] assente", r, 32'hDEADBEEF);
        axi_read(32'h0000_6000, r);    check("TX ID", r, 32'h54584430);
        axi_read(A_BASE + 32'hFF8, r);  check("base VERSION", r, 32'h00000004);
        axi_read(A_ADIF + 32'hFF8, r);  check("ADIF VERSION", r, 3);
        axi_read(A_ADIF + 32'hFFC, r);  check("ADIF CAPS", r, 32'h00010C7F);
        axi_read(A_DSP + 32'hFF8, r);   check("DSP VERSION", r, 3);
        axi_read(A_DSP + 32'h1FF8, r);  check("RTR VERSION", r, 2);
        axi_read(A_DSP + 32'h2FF8, r);  check("FFT VERSION", r, 3);
        axi_read(A_DSP + 32'h3FF8, r);  check("STR VERSION", r, 2);
        axi_read(A_DSP + 32'h3FFC, r);  check("STR CAPS", r, 32'h001CA677);

        // DATA_CLK 250 MHz -> 250000 kHz (misura 1 ms: attesa 1.2 ms)
        #1_200_000;
        axi_read(A_ADIF + 32'h010, r);
        $display("DCLK_KHZ = %0d", r);
        if (r < 249000 || r > 251000) begin $display("FAIL DCLK_KHZ"); errors = errors + 1; end

        // ---- PRBS 2R2T ----
        axi_write(A_ADIF + 32'h004, 32'h0000_0020);   // src = 2
        #5000;
        axi_write(A_ADIF + 32'h00C, 32'h1);           // clear
        #50_000;
        axi_read(A_ADIF + 32'h008, r);
        $display("STATUS PRBS = %h", r);
        check("PRBS flag err", r & 32'h30, 0);
        check("frame err", r & 32'h2, 0);
        axi_read(A_ADIF + 32'h014, r);  check("PN1 cnt", r, 0);
        axi_read(A_ADIF + 32'h018, r);  check("PN2 cnt", r, 0);

        // ---- PRBS 1R1T ----
        axi_write(A_ADIF + 32'h004, 32'h0000_0021);
        #5000;
        axi_write(A_ADIF + 32'h00C, 32'h1);
        #50_000;
        axi_read(A_ADIF + 32'h008, r);
        $display("STATUS PRBS 1R1T = %h", r);
        check("PRBS 1R1T err", r & 32'h32, 0);

        // ---- tono 1R1T (catena a un canale, modo di lavoro) + cattura ----
        axi_write(A_ADIF + 32'h004, 32'h0000_0011);   // src = 1, 1R1T
        axi_write(A_ADIF + 32'h020, 32'h0400_0000);   // fs/64 per campione
        axi_write(A_ADIF + 32'h024, 32'd1500);
        axi_write(A_ADIF + 32'h034, 32'd128);
        #5000;
        axi_write(A_ADIF + 32'h030, 32'h1);
        #20_000;
        axi_read(A_ADIF + 32'h038, r);  check("cap done", r, 0);
        nz = 0; same = 0;
        for (n = 0; n < 128; n = n + 1) begin
            axi_read(A_CAP + 8*n, r);
            si = r[31:16]; sq = r[15:0];
            if (si != 0 || sq != 0) nz = nz + 1;
            if (n < 8 || n == 16 || n == 32 || n == 64)
                $display("cap[%0d] I=%0d Q=%0d", n, si, sq);
            // il tono ha periodo 64 campioni: n e n+64 uguali
            if (n >= 64) begin
                axi_read(A_CAP + 8*(n-64), r2);
                if (r2 === r) same = same + 1;
            end
        end
        $display("campioni non nulli: %0d/128, ripetizioni a 64: %0d/64", nz, same);
        if (nz < 100) begin $display("FAIL tono assente"); errors = errors + 1; end
        if (same < 60) begin $display("FAIL periodicita tono"); errors = errors + 1; end

        // ---- catena DSP: il tono TX (fs/64) viene portato in continua dall'NCO ----
        axi_read(A_DSP + 32'h000, r);  check("dsp ID", r, 32'h44535030);
        axi_write(A_DSP + 32'h00C, 32'h1);            // abilita, semibanda spento, CH1
        axi_write(A_DSP + 32'h020, DSP_INC);          // NCO = fs/64
        axi_write(A_DSP + 32'h028, 32'd3);            // R = 4
        axi_write(A_DSP + 32'h02C, 32'd10);           // sh
        axi_write(A_DSP + 32'h030, 32'd131072);       // C
        axi_write(A_DSP + 32'h044, 32'd16);           // 16 campioni
        axi_read(A_DSP + 32'h1000, r); check("router ID", r, 32'h52545230);
        axi_write(A_DSP + 32'h1040, 32'd6);           // router: cattura <- uscita finale
        axi_write(A_DSP + 32'h010, 32'h1);            // APPLY
        #5000;
        axi_read(A_DSP + 32'h014, r);  $display("DSP status = %h", r);
        check("dsp in funzione", r & 32'h3, 32'h1);
        axi_write(A_DSP + 32'h040, 32'h1);            // avvia cattura
        #30_000;
        axi_read(A_DSP + 32'h04C, r);  check("dsp cap done", r, 0);
        dsp_ok = 0;
        for (n = 0; n < 16; n = n + 1) begin
            axi_read(A_DCAP + 8*n, r);      si_d = $signed(r);
            axi_read(A_DCAP + 8*n + 4, r2); sq_d = $signed(r2);
            $display("dsp cap[%0d] I=%0d Q=%0d", n, si_d, sq_d);
            mag2 = si_d; mag2 = mag2 * mag2 + $signed(sq_d) * $signed(sq_d);
            if (n >= 8) begin
                if (n == 8) begin sdc_i = si_d; sdc_q = sq_d; end
                // continua: ampiezza 1500*2048 = 3.07e6, campioni costanti
                if ((si_d - sdc_i) < 20000 && (sdc_i - si_d) < 20000 && (sq_d - sdc_q) < 20000 && (sdc_q - sq_d) < 20000
                    && (mag2 > 64'sd8_800_000_000_000) && (mag2 < 64'sd10_400_000_000_000))
                    dsp_ok = dsp_ok + 1;
            end
        end
        $display("DSP campioni in continua con ampiezza attesa: %0d/8", dsp_ok);
        if (dsp_ok < 8) begin $display("FAIL catena DSP"); errors = errors + 1; end

        // ---- FFT (destinazione 1 del router): RX CH1 grezzo, N = 64, il tono fs/64 cade nel bin 1 ----
        axi_read(A_DSP + 32'h2000, r); check("FFT ID", r, 32'h46465430);
        axi_write(A_DSP + 32'h1044, 32'd1);           // router: FFT <- RX CH1 grezzo
        axi_write(A_DSP + 32'h2018, 32'd6);           // log2 N
        axi_write(A_DSP + 32'h201C, 32'd0);           // scala
        axi_write(A_DSP + 32'h200C, 32'h1);           // abilita, rettangolare
        axi_write(A_DSP + 32'h2010, 32'h1);           // APPLY
        r = 2; n = 0;
        while (r[1] && n < 100) begin axi_read(A_DSP + 32'h2014, r); n = n + 1; end
        r = 0; n = 0;
        while (r < 2 && n < 400) begin #2_000; axi_read(A_DSP + 32'h2020, r); n = n + 1; end
        $display("FFT blocchi = %0d", r);
        axi_write(A_DSP + 32'h200C, 32'h21);          // HOLD
        r = 0; while (!r[3]) axi_read(A_DSP + 32'h2014, r);
        fbin = -1; fmax = 0; fsum = 0;
        for (n = 0; n < 64; n = n + 1) begin
            axi_read(32'h0004_0000 + 8*n, r); axi_read(32'h0004_0000 + 8*n + 4, r2);
            mag2 = $signed(r); mag2 = mag2 * mag2 + $signed(r2) * $signed(r2);
            if (mag2 > fmax) begin fmax = mag2; fbin = n; end
            fsum = fsum + mag2;
        end
        // traccia (live): dB del bin di picco, 1/256 dB, parola = {bin dispari, bin pari}
        axi_read(32'h0005_0000 + 4 * (fbin / 2), r);
        tval = (fbin % 2) ? r[31:16] : r[15:0];
        texp = 2560.0 * $log10(1.0 * fmax);
        $display("traccia: bin %0d = %0d (atteso %0.1f) = %0.3f dB", fbin, tval, texp, tval / 256.0);
        if (tval < texp - 1.0 || tval > texp + 1.0) begin
            $display("FAIL traccia"); errors = errors + 1;
        end else $display("ok   traccia FFT in dB");
        axi_write(A_DSP + 32'h200C, 32'h1);
        // |X| atteso = 1500 * 2048 * 64 = 196608000 (|X|^2 = 3.87e16)
        $display("FFT picco nel bin %0d, |X|^2 = %0d, resto %0d", fbin, fmax, fsum - fmax);
        if (!((fbin == 1 || fbin == 63) && fmax > 64'sd36_000_000_000_000_000 && fmax < 64'sd41_000_000_000_000_000
              && (fsum - fmax) < (fmax >>> 20))) begin
            $display("FAIL FFT"); errors = errors + 1;
        end else $display("ok   FFT: tono nel bin atteso con l'ampiezza attesa");

        // ---- streaming: RX CH1 grezzo -> I/Q 16 bit (scorrimento 11 = valori a 12 bit) -> DDR ----
        axi_read(A_DSP + 32'h3000, r); check("STREAM ID", r, 32'h53545230);
        axi_write(A_DSP + 32'h1048, 32'd1);           // router: streaming <- RX CH1 grezzo
        axi_write(A_DSP + 32'h3014, 32'h3E000000);    // RING_BASE
        axi_write(A_DSP + 32'h3018, 32'd15);          // 32 KB
        axi_write(A_DSP + 32'h3008, 32'h1 | (32'd1 << 2) | (32'd11 << 4) | (32'd6 << 12));
        axi_write(A_DSP + 32'h300C, 32'd3);           // APPLY + azzeramento
        r = 1; n = 0;
        while ((r & 32'h9) != 0 && n < 100) begin axi_read(A_DSP + 32'h3024, r); n = n + 1; end
        axi_write(A_DSP + 32'h3020, 32'd0);           // RP
        r = 0; n = 0;
        while (r < 32'd1088 && n < 400) begin #2_000; axi_read(A_DSP + 32'h301C, r); n = n + 1; end
        $display("streaming: WP = %0d byte, intestazione %h %h", r, `W.ddr[0], `W.ddr[3]);
        begin : stchk
            integer k2, smax, sok;
            reg signed [15:0] si;
            smax = 0; sok = 1;
            for (k2 = 0; k2 < 128; k2 = k2 + 1) begin
                si = `W.ddr[4 + k2 / 2] >> (32 * (k2 % 2));
                if (si > smax) smax = si;
                if (si > 1500 || si < -1500) sok = 0;
            end
            if (r >= 32'd544 && `W.ddr[0][15:0] == 16'h534C && `W.ddr[0][23:16] == 8'd1 && `W.ddr[0][63:32] == 32'd544
                && `W.ddr[3][63:32] == 32'd128 && sok && smax >= 1400)
                $display("ok   streaming: pacchetto I/Q in DDR, I max %0d (tono 1500)", smax);
            else begin $display("FAIL streaming (I max %0d)", smax); errors = errors + 1; end
        end
        axi_write(A_DSP + 32'h3008, 32'h0);
        axi_write(A_DSP + 32'h300C, 32'd1);

        // ---- TX: DUC (costante, R = 1, passante) -> ADIF sorgente 4 -> loopback LVDS -> cattura ADIF ----
        axi_write(32'h0000_6034, 32'h4000_E000);      // I = 16384, Q = -8192 -> 12 bit: 1024, -512
        axi_write(32'h0000_6028, 32'd0);              // R = 1
        axi_write(32'h0000_602C, 32'd0);
        axi_write(32'h0000_6030, 32'd131072);
        axi_write(32'h0000_6020, 32'd0);              // NCO fermo
        axi_write(32'h0000_600C, 32'h0000_0001);      // abilita, semibanda spenta, sorgente costante
        axi_write(32'h0000_6010, 32'h1);
        #5000;
        axi_read(32'h0000_6014, r);  $display("TX status = %h", r);
        check("TX in funzione", r & 32'h3F, 32'h1);
        axi_write(A_ADIF + 32'h004, 32'h0000_0041);   // sorgente 4 (DUC), 1R1T
        axi_write(A_ADIF + 32'h034, 32'd64);
        #5000;
        axi_write(A_ADIF + 32'h030, 32'h1);
        #20_000;
        nz = 0;
        for (n = 0; n < 64; n = n + 1) begin
            axi_read(A_CAP + 8*n, r);
            si = r[31:16]; sq = r[15:0];
            if (si == 16'sd1024 && sq == -16'sd512) nz = nz + 1;
        end
        $display("TX DUC -> RX: campioni (1024, -512): %0d/64", nz);
        if (nz != 64) begin $display("FAIL TX DUC"); errors = errors + 1; end
        axi_read(32'h0000_6018, r);  $display("TX svuotamenti dall'APPLY = %0d", r);
        check("TX svuotamenti", r, 0);
        axi_write(A_ADIF + 32'h004, 32'h0000_0001);

        if (errors == 0) $display("\n*** TUTTI I TEST OK ***");
        else             $display("\n*** %0d ERRORI ***", errors);
        $finish;
    end

    initial begin #6_000_000 $display("TIMEOUT"); $finish; end
endmodule
