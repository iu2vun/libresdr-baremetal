// lsdr_dsp_ddc.v - catena DDC completa nel dominio l_clk:
//   ingresso 12 bit I/Q -> NCO+mixer (24 bit) -> CIC (5 stadi, R=rm1+1) -> FIR di compensazione
//   (ricaricabile) -> semibanda /2 (escludibile con cfg_hb_en=0).
// Cambiare rm1/sh/c richiede 'rstn'=0 per almeno 16 cicli (azzera CIC, FIR, semibanda e flag ovf).
// Le uscite intermedie (mix, cic, fir) sono esposte per il router dei punti di prelievo.
// Il blocco accetta un campione ogni >= 2 clock (rx_valid di lsdr_adif).
`timescale 1ns / 1ps
module lsdr_dsp_ddc (
    input  wire               clk,
    input  wire               rstn,
    // configurazione (statica durante il funzionamento)
    input  wire        [31:0] cfg_nco_inc,
    input  wire        [31:0] cfg_nco_poff,
    input  wire        [12:0] cfg_cic_rm1,
    input  wire        [6:0]  cfg_cic_sh,
    input  wire        [17:0] cfg_cic_c,
    input  wire               cfg_hb_en,
    input  wire               cfg_fir_we,
    input  wire        [5:0]  cfg_fir_addr,
    input  wire signed [17:0] cfg_fir_data,
    // ingresso
    input  wire               in_valid,
    input  wire signed [11:0] in_i,
    input  wire signed [11:0] in_q,
    // uscita finale
    output wire               out_valid,
    output wire signed [23:0] out_i,
    output wire signed [23:0] out_q,
    // punti di prelievo intermedi
    output wire               mix_valid,
    output wire signed [23:0] mix_i,
    output wire signed [23:0] mix_q,
    output wire               cic_valid,
    output wire signed [23:0] cic_i,
    output wire signed [23:0] cic_q,
    output wire               fir_valid,
    output wire signed [23:0] fir_i,
    output wire signed [23:0] fir_q,
    // saturazioni: {semibanda, fir, cic}
    output wire        [2:0]  ovf
);
    wire clr = ~rstn;
    wire ov_cic, ov_fir, ov_hb;

    lsdr_dsp_mix i_mix (
        .clk(clk), .rstn(rstn),
        .nco_inc(cfg_nco_inc), .nco_poff(cfg_nco_poff),
        .in_valid(in_valid), .in_i(in_i), .in_q(in_q),
        .out_valid(mix_valid), .out_i(mix_i), .out_q(mix_q)
    );

    lsdr_dsp_cic i_cic (
        .clk(clk), .clr(clr),
        .cfg_rm1(cfg_cic_rm1), .cfg_sh(cfg_cic_sh), .cfg_c(cfg_cic_c),
        .in_valid(mix_valid), .in_i(mix_i), .in_q(mix_q),
        .out_valid(cic_valid), .out_i(cic_i), .out_q(cic_q), .ovf(ov_cic)
    );

    lsdr_dsp_fir #(.NTAPS(15)) i_fir (
        .clk(clk), .clr(clr),
        .cfg_we(cfg_fir_we), .cfg_addr(cfg_fir_addr), .cfg_data(cfg_fir_data),
        .in_valid(cic_valid), .in_i(cic_i), .in_q(cic_q),
        .out_valid(fir_valid), .out_i(fir_i), .out_q(fir_q), .ovf(ov_fir)
    );

    wire               hb_v;
    wire signed [23:0] hb_i, hb_q;
    lsdr_dsp_hb i_hb (
        .clk(clk), .clr(clr),
        .in_valid(fir_valid), .in_i(fir_i), .in_q(fir_q),
        .out_valid(hb_v), .out_i(hb_i), .out_q(hb_q), .ovf(ov_hb)
    );

    assign out_valid = cfg_hb_en ? hb_v : fir_valid;
    assign out_i     = cfg_hb_en ? hb_i : fir_i;
    assign out_q     = cfg_hb_en ? hb_q : fir_q;
    assign ovf       = {ov_hb, ov_fir, ov_cic};
endmodule
