// lsdr_spi_ad9363.v
// Master SPI per AD9363, modo 1 (CPOL=0, CPHA=1), 4 fili.
// Transazione da 24 bit: istruzione 16 bit + 1 byte dati.
// MOSI aggiornato sul fronte di salita, MISO campionato sul fronte di discesa.
// f_sclk = f_clk / (2 * (div + 1))

`timescale 1ns / 1ps

module lsdr_spi_ad9363 (
    input  wire        clk,
    input  wire        rstn,
    input  wire [7:0]  div,        // semiperiodo SCLK in cicli clk, meno 1
    input  wire        start,      // impulso di un ciclo, ignorato se busy
    input  wire [23:0] tx,         // {istruzione[15:0], dato[7:0]}
    output reg         busy,
    output reg  [7:0]  rx,         // byte letto (valido a busy=0)
    output reg         spi_csn,
    output reg         spi_sclk,
    output reg         spi_mosi,
    input  wire        spi_miso
);

    localparam S_IDLE  = 3'd0,
               S_LEAD  = 3'd1,
               S_RISE  = 3'd2,
               S_HIGH  = 3'd3,
               S_LOW   = 3'd4,
               S_TRAIL = 3'd5,
               S_GAP   = 3'd6;

    reg [2:0]  state;
    reg [7:0]  cnt;
    reg [23:0] sr;
    reg [7:0]  rsr;
    reg [4:0]  bits;

    wire tick = (cnt == 8'd0);

    always @(posedge clk) begin
        if (!rstn) begin
            state    <= S_IDLE;
            cnt      <= 8'd0;
            sr       <= 24'd0;
            rsr      <= 8'd0;
            bits     <= 5'd0;
            busy     <= 1'b0;
            rx       <= 8'd0;
            spi_csn  <= 1'b1;
            spi_sclk <= 1'b0;
            spi_mosi <= 1'b0;
        end else begin
            if (!tick)
                cnt <= cnt - 8'd1;

            case (state)
            S_IDLE: begin
                spi_csn  <= 1'b1;
                spi_sclk <= 1'b0;
                if (start) begin
                    sr      <= tx;
                    bits    <= 5'd24;
                    busy    <= 1'b1;
                    spi_csn <= 1'b0;
                    cnt     <= div;
                    state   <= S_LEAD;
                end
            end
            S_LEAD: if (tick) state <= S_RISE;
            S_RISE: begin
                spi_sclk <= 1'b1;
                spi_mosi <= sr[23];
                cnt      <= div;
                state    <= S_HIGH;
            end
            S_HIGH: if (tick) begin
                spi_sclk <= 1'b0;
                rsr      <= {rsr[6:0], spi_miso};
                sr       <= {sr[22:0], 1'b0};
                bits     <= bits - 5'd1;
                cnt      <= div;
                state    <= (bits == 5'd1) ? S_TRAIL : S_LOW;
            end
            S_LOW: if (tick) state <= S_RISE;
            S_TRAIL: if (tick) begin
                spi_csn <= 1'b1;
                rx      <= rsr;
                cnt     <= div;
                state   <= S_GAP;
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
