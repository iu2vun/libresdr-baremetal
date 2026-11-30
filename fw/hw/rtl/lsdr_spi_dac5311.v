// lsdr_spi_dac5311.v
// Scrittura DAC5311 (8 bit) che pilota la tensione di tuning del VCTCXO 40 MHz.
// Frame 16 bit: [15:14] PD (00 = normale), [13:6] dato, [5:0] don't care.
// SYNC# basso per tutta la parola, dato campionato dal DAC sul fronte di discesa
// di SCLK (SCLK a riposo alto). f_sclk = f_clk / (2 * (div + 1)).

`timescale 1ns / 1ps

module lsdr_spi_dac5311 (
    input  wire       clk,
    input  wire       rstn,
    input  wire [7:0] div,
    input  wire       start,
    input  wire [1:0] pd,
    input  wire [7:0] value,
    output reg        busy,
    output reg        dac_syncn,
    output reg        dac_sclk,
    output reg        dac_sdi
);

    localparam S_IDLE  = 3'd0,
               S_LEAD  = 3'd1,
               S_SETUP = 3'd2,
               S_FALL  = 3'd3,
               S_RISE  = 3'd4,
               S_TRAIL = 3'd5,
               S_GAP   = 3'd6;

    reg [2:0]  state;
    reg [7:0]  cnt;
    reg [15:0] sr;
    reg [4:0]  bits;

    wire tick = (cnt == 8'd0);

    always @(posedge clk) begin
        if (!rstn) begin
            state     <= S_IDLE;
            cnt       <= 8'd0;
            sr        <= 16'd0;
            bits      <= 5'd0;
            busy      <= 1'b0;
            dac_syncn <= 1'b1;
            dac_sclk  <= 1'b1;
            dac_sdi   <= 1'b0;
        end else begin
            if (!tick)
                cnt <= cnt - 8'd1;

            case (state)
            S_IDLE: begin
                dac_syncn <= 1'b1;
                dac_sclk  <= 1'b1;
                if (start) begin
                    sr        <= {pd, value, 6'd0};
                    bits      <= 5'd16;
                    busy      <= 1'b1;
                    dac_syncn <= 1'b0;
                    cnt       <= div;
                    state     <= S_LEAD;
                end
            end
            S_LEAD: if (tick) state <= S_SETUP;
            S_SETUP: begin
                dac_sdi <= sr[15];
                sr      <= {sr[14:0], 1'b0};
                cnt     <= div;
                state   <= S_FALL;
            end
            S_FALL: if (tick) begin
                dac_sclk <= 1'b0;
                bits     <= bits - 5'd1;
                cnt      <= div;
                state    <= S_RISE;
            end
            S_RISE: if (tick) begin
                dac_sclk <= 1'b1;
                cnt      <= div;
                state    <= (bits == 5'd0) ? S_TRAIL : S_SETUP;
            end
            S_TRAIL: if (tick) begin
                dac_syncn <= 1'b1;
                cnt       <= div;
                state     <= S_GAP;
            end
            S_GAP: if (tick) begin
                busy  <= 1'b0;
                state <= S_IDLE;
            end
            default: state <= S_IDLE;
            endcase
        end
    end

endmodule
