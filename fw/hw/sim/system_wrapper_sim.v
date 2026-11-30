// system_wrapper_sim.v — sostituto del block design PS7 per la simulazione.
// Genera sys_clk (100 MHz) e sys_rstn; le linee AXI master sono registri
// pilotati dal testbench tramite riferimenti gerarchici.
`timescale 1ns / 1ps

module system_wrapper (
    inout [14:0] DDR_addr, inout [2:0] DDR_ba, inout DDR_cas_n, inout DDR_ck_n,
    inout DDR_ck_p, inout DDR_cke, inout DDR_cs_n, inout [3:0] DDR_dm,
    inout [31:0] DDR_dq, inout [3:0] DDR_dqs_n, inout [3:0] DDR_dqs_p,
    inout DDR_odt, inout DDR_ras_n, inout DDR_reset_n, inout DDR_we_n,
    inout FIXED_IO_ddr_vrn, inout FIXED_IO_ddr_vrp, inout [53:0] FIXED_IO_mio,
    inout FIXED_IO_ps_clk, inout FIXED_IO_ps_porb, inout FIXED_IO_ps_srstb,
    inout IIC_EXP_scl_io, inout IIC_EXP_sda_io,
    output reg sys_clk, output reg sys_rstn,
    output reg [31:0] M_AXI_LSDR_araddr, output [2:0] M_AXI_LSDR_arprot,
    input M_AXI_LSDR_arready, output reg M_AXI_LSDR_arvalid,
    output reg [31:0] M_AXI_LSDR_awaddr, output [2:0] M_AXI_LSDR_awprot,
    input M_AXI_LSDR_awready, output reg M_AXI_LSDR_awvalid,
    output reg M_AXI_LSDR_bready, input [1:0] M_AXI_LSDR_bresp, input M_AXI_LSDR_bvalid,
    input [31:0] M_AXI_LSDR_rdata, output reg M_AXI_LSDR_rready,
    input [1:0] M_AXI_LSDR_rresp, input M_AXI_LSDR_rvalid,
    output reg [31:0] M_AXI_LSDR_wdata, input M_AXI_LSDR_wready,
    output reg [3:0] M_AXI_LSDR_wstrb, output reg M_AXI_LSDR_wvalid,
    // S_AXI_HP0 (AXI3, 64 bit): slave con memoria di 64 KB ripetuta su tutto lo spazio
    input [31:0] S_AXI_DMA_awaddr, input [3:0] S_AXI_DMA_awlen, input [2:0] S_AXI_DMA_awsize,
    input [1:0] S_AXI_DMA_awburst, input [1:0] S_AXI_DMA_awlock, input [3:0] S_AXI_DMA_awcache,
    input [2:0] S_AXI_DMA_awprot, input [3:0] S_AXI_DMA_awqos, input [5:0] S_AXI_DMA_awid,
    input S_AXI_DMA_awvalid, output reg S_AXI_DMA_awready,
    input [63:0] S_AXI_DMA_wdata, input [7:0] S_AXI_DMA_wstrb, input S_AXI_DMA_wlast, input [5:0] S_AXI_DMA_wid,
    input S_AXI_DMA_wvalid, output reg S_AXI_DMA_wready,
    output [5:0] S_AXI_DMA_bid, output [1:0] S_AXI_DMA_bresp, output reg S_AXI_DMA_bvalid, input S_AXI_DMA_bready,
    input [31:0] S_AXI_DMA_araddr, input [3:0] S_AXI_DMA_arlen, input [2:0] S_AXI_DMA_arsize,
    input [1:0] S_AXI_DMA_arburst, input [1:0] S_AXI_DMA_arlock, input [3:0] S_AXI_DMA_arcache,
    input [2:0] S_AXI_DMA_arprot, input [3:0] S_AXI_DMA_arqos, input [5:0] S_AXI_DMA_arid,
    input S_AXI_DMA_arvalid, output S_AXI_DMA_arready,
    output [63:0] S_AXI_DMA_rdata, output [5:0] S_AXI_DMA_rid, output S_AXI_DMA_rlast,
    output [1:0] S_AXI_DMA_rresp, output S_AXI_DMA_rvalid, input S_AXI_DMA_rready
);
    reg [63:0] ddr [0:8191];
    reg [31:0] dma_a;
    reg [3:0]  dma_n;
    assign S_AXI_DMA_bid = 6'd0; assign S_AXI_DMA_bresp = 2'b00;
    assign S_AXI_DMA_arready = 1'b0; assign S_AXI_DMA_rdata = 64'd0; assign S_AXI_DMA_rid = 6'd0;
    assign S_AXI_DMA_rlast = 1'b0; assign S_AXI_DMA_rresp = 2'b00; assign S_AXI_DMA_rvalid = 1'b0;
    initial begin S_AXI_DMA_awready = 1'b1; S_AXI_DMA_wready = 1'b1; S_AXI_DMA_bvalid = 1'b0; end
    always @(posedge sys_clk) begin
        if (S_AXI_DMA_awvalid && S_AXI_DMA_awready) begin dma_a <= S_AXI_DMA_awaddr; dma_n <= 4'd0; end
        if (S_AXI_DMA_wvalid && S_AXI_DMA_wready) begin
            ddr[(dma_a[15:3] + dma_n) & 13'h1FFF] <= S_AXI_DMA_wdata;
            dma_n <= dma_n + 4'd1;
            if (S_AXI_DMA_wlast) S_AXI_DMA_bvalid <= 1'b1;
        end
        if (S_AXI_DMA_bvalid && S_AXI_DMA_bready) S_AXI_DMA_bvalid <= 1'b0;
    end
    assign M_AXI_LSDR_arprot = 3'd0;
    assign M_AXI_LSDR_awprot = 3'd0;

    initial begin
        sys_clk = 0; sys_rstn = 0;
        M_AXI_LSDR_araddr = 0; M_AXI_LSDR_arvalid = 0;
        M_AXI_LSDR_awaddr = 0; M_AXI_LSDR_awvalid = 0;
        M_AXI_LSDR_wdata = 0; M_AXI_LSDR_wstrb = 4'hF; M_AXI_LSDR_wvalid = 0;
        M_AXI_LSDR_bready = 0; M_AXI_LSDR_rready = 0;
    end
    always #5 sys_clk = ~sys_clk;
endmodule
