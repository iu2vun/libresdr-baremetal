// lsdr_top.v
// Top-level LibreSDR.
// Block design PS7 (system_wrapper) -> AXI-Lite GP0 -> lsdr_axil_bridge -> bus registri:
//   0x43C0_0000 + 0x00000  lsdr_base  (registri base, SPI, DAC, frequenzimetro)
//   0x43C0_0000 + 0x01000  lsdr_adif  (interfaccia dati LVDS AD9363)
//   0x43C0_0000 + 0x02000  lsdr_dsp   (registri catena DSP)
//   0x43C0_0000 + 0x03000  lsdr_dsp   (router dei punti di prelievo)
//   0x43C0_0000 + 0x05000  lsdr_dsp   (registri streaming)
//   0x43C0_0000 + 0x06000  lsdr_tx    (TX: sorgenti e DUC)
//   0x43C0_0000 + 0x10000  lsdr_dsp   (memoria di cattura DSP, 64 KB)
//   0x43C0_0000 + 0x20000  lsdr_adif  (memoria di cattura RX, 128 KB)
// Finestra AXI 512 KB (bus a 19 bit).
// Streaming: lsdr_stream scrive i pacchetti in DDR tramite S_AXI_HP0 (AXI3 64 bit, sys_clk); lsdr_txdma (dentro lsdr_tx)
// legge il buffer TX dalla stessa porta (canali AR/R).
// PL 0.5: catena RX = CIC -> FIR 127 prese -> semibanda; NCO, mixer, FFT, IFFT e tracce passati al PC.

`timescale 1ns / 1ps

`ifndef LSDR_BUILD_TS
`define LSDR_BUILD_TS 32'd0
`endif

