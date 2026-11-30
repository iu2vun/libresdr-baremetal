// lsdr_adif_tx.v
// Framer TX AD9363 in modalità LVDS DDR con sorgenti di test.
//
// Per ogni ciclo: fronte di salita = 6 bit di I, discesa = 6 bit di Q, MSB per primi.
//   2R2T: cicli 0,1 = canale 1 (FRAME alto), cicli 2,3 = canale 2 (FRAME basso)
//   1R1T: ciclo 0 = MSB (FRAME alto), ciclo 1 = LSB (FRAME basso)
//
// Sorgenti (src):
//   0 = zero
//   1 = tono complesso: I = A*cos(phi), Q = A*sin(phi), phi += inc ogni campione
//   2 = PRBS PN0 (stessa sequenza verificata da lsdr_adif_rx, per il tuning TX)
//   3 = loopback digitale dei campioni RX
//   4 = DUC (lsdr_tx): 'duc_req' chiede il campione successivo all'inizio di ogni frame

`timescale 1ns / 1ps

module lsdr_adif_tx (
    input  wire        clk,            // l_clk
    input  wire        r1_mode,
    input  wire [2:0]  src,
    input  wire [31:0] tone_inc,
    input  wire [10:0] tone_amp,       // 0..2047

    input  wire [11:0] rx1_i, rx1_q, rx2_i, rx2_q,
    input  wire [11:0] duc_i, duc_q,
    output reg         duc_req = 1'b0,

    output reg  [5:0]  d_rise,
    output reg  [5:0]  d_fall,
    output reg         frame
);

    // ------------------------------------------------------------------
    // Tempi di frame
    // ------------------------------------------------------------------
    reg  [1:0] sel = 2'd0;
    wire       last = r1_mode ? (sel == 2'd1) : (sel == 2'd3);

    always @(posedge clk)
        sel <= last ? 2'd0 : sel + 2'd1;

    // ------------------------------------------------------------------
    // NCO + ROM seno 1024 x 12 bit (cos = sin con fase + 1/4 di giro)
    // ------------------------------------------------------------------
    (* rom_style = "block", ram_style = "block" *) reg signed [11:0] sin_rom [0:1023];
    initial $readmemh("lsdr_sin1024.mem", sin_rom);

    reg  [31:0]        phase = 32'd0;
    reg  signed [11:0] sin_v = 12'sd0, cos_v = 12'sd0;
    reg  signed [11:0] amp_s = 12'sd0;
    reg  signed [11:0] rd_s = 12'sd0, rd_c = 12'sd0;   // uscita BRAM
    reg  signed [23:0] mi = 24'sd0, mq = 24'sd0;
    reg  [11:0]        tone_i = 12'd0, tone_q = 12'd0;

    wire [9:0] pa = phase[31:22];

    // indirizzi ROM registrati (separano l'accumulatore di fase dalla BRAM)
    (* DONT_TOUCH = "TRUE" *) reg [9:0] ra_s = 10'd0;
    (* DONT_TOUCH = "TRUE" *) reg [9:0] ra_c = 10'd0;

    always @(posedge clk) begin
        ra_s   <= pa;
        ra_c   <= pa + 10'd256;
        rd_c   <= sin_rom[ra_c];
        rd_s   <= sin_rom[ra_s];
        cos_v  <= rd_c;
        sin_v  <= rd_s;
        amp_s  <= {1'b0, tone_amp};
        mi     <= cos_v * amp_s;
        mq     <= sin_v * amp_s;
        tone_i <= mi[22:11];
        tone_q <= mq[22:11];
    end

    // ------------------------------------------------------------------
    // PRBS PN0: I = s[15:4], Q = brev(s[11:0])
    // ------------------------------------------------------------------
    function [15:0] pn0;
        input [15:0] d;
        begin
            pn0 = {d[14:0], (^d[15:4]) ^ (^d[2:1])};
        end
    endfunction

    function [11:0] brev12;
        input [11:0] d;
        integer b;
        begin
            for (b = 0; b < 12; b = b + 1)
                brev12[b] = d[11 - b];
        end
    endfunction

    reg [15:0] pn = 16'h0001;

    // ------------------------------------------------------------------
    // Campione corrente (caricato all'inizio di ogni frame)
    // ------------------------------------------------------------------
    reg [11:0] i1 = 12'd0, q1 = 12'd0, i2 = 12'd0, q2 = 12'd0;

    always @(posedge clk) begin
        duc_req <= last & (src == 3'd4);
        if (last) begin
            case (src)
            3'd4: begin
                i1 <= duc_i; q1 <= duc_q;
                i2 <= duc_i; q2 <= duc_q;
            end
            3'd1: begin
                i1 <= tone_i; q1 <= tone_q;
                i2 <= tone_i; q2 <= tone_q;
                phase <= phase + tone_inc;
            end
            3'd2: begin
                i1 <= pn[15:4]; q1 <= brev12(pn[11:0]);
                i2 <= pn[15:4]; q2 <= brev12(pn[11:0]);
                pn <= (pn0(pn) == 16'd0) ? 16'h0001 : pn0(pn);
            end
            3'd3: begin
                i1 <= rx1_i; q1 <= rx1_q;
                i2 <= rx2_i; q2 <= rx2_q;
            end
            default: begin
                i1 <= 12'd0; q1 <= 12'd0;
                i2 <= 12'd0; q2 <= 12'd0;
            end
            endcase
        end
    end

    // ------------------------------------------------------------------
    // Serializzazione 6+6 bit per ciclo. Il campione (i1..q2) cambia solo nel
    // ciclo 'last', insieme all'emissione dell'ultimo slot del frame precedente:
    // grazie all'assegnazione non bloccante l'uscita usa ancora il valore vecchio.
    // ------------------------------------------------------------------
    initial begin
        frame  = 1'b0;
        d_rise = 6'd0;
        d_fall = 6'd0;
    end

    always @(posedge clk) begin
        case ({r1_mode, sel})
        3'b0_00: begin frame <= 1'b1; d_rise <= i1[11:6]; d_fall <= q1[11:6]; end
        3'b0_01: begin frame <= 1'b1; d_rise <= i1[5:0];  d_fall <= q1[5:0];  end
        3'b0_10: begin frame <= 1'b0; d_rise <= i2[11:6]; d_fall <= q2[11:6]; end
        3'b0_11: begin frame <= 1'b0; d_rise <= i2[5:0];  d_fall <= q2[5:0];  end
        3'b1_00: begin frame <= 1'b1; d_rise <= i1[11:6]; d_fall <= q1[11:6]; end
        3'b1_01: begin frame <= 1'b0; d_rise <= i1[5:0];  d_fall <= q1[5:0];  end
        default: begin frame <= 1'b0; d_rise <= 6'd0;     d_fall <= 6'd0;     end
        endcase
    end

endmodule
