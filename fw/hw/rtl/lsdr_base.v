// lsdr_base.v
// Blocco registri base LibreSDR (slave del bus registri, pagina 0x00000, 4 KB).
// Gestisce: identificazione, LED, EXT_GPIO, pin di controllo AD9363, SPI AD9363,
// DAC del VCTCXO, contatori di frequenza 40 MHz / 10 MHz / PPS.
//
// Mappa registri (offset):
//   0x000 ID           RO  0x4C534452 ("LSDR")
//   0x004 VERSION      RO  [31:16] major, [15:0] minor
//   0x008 BUILD        RO  timestamp di build (generic)
//   0x00C SCRATCH      RW
//   0x010 LED          RW  [1:0] PL_LED1..0
//   0x014 GPIO_OUT     RW  [3:0] valore uscita EXT_GPIO
//   0x018 GPIO_OE      RW  [3:0] 1 = uscita
//   0x01C GPIO_IN      RO  [3:0] livello pin EXT_GPIO
//   0x020 AD_CTRL      RW  [0] RESETB  [1] ENABLE  [2] TXNRX  [3] EN_AGC
//                          [4] SYNC_IN [11:8] CTRL_IN[3:0]
//   0x024 AD_CTRL_OUT  RO  [7:0] CTRL_OUT[7:0] (sincronizzati)
//   0x030 SPI_CFG      RW  [7:0] div SPI AD9363, [15:8] div SPI DAC5311
//   0x034 AD_SPI_XFER  WO  [23:0] {istruzione, dato}: avvia la transazione
//   0x038 AD_SPI_STAT  RO  [0] busy, [15:8] byte letto
//   0x040 DAC_VCTCXO   RW  scrittura: [7:0] valore, [9:8] PD -> avvia
//                          lettura:   [9:0] ultimo valore, [31] busy
//   0x050 FREQ_GATE    RW  cicli di s_axi_aclk per gate (default 100e6)
//   0x054 FREQ_CNT40   RO
//   0x058 FREQ_CNT10   RO
//   0x05C FREQ_SEQ     RO
//   0x060 PPS_PERIOD   RO  cicli 40 MHz tra gli ultimi due PPS
//   0x064 PPS_COUNT    RO
//   0x068 PPS_STAT     RO  [0] pps_valid
//   0x0F0 DIR_COUNT    RO  numero di voci della mappa dei blocchi (0..16)
//   0x100 + 16k        RO  voce k della mappa: +0 offset dalla base del PL (0x43C00000), +4 dimensione in byte,
//                          +8 [7:0] tipo (1 = pagina di registri, 2 = memoria), +C etichetta (4 caratteri ASCII,
//                          per le pagine di registri uguale all'ID letto all'offset 0)
//   0xFF8 VERSION      RO  come 0x004 } posizione comune a tutte le pagine di registri (passo 6): ogni pagina
//   0xFFC CAPS         RO  [0] frequenzimetro 40/10 MHz [1] PPS [2] DAC VCTCXO [3] SPI AD9363 } ha ID a 0x000,
//                                                                       VERSION a 0xFF8, CAPS a 0xFFC