module lsdr_top (
    // PS7: DDR e MIO fissi
    inout  wire [14:0] DDR_addr,
    inout  wire [2:0]  DDR_ba,
    inout  wire        DDR_cas_n,
    inout  wire        DDR_ck_n,
    inout  wire        DDR_ck_p,
    inout  wire        DDR_cke,
    inout  wire        DDR_cs_n,
    inout  wire [3:0]  DDR_dm,
    inout  wire [31:0] DDR_dq,
    inout  wire [3:0]  DDR_dqs_n,
    inout  wire [3:0]  DDR_dqs_p,
    inout  wire        DDR_odt,
    inout  wire        DDR_ras_n,
    inout  wire        DDR_reset_n,
    inout  wire        DDR_we_n,
    inout  wire        FIXED_IO_ddr_vrn,
    inout  wire        FIXED_IO_ddr_vrp,
    inout  wire [53:0] FIXED_IO_mio,
    inout  wire        FIXED_IO_ps_clk,
    inout  wire        FIXED_IO_ps_porb,
    inout  wire        FIXED_IO_ps_srstb,

    // I2C EXP (AD7291 U29/U30, AT24C02) -> PS I2C0 via EMIO
    inout  wire        exp_scl,
    inout  wire        exp_sda,

    // AD9363 controllo
    output wire        ad_resetb,
    output wire        ad_enable,
    output wire        ad_txnrx,
    output wire        ad_en_agc,
    output wire        ad_sync_in,
    output wire [3:0]  ad_ctrl_in,
    input  wire [7:0]  ad_ctrl_out,

    // AD9363 SPI
    output wire        ad_spi_enb,
    output wire        ad_spi_clk,
    output wire        ad_spi_di,
    input  wire        ad_spi_do,

    // Clock e riferimenti
    input  wire        clk40_in,
    input  wire        clk10_in,
    input  wire        pps_in,

    // DAC5311 VCTCXO
    output wire        dac_csn,
    output wire        dac_sclk,
    output wire        dac_sdi,

    // LED e GPIO esterni
    output wire [1:0]  pl_led,
    inout  wire [3:0]  ext_gpio,

    // AD9363 interfaccia dati LVDS
    input  wire        rx_clk_in_p,
    input  wire        rx_clk_in_n,
    input  wire        rx_frame_in_p,
    input  wire        rx_frame_in_n,
    input  wire [5:0]  rx_data_in_p,
    input  wire [5:0]  rx_data_in_n,
    output wire        tx_clk_out_p,
    output wire        tx_clk_out_n,
    output wire        tx_frame_out_p,
    output wire        tx_frame_out_n,
    output wire [5:0]  tx_data_out_p,
    output wire [5:0]  tx_data_out_n
);

    // ------------------------------------------------------------------
    // Block design
    // ------------------------------------------------------------------
    wire        sys_clk;
    wire [31:0] dma_awaddr;
    wire [3:0]  dma_awlen;
    wire        dma_awvalid, dma_awready, dma_wlast, dma_wvalid, dma_wready, dma_bvalid, dma_bready;
    wire [63:0] dma_wdata;
    wire [1:0]  dma_bresp;
    wire [31:0] dma_araddr;
    wire        dma_arvalid, dma_arready, dma_rlast, dma_rvalid;
    wire [63:0] dma_rdata;
    wire [1:0]  dma_rresp;
    wire        sys_rstn;

    wire [31:0] axi_araddr,  axi_awaddr,  axi_rdata,  axi_wdata;
    wire [2:0]  axi_arprot,  axi_awprot;
    wire [1:0]  axi_bresp,   axi_rresp;
    wire [3:0]  axi_wstrb;
    wire        axi_arready, axi_arvalid, axi_awready, axi_awvalid;
    wire        axi_bready,  axi_bvalid,  axi_rready,  axi_rvalid;
    wire        axi_wready,  axi_wvalid;

    system_wrapper i_system (
        .DDR_addr            (DDR_addr),
        .DDR_ba              (DDR_ba),
        .DDR_cas_n           (DDR_cas_n),
        .DDR_ck_n            (DDR_ck_n),
        .DDR_ck_p            (DDR_ck_p),
        .DDR_cke             (DDR_cke),
        .DDR_cs_n            (DDR_cs_n),
        .DDR_dm              (DDR_dm),
        .DDR_dq              (DDR_dq),
        .DDR_dqs_n           (DDR_dqs_n),
        .DDR_dqs_p           (DDR_dqs_p),
        .DDR_odt             (DDR_odt),
        .DDR_ras_n           (DDR_ras_n),
        .DDR_reset_n         (DDR_reset_n),
        .DDR_we_n            (DDR_we_n),
        .FIXED_IO_ddr_vrn    (FIXED_IO_ddr_vrn),
        .FIXED_IO_ddr_vrp    (FIXED_IO_ddr_vrp),
        .FIXED_IO_mio        (FIXED_IO_mio),
        .FIXED_IO_ps_clk     (FIXED_IO_ps_clk),
        .FIXED_IO_ps_porb    (FIXED_IO_ps_porb),
        .FIXED_IO_ps_srstb   (FIXED_IO_ps_srstb),

        .IIC_EXP_scl_io      (exp_scl),
        .IIC_EXP_sda_io      (exp_sda),

        .sys_clk             (sys_clk),
        .sys_rstn            (sys_rstn),

        .M_AXI_LSDR_araddr   (axi_araddr),
        .M_AXI_LSDR_arprot   (axi_arprot),
        .M_AXI_LSDR_arready  (axi_arready),
        .M_AXI_LSDR_arvalid  (axi_arvalid),
        .M_AXI_LSDR_awaddr   (axi_awaddr),
        .M_AXI_LSDR_awprot   (axi_awprot),
        .M_AXI_LSDR_awready  (axi_awready),
        .M_AXI_LSDR_awvalid  (axi_awvalid),
        .M_AXI_LSDR_bready   (axi_bready),
        .M_AXI_LSDR_bresp    (axi_bresp),
        .M_AXI_LSDR_bvalid   (axi_bvalid),
        .M_AXI_LSDR_rdata    (axi_rdata),
        .M_AXI_LSDR_rready   (axi_rready),
        .M_AXI_LSDR_rresp    (axi_rresp),
        .M_AXI_LSDR_rvalid   (axi_rvalid),
        .M_AXI_LSDR_wdata    (axi_wdata),
        .M_AXI_LSDR_wready   (axi_wready),
        .M_AXI_LSDR_wstrb    (axi_wstrb),
        .M_AXI_LSDR_wvalid   (axi_wvalid),
        // streaming -> DDR (S_AXI_HP0, AXI3 64 bit): sola scrittura
        .S_AXI_DMA_awaddr    (dma_awaddr),
        .S_AXI_DMA_awlen     (dma_awlen),
        .S_AXI_DMA_awsize    (3'd3),
        .S_AXI_DMA_awburst   (2'b01),
        .S_AXI_DMA_awlock    (2'b00),
        .S_AXI_DMA_awcache   (4'b0011),
        .S_AXI_DMA_awprot    (3'b000),
        .S_AXI_DMA_awqos     (4'd0),
        .S_AXI_DMA_awid      (6'd0),
        .S_AXI_DMA_awvalid   (dma_awvalid),
        .S_AXI_DMA_awready   (dma_awready),
        .S_AXI_DMA_wdata     (dma_wdata),
        .S_AXI_DMA_wstrb     (8'hFF),
        .S_AXI_DMA_wlast     (dma_wlast),
        .S_AXI_DMA_wid       (6'd0),
        .S_AXI_DMA_wvalid    (dma_wvalid),
        .S_AXI_DMA_wready    (dma_wready),
        .S_AXI_DMA_bid       (),
        .S_AXI_DMA_bresp     (dma_bresp),
        .S_AXI_DMA_bvalid    (dma_bvalid),
        .S_AXI_DMA_bready    (dma_bready),
        .S_AXI_DMA_araddr    (dma_araddr),
        .S_AXI_DMA_arlen     (4'd15),
        .S_AXI_DMA_arsize    (3'd3),
        .S_AXI_DMA_arburst   (2'b01),
        .S_AXI_DMA_arlock    (2'b00),
        .S_AXI_DMA_arcache   (4'b0011),
        .S_AXI_DMA_arprot    (3'b000),
        .S_AXI_DMA_arqos     (4'd0),
        .S_AXI_DMA_arid      (6'd0),
        .S_AXI_DMA_arvalid   (dma_arvalid),
        .S_AXI_DMA_arready   (dma_arready),
        .S_AXI_DMA_rdata     (dma_rdata),
        .S_AXI_DMA_rid       (),
        .S_AXI_DMA_rlast     (dma_rlast),
        .S_AXI_DMA_rresp     (dma_rresp),
        .S_AXI_DMA_rvalid    (dma_rvalid),
        .S_AXI_DMA_rready    (1'b1)
    );

    // ------------------------------------------------------------------
    // Clock esterni
    // ------------------------------------------------------------------
    wire clk40, clk10;

    BUFG i_bufg_40 (.I(clk40_in), .O(clk40));
    BUFG i_bufg_10 (.I(clk10_in), .O(clk10));

    // ------------------------------------------------------------------
    // EXT_GPIO tri-state
    // ------------------------------------------------------------------
    wire [3:0] gpio_o, gpio_oe, gpio_i;

    genvar k;
    generate
        for (k = 0; k < 4; k = k + 1) begin : g_gpio
            IOBUF i_iobuf (
                .IO (ext_gpio[k]),
                .I  (gpio_o[k]),
                .T  (~gpio_oe[k]),
                .O  (gpio_i[k])
            );
        end
    endgenerate

    // ------------------------------------------------------------------
    // AXI-Lite -> bus registri
    // ------------------------------------------------------------------
    wire [18:0] bus_addr;
    wire [31:0] bus_wdata;
    wire [3:0]  bus_wstrb;
    wire        bus_wr, bus_rd;
    wire        bus_ack;
    wire [31:0] bus_rdata;
    wire        bus_err;

    lsdr_axil_bridge #(.AW(19)) i_bridge (
        .clk           (sys_clk),
        .rstn          (sys_rstn),
        .s_axi_awaddr  (axi_awaddr[18:0]),
        .s_axi_awvalid (axi_awvalid),
        .s_axi_awready (axi_awready),
        .s_axi_wdata   (axi_wdata),
        .s_axi_wstrb   (axi_wstrb),
        .s_axi_wvalid  (axi_wvalid),
        .s_axi_wready  (axi_wready),
        .s_axi_bresp   (axi_bresp),
        .s_axi_bvalid  (axi_bvalid),
        .s_axi_bready  (axi_bready),
        .s_axi_araddr  (axi_araddr[18:0]),
        .s_axi_arvalid (axi_arvalid),
        .s_axi_arready (axi_arready),
        .s_axi_rdata   (axi_rdata),
        .s_axi_rresp   (axi_rresp),
        .s_axi_rvalid  (axi_rvalid),
        .s_axi_rready  (axi_rready),
        .bus_addr      (bus_addr),
        .bus_wdata     (bus_wdata),
        .bus_wstrb     (bus_wstrb),
        .bus_wr        (bus_wr),
        .bus_rd        (bus_rd),
        .bus_ack       (bus_ack),
        .bus_rdata     (bus_rdata),
        .bus_err       (bus_err)
    );

    // decodifica pagine
    wire sel_base = (bus_addr[18:12] == 7'h00);
    wire sel_adif = (bus_addr[18:12] == 7'h01) | (bus_addr[18:17] == 2'b01);
    // PL 0.5: le pagine 0x04000 (FFT), 0x40000 e 0x50000 (uscita FFT e tracce) non esistono piu' (DEADBEEF)
    wire sel_dsp  = (bus_addr[18:12] == 7'h02) | (bus_addr[18:12] == 7'h03) | (bus_addr[18:12] == 7'h05) |
                    (bus_addr[18:16] == 3'b001);
    wire sel_tx   = (bus_addr[18:12] == 7'h06);
    wire sel_none = ~(sel_base | sel_adif | sel_dsp | sel_tx);

    wire        base_ack, adif_ack, dsp_ack, tx_ack, base_err;
    wire [31:0] base_rdata, adif_rdata, dsp_rdata, tx_rdata;
    reg         none_ack;

    always @(posedge sys_clk)
        none_ack <= sel_none & (bus_wr | bus_rd);

    assign bus_ack   = base_ack | adif_ack | dsp_ack | tx_ack | none_ack;
    assign bus_err   = base_ack & base_err;
    assign bus_rdata = base_ack ? base_rdata :
                       adif_ack ? adif_rdata :
                       dsp_ack  ? dsp_rdata  :
                       tx_ack   ? tx_rdata   : 32'hDEAD_BEEF;

    // ------------------------------------------------------------------
    // Blocco registri base
    // ------------------------------------------------------------------
    // Mappa dei blocchi (passo 6): voce = {etichetta, tipo (1 registri, 2 memoria), dimensione, offset}.
    // Le pagine di registri hanno ID a 0x000, VERSION a 0xFF8, CAPS a 0xFFC.
    localparam integer DIR_N = 8;
    localparam [16*128-1:0] DIR = {
        {8{128'd0}},
        {"TXD0", 32'd1, 32'h0000_1000, 32'h0000_6000},   // TX: sorgenti e DUC
        {"CAPA", 32'd2, 32'h0000_8000, 32'h0002_0000},   // cattura ADIF (RX grezzo, CH1)
        {"CAPD", 32'd2, 32'h0001_0000, 32'h0001_0000},   // cattura del router
        {"STR0", 32'd1, 32'h0000_1000, 32'h0000_5000},   // streaming verso la DDR
        {"RTR0", 32'd1, 32'h0000_1000, 32'h0000_3000},   // router dei punti di prelievo
        {"DSP0", 32'd1, 32'h0000_1000, 32'h0000_2000},   // CIC, FIR 127 prese, semibanda e cattura
        {"ADIF", 32'd1, 32'h0000_1000, 32'h0000_1000},   // interfaccia LVDS AD9363 e sorgenti TX di prova
        {"LSDR", 32'd1, 32'h0000_1000, 32'h0000_0000}    // registri base e mappa
    };

    lsdr_base #(
        .DIR_N     (DIR_N),
        .DIR       (DIR),
        .VER_MAJOR (16'd0),
        .VER_MINOR (16'd5),
        .BUILD_TS  (`LSDR_BUILD_TS)
    ) i_base (
        .clk         (sys_clk),
        .rstn        (sys_rstn),
        .bus_addr    (bus_addr[11:0]),
        .bus_wdata   (bus_wdata),
        .bus_wstrb   (bus_wstrb),
        .bus_wr      (bus_wr & sel_base),
        .bus_rd      (bus_rd & sel_base),
        .bus_ack     (base_ack),
        .bus_rdata   (base_rdata),
        .bus_err     (base_err),

        .pl_led      (pl_led),
        .gpio_o      (gpio_o),
        .gpio_oe     (gpio_oe),
        .gpio_i      (gpio_i),

        .ad_resetb   (ad_resetb),
        .ad_enable   (ad_enable),
        .ad_txnrx    (ad_txnrx),
        .ad_en_agc   (ad_en_agc),
        .ad_sync_in  (ad_sync_in),
        .ad_ctrl_in  (ad_ctrl_in),
        .ad_ctrl_out (ad_ctrl_out),

        .ad_spi_csn  (ad_spi_enb),
        .ad_spi_sclk (ad_spi_clk),
        .ad_spi_mosi (ad_spi_di),
        .ad_spi_miso (ad_spi_do),

        .dac_syncn   (dac_csn),
        .dac_sclk    (dac_sclk),
        .dac_sdi     (dac_sdi),

        .clk40       (clk40),
        .clk10       (clk10),
        .pps_in      (pps_in)
    );

    // ------------------------------------------------------------------
    // Interfaccia dati AD9363
    // ------------------------------------------------------------------
    wire        l_clk;
    wire        rx_valid;
    wire [11:0] rx1_i, rx1_q, rx2_i, rx2_q;
    wire [11:0] duc_i, duc_q;
    wire        duc_req;

    lsdr_adif i_adif (
        .clk            (sys_clk),
        .rstn           (sys_rstn),
        .bus_addr       (bus_addr[17:0]),
        .bus_wdata      (bus_wdata),
        .bus_wr         (bus_wr & sel_adif),
        .bus_rd         (bus_rd & sel_adif),
        .bus_ack        (adif_ack),
        .bus_rdata      (adif_rdata),
        .rx_clk_in_p    (rx_clk_in_p),
        .rx_clk_in_n    (rx_clk_in_n),
        .rx_frame_in_p  (rx_frame_in_p),
        .rx_frame_in_n  (rx_frame_in_n),
        .rx_data_in_p   (rx_data_in_p),
        .rx_data_in_n   (rx_data_in_n),
        .tx_clk_out_p   (tx_clk_out_p),
        .tx_clk_out_n   (tx_clk_out_n),
        .tx_frame_out_p (tx_frame_out_p),
        .tx_frame_out_n (tx_frame_out_n),
        .tx_data_out_p  (tx_data_out_p),
        .tx_data_out_n  (tx_data_out_n),
        .l_clk          (l_clk),
        .rx_valid       (rx_valid),
        .rx1_i          (rx1_i),
        .rx1_q          (rx1_q),
        .rx2_i          (rx2_i),
        .rx2_q          (rx2_q),
        .duc_i          (duc_i),
        .duc_q          (duc_q),
        .duc_req        (duc_req)
    );

    // ------------------------------------------------------------------
    // TX: sorgenti e DUC (pagina 0x06000), verso la sorgente 4 dell'ADIF
    // ------------------------------------------------------------------
    lsdr_tx i_tx (
        .clk       (sys_clk),
        .rstn      (sys_rstn),
        .bus_addr  (bus_addr),
        .bus_wdata (bus_wdata),
        .bus_wr    (bus_wr & sel_tx),
        .bus_rd    (bus_rd & sel_tx),
        .bus_ack   (tx_ack),
        .bus_rdata (tx_rdata),
        .l_clk     (l_clk),
        .req       (duc_req),
        .tx_i      (duc_i),
        .tx_q      (duc_q),
        .m_araddr  (dma_araddr),
        .m_arvalid (dma_arvalid),
        .m_arready (dma_arready),
        .m_rdata   (dma_rdata),
        .m_rlast   (dma_rlast),
        .m_rresp   (dma_rresp),
        .m_rvalid  (dma_rvalid)
    );

    // ------------------------------------------------------------------
    // Catena DSP (registri, CIC/FIR/semibanda, router, cattura, streaming)
    // ------------------------------------------------------------------
    lsdr_dsp i_dsp (
        .clk       (sys_clk),
        .rstn      (sys_rstn),
        .bus_addr  (bus_addr),
        .bus_wdata (bus_wdata),
        .bus_wr    (bus_wr & sel_dsp),
        .bus_rd    (bus_rd & sel_dsp),
        .bus_ack   (dsp_ack),
        .bus_rdata (dsp_rdata),
        .l_clk     (l_clk),
        .rx_valid  (rx_valid),
        .rx1_i     (rx1_i),
        .rx1_q     (rx1_q),
        .rx2_i     (rx2_i),
        .rx2_q     (rx2_q),
        .m_awaddr  (dma_awaddr),
        .m_awlen   (dma_awlen),
        .m_awvalid (dma_awvalid),
        .m_awready (dma_awready),
        .m_wdata   (dma_wdata),
        .m_wlast   (dma_wlast),
        .m_wvalid  (dma_wvalid),
        .m_wready  (dma_wready),
        .m_bresp   (dma_bresp),
        .m_bvalid  (dma_bvalid),
        .m_bready  (dma_bready)
    );

endmodule
