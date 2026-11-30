// lsdr_adif_phy.v
// Primitive di I/O dell'interfaccia dati LVDS AD9363 (Zynq-7000, bank 34 LVDS_25).
//
// RX: DATA_CLK -> IBUFDS -> BUFG = l_clk. RX_D[5:0] e RX_FRAME -> IBUFDS -> IDDR
//     (SAME_EDGE_PIPELINED): *_rise = campione sul fronte di salita, *_fall = discesa,
//     entrambi allineati al fronte di salita di l_clk.
// TX: ODDR (SAME_EDGE) -> OBUFDS per TX_D[5:0], TX_FRAME e FB_CLK (D1=1, D2=0).
// La fase dei dati è regolata lato AD9363 (registri 0x006/0x007) dal tuning software.

`timescale 1ns / 1ps

module lsdr_adif_phy (
    // pin
    input  wire       rx_clk_in_p,
    input  wire       rx_clk_in_n,
    input  wire       rx_frame_in_p,
    input  wire       rx_frame_in_n,
    input  wire [5:0] rx_data_in_p,
    input  wire [5:0] rx_data_in_n,
    output wire       tx_clk_out_p,
    output wire       tx_clk_out_n,
    output wire       tx_frame_out_p,
    output wire       tx_frame_out_n,
    output wire [5:0] tx_data_out_p,
    output wire [5:0] tx_data_out_n,

    // lato logica
    output wire       l_clk,
    output wire [5:0] rx_d_rise,
    output wire [5:0] rx_d_fall,
    output wire       rx_f_rise,
    output wire       rx_f_fall,
    input  wire [5:0] tx_d_rise,
    input  wire [5:0] tx_d_fall,
    input  wire       tx_frame
);

    // ---------------- clock ----------------
    wire clk_ibuf;

    IBUFDS #(.DIFF_TERM("TRUE"), .IOSTANDARD("LVDS_25")) i_clk_ibuf (
        .I (rx_clk_in_p), .IB (rx_clk_in_n), .O (clk_ibuf));

    BUFG i_clk_bufg (.I (clk_ibuf), .O (l_clk));

    // ---------------- RX ----------------
    genvar k;
    generate
        for (k = 0; k < 6; k = k + 1) begin : g_rx
            wire d_ibuf;
            IBUFDS #(.DIFF_TERM("TRUE"), .IOSTANDARD("LVDS_25")) i_ibuf (
                .I (rx_data_in_p[k]), .IB (rx_data_in_n[k]), .O (d_ibuf));
            IDDR #(.DDR_CLK_EDGE("SAME_EDGE_PIPELINED"), .INIT_Q1(1'b0), .INIT_Q2(1'b0),
                   .SRTYPE("SYNC")) i_iddr (
                .C (l_clk), .CE (1'b1), .D (d_ibuf), .R (1'b0), .S (1'b0),
                .Q1 (rx_d_rise[k]), .Q2 (rx_d_fall[k]));
        end
    endgenerate

    wire f_ibuf;
    IBUFDS #(.DIFF_TERM("TRUE"), .IOSTANDARD("LVDS_25")) i_frame_ibuf (
        .I (rx_frame_in_p), .IB (rx_frame_in_n), .O (f_ibuf));
    IDDR #(.DDR_CLK_EDGE("SAME_EDGE_PIPELINED"), .INIT_Q1(1'b0), .INIT_Q2(1'b0),
           .SRTYPE("SYNC")) i_frame_iddr (
        .C (l_clk), .CE (1'b1), .D (f_ibuf), .R (1'b0), .S (1'b0),
        .Q1 (rx_f_rise), .Q2 (rx_f_fall));

    // ---------------- TX ----------------
    generate
        for (k = 0; k < 6; k = k + 1) begin : g_tx
            wire d_oddr;
            ODDR #(.DDR_CLK_EDGE("SAME_EDGE"), .INIT(1'b0), .SRTYPE("SYNC")) i_oddr (
                .C (l_clk), .CE (1'b1), .D1 (tx_d_rise[k]), .D2 (tx_d_fall[k]),
                .R (1'b0), .S (1'b0), .Q (d_oddr));
            OBUFDS #(.IOSTANDARD("LVDS_25")) i_obuf (
                .I (d_oddr), .O (tx_data_out_p[k]), .OB (tx_data_out_n[k]));
        end
    endgenerate

    wire frame_oddr, clk_oddr;

    ODDR #(.DDR_CLK_EDGE("SAME_EDGE"), .INIT(1'b0), .SRTYPE("SYNC")) i_frame_oddr (
        .C (l_clk), .CE (1'b1), .D1 (tx_frame), .D2 (tx_frame),
        .R (1'b0), .S (1'b0), .Q (frame_oddr));
    OBUFDS #(.IOSTANDARD("LVDS_25")) i_frame_obuf (
        .I (frame_oddr), .O (tx_frame_out_p), .OB (tx_frame_out_n));

    ODDR #(.DDR_CLK_EDGE("SAME_EDGE"), .INIT(1'b0), .SRTYPE("SYNC")) i_clk_oddr (
        .C (l_clk), .CE (1'b1), .D1 (1'b1), .D2 (1'b0),
        .R (1'b0), .S (1'b0), .Q (clk_oddr));
    OBUFDS #(.IOSTANDARD("LVDS_25")) i_clk_obuf (
        .I (clk_oddr), .O (tx_clk_out_p), .OB (tx_clk_out_n));

endmodule