`timescale 1ns / 1ps

module lsdr_base #(
    parameter [15:0] VER_MAJOR = 16'd0,
    parameter [15:0] VER_MINOR = 16'd2,
    parameter [31:0] BUILD_TS  = 32'd0,
    parameter [31:0] GATE_DEF  = 32'd100_000_000,
    parameter integer DIR_N    = 0,             // voci della mappa dei blocchi (al massimo 16)
    parameter [16*128-1:0] DIR = {16*128{1'b0}} // voce k: bit [128k +: 128] = {etichetta, tipo, dimensione, offset}
) (
    input  wire        clk,
    input  wire        rstn,

    // bus registri (vedi lsdr_axil_bridge.v), pagina da 4 KB
    input  wire [11:0] bus_addr,
    input  wire [31:0] bus_wdata,
    input  wire [3:0]  bus_wstrb,
    input  wire        bus_wr,
    input  wire        bus_rd,
    output reg         bus_ack,
    output reg  [31:0] bus_rdata,
    output reg         bus_err,

    // LED / EXT_GPIO
    output wire [1:0]  pl_led,
    output wire [3:0]  gpio_o,
    output wire [3:0]  gpio_oe,
    input  wire [3:0]  gpio_i,

    // AD9363 controllo
    output wire        ad_resetb,
    output wire        ad_enable,
    output wire        ad_txnrx,
    output wire        ad_en_agc,
    output wire        ad_sync_in,
    output wire [3:0]  ad_ctrl_in,
    input  wire [7:0]  ad_ctrl_out,

    // AD9363 SPI
    output wire        ad_spi_csn,
    output wire        ad_spi_sclk,
    output wire        ad_spi_mosi,
    input  wire        ad_spi_miso,

    // DAC5311 VCTCXO
    output wire        dac_syncn,
    output wire        dac_sclk,
    output wire        dac_sdi,

    // Clock e riferimenti
    input  wire        clk40,
    input  wire        clk10,
    input  wire        pps_in
);

    // ------------------------------------------------------------------
    // Registri
    // ------------------------------------------------------------------
    reg [31:0] r_scratch;
    reg [1:0]  r_led;
    reg [3:0]  r_gpio_out;
    reg [3:0]  r_gpio_oe;
    reg [11:0] r_ad_ctrl;
    reg [15:0] r_spi_cfg;
    reg [9:0]  r_dac;
    reg [31:0] r_gate;

    reg        ad_spi_start;
    reg [23:0] ad_spi_tx;
    reg        dac_start;

    wire       ad_spi_busy;
    wire [7:0] ad_spi_rx;
    wire       dac_busy;

    wire [31:0] cnt40, cnt10, gate_seq, pps_period, pps_count;
    wire        pps_valid;

    (* ASYNC_REG = "TRUE" *) reg [7:0] ctrl_out_m, ctrl_out_s;
    (* ASYNC_REG = "TRUE" *) reg [3:0] gpio_in_m,  gpio_in_s;

    always @(posedge clk) begin
        ctrl_out_m <= ad_ctrl_out;  ctrl_out_s <= ctrl_out_m;
        gpio_in_m  <= gpio_i;       gpio_in_s  <= gpio_in_m;
    end

    assign pl_led     = r_led;
    assign gpio_o     = r_gpio_out;
    assign gpio_oe    = r_gpio_oe;
    assign ad_resetb  = r_ad_ctrl[0];
    assign ad_enable  = r_ad_ctrl[1];
    assign ad_txnrx   = r_ad_ctrl[2];
    assign ad_en_agc  = r_ad_ctrl[3];
    assign ad_sync_in = r_ad_ctrl[4];
    assign ad_ctrl_in = r_ad_ctrl[11:8];

    function [31:0] apply_strb;
        input [31:0] old;
        input [31:0] nv;
        input [3:0]  strb;
        integer b;
        begin
            for (b = 0; b < 4; b = b + 1)
                apply_strb[b*8 +: 8] = strb[b] ? nv[b*8 +: 8] : old[b*8 +: 8];
        end
    endfunction

    always @(posedge clk) begin
        if (!rstn) begin
            bus_ack      <= 1'b0;
            bus_err      <= 1'b0;
            bus_rdata    <= 32'd0;
            r_scratch    <= 32'd0;
            r_led        <= 2'b00;
            r_gpio_out   <= 4'd0;
            r_gpio_oe    <= 4'd0;
            r_ad_ctrl    <= 12'd0;            // AD9363 in reset al boot
            r_spi_cfg    <= {8'd9, 8'd4};     // DAC 5 MHz, AD9363 10 MHz @ 100 MHz
            r_dac        <= {2'b00, 8'd128};
            r_gate       <= GATE_DEF;
            ad_spi_start <= 1'b0;
            ad_spi_tx    <= 24'd0;
            dac_start    <= 1'b0;
        end else begin
            bus_ack      <= bus_wr | bus_rd;
            bus_err      <= 1'b0;
            ad_spi_start <= 1'b0;
            dac_start    <= 1'b0;

            if (bus_wr) begin
                case (bus_addr[11:2])
                10'h003: r_scratch  <= apply_strb(r_scratch, bus_wdata, bus_wstrb);
                10'h004: r_led      <= bus_wdata[1:0];
                10'h005: r_gpio_out <= bus_wdata[3:0];
                10'h006: r_gpio_oe  <= bus_wdata[3:0];
                10'h008: r_ad_ctrl  <= {bus_wdata[11:8], 3'd0, bus_wdata[4:0]};
                10'h00C: r_spi_cfg  <= bus_wdata[15:0];
                10'h00D: if (!ad_spi_busy) begin
                             ad_spi_tx    <= bus_wdata[23:0];
                             ad_spi_start <= 1'b1;
                         end else begin
                             bus_err      <= 1'b1;   // SPI occupato
                         end
                10'h010: if (!dac_busy) begin
                             r_dac     <= bus_wdata[9:0];
                             dac_start <= 1'b1;
                         end else begin
                             bus_err   <= 1'b1;
                         end
                10'h014: r_gate <= (bus_wdata < 32'd2) ? 32'd2 : bus_wdata;
                default: ;
                endcase
            end

            if (bus_rd) begin
                case (bus_addr[11:2])
                10'h000: bus_rdata <= 32'h4C534452;
                10'h001: bus_rdata <= {VER_MAJOR, VER_MINOR};
                10'h002: bus_rdata <= BUILD_TS;
                10'h003: bus_rdata <= r_scratch;
                10'h004: bus_rdata <= {30'd0, r_led};
                10'h005: bus_rdata <= {28'd0, r_gpio_out};
                10'h006: bus_rdata <= {28'd0, r_gpio_oe};
                10'h007: bus_rdata <= {28'd0, gpio_in_s};
                10'h008: bus_rdata <= {20'd0, r_ad_ctrl};
                10'h009: bus_rdata <= {24'd0, ctrl_out_s};
                10'h00C: bus_rdata <= {16'd0, r_spi_cfg};
                10'h00E: bus_rdata <= {16'd0, ad_spi_rx, 7'd0, ad_spi_busy};
                10'h010: bus_rdata <= {dac_busy, 21'd0, r_dac};
                10'h014: bus_rdata <= r_gate;
                10'h015: bus_rdata <= cnt40;
                10'h016: bus_rdata <= cnt10;
                10'h017: bus_rdata <= gate_seq;
                10'h018: bus_rdata <= pps_period;
                10'h019: bus_rdata <= pps_count;
                10'h01A: bus_rdata <= {31'd0, pps_valid};
                10'h03C: bus_rdata <= DIR_N;
                10'h3FE: bus_rdata <= {VER_MAJOR, VER_MINOR};
                10'h3FF: bus_rdata <= 32'h0000000F;
                default: bus_rdata <= (bus_addr[11:8] == 4'h1 && bus_addr[7:4] < DIR_N) ?
                                      DIR[128 * bus_addr[7:4] + 32 * bus_addr[3:2] +: 32] : 32'hDEAD_BEEF;
                endcase
            end
        end
    end

    // ------------------------------------------------------------------
    // Sottoblocchi
    // ------------------------------------------------------------------
    lsdr_spi_ad9363 u_ad_spi (
        .clk      (clk),
        .rstn     (rstn),
        .div      (r_spi_cfg[7:0]),
        .start    (ad_spi_start),
        .tx       (ad_spi_tx),
        .busy     (ad_spi_busy),
        .rx       (ad_spi_rx),
        .spi_csn  (ad_spi_csn),
        .spi_sclk (ad_spi_sclk),
        .spi_mosi (ad_spi_mosi),
        .spi_miso (ad_spi_miso)
    );

    lsdr_spi_dac5311 u_dac (
        .clk       (clk),
        .rstn      (rstn),
        .div       (r_spi_cfg[15:8]),
        .start     (dac_start),
        .pd        (r_dac[9:8]),
        .value     (r_dac[7:0]),
        .busy      (dac_busy),
        .dac_syncn (dac_syncn),
        .dac_sclk  (dac_sclk),
        .dac_sdi   (dac_sdi)
    );

    lsdr_freqmeter u_freq (
        .clk        (clk),
        .rstn       (rstn),
        .gate_len   (r_gate),
        .clk40      (clk40),
        .clk10      (clk10),
        .pps_in     (pps_in),
        .cnt40      (cnt40),
        .cnt10      (cnt10),
        .gate_seq   (gate_seq),
        .pps_period (pps_period),
        .pps_count  (pps_count),
        .pps_valid  (pps_valid)
    );

endmodule
