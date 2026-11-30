// lsdr_freqmeter.v
// Contatori di frequenza per il clock 40 MHz (VCTCXO) e il riferimento esterno
// 10 MHz, più misura del periodo PPS in cicli del 40 MHz.
//
// Ogni dominio ha un contatore binario libero a 32 bit, trasferito al dominio
// clk in codice Gray (sincronizzatore a 2 FF). Ogni gate_len cicli di clk si
// salva la differenza.
// Il periodo PPS è misurato interamente nel dominio 40 MHz: dipende solo dal
// VCTCXO e non dal quarzo del PS.

`timescale 1ns / 1ps

module lsdr_freqmeter (
    input  wire        clk,
    input  wire        rstn,
    input  wire [31:0] gate_len,     // cicli di clk per misura (>= 2)

    input  wire        clk40,
    input  wire        clk10,
    input  wire        pps_in,       // asincrono

    output reg  [31:0] cnt40,        // cicli 40 MHz nell'ultimo gate
    output reg  [31:0] cnt10,        // cicli 10 MHz nell'ultimo gate
    output reg  [31:0] gate_seq,     // incrementa a ogni gate concluso
    output reg  [31:0] pps_period,   // cicli 40 MHz tra gli ultimi due PPS
    output reg  [31:0] pps_count,    // numero di PPS ricevuti
    output wire        pps_valid     // PPS visto entro 2 gate
);

    // ------------------------------------------------------------------
    // Dominio 40 MHz: contatore libero, Gray, cattura PPS
    // ------------------------------------------------------------------
    reg  [31:0] b40 = 32'd0;
    reg  [31:0] g40 = 32'd0;
    (* ASYNC_REG = "TRUE" *) reg [2:0] pps_s40 = 3'd0;
    reg  [31:0] pps_last40   = 32'd0;
    reg  [31:0] pps_period40 = 32'd0;
    reg         pps_tog40    = 1'b0;

    always @(posedge clk40) begin
        b40     <= b40 + 32'd1;
        g40     <= b40 ^ (b40 >> 1);
        pps_s40 <= {pps_s40[1:0], pps_in};
        if (pps_s40[1] & ~pps_s40[2]) begin
            pps_period40 <= b40 - pps_last40;
            pps_last40   <= b40;
            pps_tog40    <= ~pps_tog40;
        end
    end

    // ------------------------------------------------------------------
    // Dominio 10 MHz: contatore libero in Gray
    // ------------------------------------------------------------------
    reg [31:0] b10 = 32'd0;
    reg [31:0] g10 = 32'd0;

    always @(posedge clk10) begin
        b10 <= b10 + 32'd1;
        g10 <= b10 ^ (b10 >> 1);
    end

    // ------------------------------------------------------------------
    // Sincronizzazione nel dominio clk
    // ------------------------------------------------------------------
    (* ASYNC_REG = "TRUE" *) reg [31:0] g40_m, g40_s;
    (* ASYNC_REG = "TRUE" *) reg [31:0] g10_m, g10_s;
    (* ASYNC_REG = "TRUE" *) reg [2:0]  pps_tog_s;

    always @(posedge clk) begin
        g40_m     <= g40;   g40_s <= g40_m;
        g10_m     <= g10;   g10_s <= g10_m;
        pps_tog_s <= {pps_tog_s[1:0], pps_tog40};
    end

    function [31:0] gray2bin;
        input [31:0] g;
        integer i;
        begin
            gray2bin[31] = g[31];
            for (i = 30; i >= 0; i = i - 1)
                gray2bin[i] = gray2bin[i+1] ^ g[i];
        end
    endfunction

    reg [31:0] cur40, cur10, last40, last10;
    reg [31:0] gate_cnt;
    reg [32:0] pps_age;

    assign pps_valid = (pps_age < {gate_len, 1'b0});

    always @(posedge clk) begin
        if (!rstn) begin
            cur40      <= 32'd0;
            cur10      <= 32'd0;
            last40     <= 32'd0;
            last10     <= 32'd0;
            gate_cnt   <= 32'd0;
            cnt40      <= 32'd0;
            cnt10      <= 32'd0;
            gate_seq   <= 32'd0;
            pps_period <= 32'd0;
            pps_count  <= 32'd0;
            pps_age    <= 33'h1_FFFF_FFFF;
        end else begin
            cur40 <= gray2bin(g40_s);
            cur10 <= gray2bin(g10_s);

            if (gate_cnt >= gate_len - 32'd1) begin
                gate_cnt <= 32'd0;
                cnt40    <= cur40 - last40;
                cnt10    <= cur10 - last10;
                last40   <= cur40;
                last10   <= cur10;
                gate_seq <= gate_seq + 32'd1;
            end else begin
                gate_cnt <= gate_cnt + 32'd1;
            end

            // pps_period40 è stabile per ~1 s dopo il toggle: lettura sicura
            if (pps_tog_s[2] ^ pps_tog_s[1]) begin
                pps_period <= pps_period40;
                pps_count  <= pps_count + 32'd1;
                pps_age    <= 33'd0;
            end else if (pps_age != 33'h1_FFFF_FFFF) begin
                pps_age <= pps_age + 33'd1;
            end
        end
    end

endmodule
