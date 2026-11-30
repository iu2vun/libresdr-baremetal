// lsdr_adif_rx.v
// Deframer RX AD9363 in modalità LVDS DDR (stesso formato del core ADI axi_ad9361).
//
// Ogni ciclo di DATA_CLK porta 6 bit di I (fronte di salita) e 6 bit di Q (discesa).
// Un campione a 12 bit occupa 2 cicli, MSB per primi. RX_FRAME (modo impulso):
//   2R2T: alto per i 2 cicli del canale 1, basso per i 2 cicli del canale 2
//   1R1T: alto per il ciclo MSB, basso per il ciclo LSB
// Uscita: un impulso 'valid' per istante di campionamento con I/Q dei due canali.
//
// Monitor PRBS (BIST AD936x, sequenza "PN0" dei core ADI): per ogni canale
// s = {I[11:0], brev(Q)[3:0]}, controllo I[7:0] == brev(Q)[11:4] e
// s(n) == pn0(s(n-1)). Errori conteggiati e flag persistenti, azzerabili.

`timescale 1ns / 1ps

module lsdr_adif_rx (
    input  wire        clk,            // l_clk
    input  wire        r1_mode,        // 1 = 1R1T

    input  wire [5:0]  d_rise,
    input  wire [5:0]  d_fall,
    input  wire        f_rise,
    input  wire        f_fall,

    output reg         valid,
    output reg  [11:0] ch1_i,
    output reg  [11:0] ch1_q,
    output reg  [11:0] ch2_i,
    output reg  [11:0] ch2_q,

    input  wire        clear,          // impulso: azzera flag e contatori
    output reg         frame_err,      // persistente: frame incoerente tra i due fronti
    output reg         valid_seen,     // persistente: almeno un campione ricevuto
    output reg         pn1_err,
    output reg         pn2_err,
    output reg  [15:0] pn1_cnt,
    output reg  [15:0] pn2_cnt
);

    reg  [5:0]  d_rise_r = 6'd0;
    reg  [5:0]  d_fall_r = 6'd0;
    reg  [1:0]  f_r      = 2'b00;
    reg         r1_r     = 1'b0;

    wire [1:0]  f_s = {f_rise, f_fall};

    initial begin
        valid = 1'b0;
        ch1_i = 12'd0; ch1_q = 12'd0; ch2_i = 12'd0; ch2_q = 12'd0;
        frame_err = 1'b0; valid_seen = 1'b0;
        pn1_err = 1'b0; pn2_err = 1'b0; pn1_cnt = 16'd0; pn2_cnt = 16'd0;
    end

    always @(posedge clk) begin
        d_rise_r <= d_rise;
        d_fall_r <= d_fall;
        f_r      <= f_s;
        r1_r     <= r1_mode;
        valid    <= 1'b0;

        case ({r1_r, f_s, f_r})
        5'b0_11_11: begin
            ch1_i <= {d_rise_r, d_rise};
            ch1_q <= {d_fall_r, d_fall};
        end
        5'b0_00_00: begin
            ch2_i <= {d_rise_r, d_rise};
            ch2_q <= {d_fall_r, d_fall};
            valid <= 1'b1;
        end
        5'b1_00_11: begin
            ch1_i <= {d_rise_r, d_rise};
            ch1_q <= {d_fall_r, d_fall};
            ch2_i <= 12'd0;
            ch2_q <= 12'd0;
            valid <= 1'b1;
        end
        default: ;
        endcase
    end

    // ------------------------------------------------------------------
    // Flag e monitor PRBS
    // ------------------------------------------------------------------
    function [11:0] brev12;
        input [11:0] d;
        integer b;
        begin
            for (b = 0; b < 12; b = b + 1)
                brev12[b] = d[11 - b];
        end
    endfunction

    function [15:0] pn0;
        input [15:0] d;
        begin
            pn0 = {d[14:0], (^d[15:4]) ^ (^d[2:1])};
        end
    endfunction

    wire [11:0] q1r = brev12(ch1_q);
    wire [11:0] q2r = brev12(ch2_q);
    wire [15:0] s1  = {ch1_i, q1r[3:0]};
    wire [15:0] s2  = {ch2_i, q2r[3:0]};
    wire        m1  = (ch1_i[7:0] == q1r[11:4]);
    wire        m2  = (ch2_i[7:0] == q2r[11:4]);

    reg  [15:0] s1_prev = 16'd0;
    reg  [15:0] s2_prev = 16'd0;
    reg         chk     = 1'b0;     // un campione di storia disponibile
    reg         valid_d = 1'b0;
    reg         e1_p    = 1'b0;     // stadio 2: esito confronto da contare
    reg         e2_p    = 1'b0;
    reg         pn1_full = 1'b0;    // contatore a 16'hFFFF (registrato)
    reg         pn2_full = 1'b0;

    always @(posedge clk) begin
        valid_d <= valid;

        if (clear) begin
            frame_err  <= 1'b0;
            valid_seen <= 1'b0;
            pn1_err    <= 1'b0;
            pn2_err    <= 1'b0;
            pn1_cnt    <= 16'd0;
            pn2_cnt    <= 16'd0;
            chk        <= 1'b0;
            e1_p       <= 1'b0;
            e2_p       <= 1'b0;
            pn1_full   <= 1'b0;
            pn2_full   <= 1'b0;
        end else begin
            pn1_full <= (pn1_cnt == 16'hFFFF);
            pn2_full <= (pn2_cnt == 16'hFFFF);
            if (f_s[1] ^ f_s[0])
                frame_err <= 1'b1;

            // stadio 1: confronto, esito registrato
            e1_p <= 1'b0;
            e2_p <= 1'b0;
            if (valid_d) begin
                valid_seen <= 1'b1;
                s1_prev    <= s1;
                s2_prev    <= s2;
                chk        <= 1'b1;
                if (chk) begin
                    e1_p <= (!m1 || s1 != pn0(s1_prev));
                    e2_p <= (!r1_r && (!m2 || s2 != pn0(s2_prev)));
                end
            end

            // stadio 2: flag e contatori saturanti
            if (e1_p) begin
                pn1_err <= 1'b1;
                if (!pn1_full) pn1_cnt <= pn1_cnt + 16'd1;
            end
            if (e2_p) begin
                pn2_err <= 1'b1;
                if (!pn2_full) pn2_cnt <= pn2_cnt + 16'd1;
            end
        end
    end

endmodule
