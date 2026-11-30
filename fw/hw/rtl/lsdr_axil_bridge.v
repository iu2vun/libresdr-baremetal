// lsdr_axil_bridge.v
// Ponte AXI4-Lite slave -> bus registri semplice (una transazione alla volta).
//
// Bus verso gli slave:
//   bus_wr / bus_rd : impulso di un ciclo con bus_addr, bus_wdata, bus_wstrb
//   bus_ack         : impulso di un ciclo, >= 1 ciclo dopo la richiesta
//   bus_rdata       : valido insieme a bus_ack (letture)
//   bus_err         : valido insieme a bus_ack -> risposta SLVERR
// Se nessuno slave risponde entro TIMEOUT cicli la transazione chiude con SLVERR.

`timescale 1ns / 1ps

module lsdr_axil_bridge #(
    parameter AW      = 18,
    parameter TIMEOUT = 255
) (
    input  wire          clk,
    input  wire          rstn,

    input  wire [AW-1:0] s_axi_awaddr,
    input  wire          s_axi_awvalid,
    output wire          s_axi_awready,
    input  wire [31:0]   s_axi_wdata,
    input  wire [3:0]    s_axi_wstrb,
    input  wire          s_axi_wvalid,
    output wire          s_axi_wready,
    output reg  [1:0]    s_axi_bresp,
    output reg           s_axi_bvalid,
    input  wire          s_axi_bready,
    input  wire [AW-1:0] s_axi_araddr,
    input  wire          s_axi_arvalid,
    output wire          s_axi_arready,
    output reg  [31:0]   s_axi_rdata,
    output reg  [1:0]    s_axi_rresp,
    output reg           s_axi_rvalid,
    input  wire          s_axi_rready,

    output reg  [AW-1:0] bus_addr,
    output reg  [31:0]   bus_wdata,
    output reg  [3:0]    bus_wstrb,
    output reg           bus_wr,
    output reg           bus_rd,
    input  wire          bus_ack,
    input  wire [31:0]   bus_rdata,
    input  wire          bus_err
);

    localparam S_IDLE = 2'd0,
               S_WAIT = 2'd1,
               S_RESP = 2'd2;

    reg [1:0] state;
    reg       is_wr;
    reg [7:0] tmo;

    wire wr_req = s_axi_awvalid & s_axi_wvalid;
    wire rd_req = s_axi_arvalid & ~wr_req;

    assign s_axi_awready = (state == S_IDLE) & wr_req;
    assign s_axi_wready  = (state == S_IDLE) & wr_req;
    assign s_axi_arready = (state == S_IDLE) & rd_req;

    always @(posedge clk) begin
        if (!rstn) begin
            state        <= S_IDLE;
            is_wr        <= 1'b0;
            tmo          <= 8'd0;
            bus_addr     <= {AW{1'b0}};
            bus_wdata    <= 32'd0;
            bus_wstrb    <= 4'd0;
            bus_wr       <= 1'b0;
            bus_rd       <= 1'b0;
            s_axi_bvalid <= 1'b0;
            s_axi_bresp  <= 2'b00;
            s_axi_rvalid <= 1'b0;
            s_axi_rresp  <= 2'b00;
            s_axi_rdata  <= 32'd0;
        end else begin
            bus_wr <= 1'b0;
            bus_rd <= 1'b0;

            case (state)
            S_IDLE: begin
                tmo <= 8'd0;
                if (wr_req) begin
                    bus_addr  <= s_axi_awaddr;
                    bus_wdata <= s_axi_wdata;
                    bus_wstrb <= s_axi_wstrb;
                    bus_wr    <= 1'b1;
                    is_wr     <= 1'b1;
                    state     <= S_WAIT;
                end else if (rd_req) begin
                    bus_addr  <= s_axi_araddr;
                    bus_rd    <= 1'b1;
                    is_wr     <= 1'b0;
                    state     <= S_WAIT;
                end
            end

            S_WAIT: begin
                if (bus_ack || tmo == TIMEOUT[7:0]) begin
                    if (is_wr) begin
                        s_axi_bvalid <= 1'b1;
                        s_axi_bresp  <= (bus_ack && !bus_err) ? 2'b00 : 2'b10;
                    end else begin
                        s_axi_rvalid <= 1'b1;
                        s_axi_rresp  <= (bus_ack && !bus_err) ? 2'b00 : 2'b10;
                        s_axi_rdata  <= bus_ack ? bus_rdata : 32'hDEAD_BEEF;
                    end
                    state <= S_RESP;
                end else begin
                    tmo <= tmo + 8'd1;
                end
            end

            S_RESP: begin
                if (s_axi_bvalid && s_axi_bready) begin
                    s_axi_bvalid <= 1'b0;
                    state        <= S_IDLE;
                end
                if (s_axi_rvalid && s_axi_rready) begin
                    s_axi_rvalid <= 1'b0;
                    state        <= S_IDLE;
                end
            end

            default: state <= S_IDLE;
            endcase
        end
    end

endmodule
