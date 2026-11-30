// lsdr_adif.v
// Interfaccia dati AD9363: registri (pagina 0x01000), buffer di cattura RX
// (0x20000-0x3FFFF), attraversamento domini clk (AXI) <-> l_clk (DATA_CLK).
//
// Registri (offset nella pagina):
//   0x000 ID        RO  0x41444946 "ADIF"
//   0x004 CTRL      RW  [0] r1_mode (1R1T)  [6:4] sorgente TX (0 zero, 1 tono, 2 PRBS, 3 loopback RX, 4 DUC)
//   0x008 STATUS    RO  [0] DATA_CLK presente  [1] errore frame  [2] campioni ricevuti
//                       [4] errore PRBS CH1  [5] errore PRBS CH2   (flag persistenti)
//   0x00C CLEAR     WO  [0] azzera flag e contatori
//   0x010 DCLK_KHZ  RO  frequenza DATA_CLK in kHz
//   0x014 PN1_CNT   RO  errori PRBS CH1 (saturato a 65535)
//   0x018 PN2_CNT   RO  errori PRBS CH2
//   0x020 TONE_INC  RW  incremento di fase NCO per campione (f = inc * fs / 2^32)
//   0x024 TONE_AMP  RW  [10:0] ampiezza tono (2047 = fondo scala)
//   0x030 CAP_CTRL  WO  [0] avvia cattura
//   0x034 CAP_LEN   RW  campioni da catturare (1..4096)
//   0x038 CAP_STAT  RO  [0] cattura in corso
//   0xFF8 VERSION   RO  3 (2: cattura a un canale da 4096 campioni, 1R1T predefinito; 3: sorgente TX 4 = DUC)
//   0xFFC CAPS      RO  [0] 1R1T  [1] 2R2T (fino a 30,72 MS/s)  [6:2] sorgenti TX (zero, tono, PRBS,
//                       loopback, DUC)  [15:8] log2 profondita' cattura  [19:16] canali catturati
//
// Memoria di cattura (solo canale 1, da 4096 campioni per risparmiare BRAM): campione n (0..4095)
//   0x20000 + 8n     {I1, Q1}  (16 bit ciascuno, estesi in segno)
//   0x20000 + 8n + 4 0 (il canale 2 non viene piu' catturato)

`timescale 1ns / 1ps

module lsdr_adif #(
    parameter CLK_HZ = 100_000_000
) (
    input  wire        clk,
    input  wire        rstn,

    input  wire [17:0] bus_addr,
    input  wire [31:0] bus_wdata,
    input  wire        bus_wr,
    input  wire        bus_rd,
    output reg         bus_ack,
    output reg  [31:0] bus_rdata,

    // pin LVDS AD9363
    input  wire        rx_clk_in_p,
    input  wire        rx_clk_in_n,
    input  wire        rx_frame_in_p,
    input  wire        rx_frame_in_n,
    input  wire [5:0]  rx_data_in_p,
    input  wire [5:0]  rx_data_in_n,
    output wire        tx_clk_out_p,
    output wire        tx_clk_out_n,
    output wire        tx_frame_out_p,
    output wire        tx_frame_out_n,
    output wire [5:0]  tx_data_out_p,
    output wire [5:0]  tx_data_out_n,

    // flusso campioni verso la catena DSP (dominio l_clk)
    output wire        l_clk,
    output wire        rx_valid,
    output wire [11:0] rx1_i, rx1_q, rx2_i, rx2_q,

    // campioni della DUC (lsdr_tx), dominio l_clk
    input  wire [11:0] duc_i,
    input  wire [11:0] duc_q,
    output wire        duc_req
);

    localparam CAP_DEPTH = 4096;
    localparam GATE_1MS  = CLK_HZ / 1000;

    // ==================================================================
    // Dominio clk: registri
    // ==================================================================
    reg  [31:0] r_ctrl     = 32'd1;
    reg  [31:0] r_tone_inc = 32'd0;
    reg  [10:0] r_tone_amp = 11'd1024;
    reg  [14:0] r_cap_len  = 15'd4096;
    reg         cfg_tog    = 1'b0;     // nuova configurazione
    reg         clr_tog    = 1'b0;     // azzeramento flag
    reg         arm_tog    = 1'b0;     // avvio cattura

    wire        l_done_tog;
    wire        l_frame_err, l_valid_seen, l_pn1_err, l_pn2_err;
    wire [15:0] l_pn1_cnt, l_pn2_cnt;

    (* ASYNC_REG = "TRUE" *) reg [2:0]  done_s;
    (* ASYNC_REG = "TRUE" *) reg [3:0]  flags_m, flags_s;
    (* ASYNC_REG = "TRUE" *) reg [31:0] pncnt_m, pncnt_s;

    always @(posedge clk) begin
        done_s  <= {done_s[1:0], l_done_tog};
        flags_m <= {l_pn2_err, l_pn1_err, l_valid_seen, l_frame_err};
        flags_s <= flags_m;
        pncnt_m <= {l_pn2_cnt, l_pn1_cnt};
        pncnt_s <= pncnt_m;
    end

    wire cap_busy = (arm_tog != done_s[2]);

    // ---------------- frequenza DATA_CLK ----------------
    reg  [15:0] l_cnt = 16'd0;
    reg  [15:0] l_cnt_g = 16'd0;
    (* ASYNC_REG = "TRUE" *) reg [15:0] cnt_g_m, cnt_g_s;
    reg  [15:0] cnt_cur, cnt_last;
    reg  [31:0] gate;
    reg  [31:0] dclk_khz;

    always @(posedge l_clk) begin
        l_cnt   <= l_cnt + 16'd1;
        l_cnt_g <= l_cnt ^ (l_cnt >> 1);
    end

    function [15:0] g2b;
        input [15:0] g;
        integer b;
        begin
            g2b[15] = g[15];
            for (b = 14; b >= 0; b = b - 1)
                g2b[b] = g2b[b+1] ^ g[b];
        end
    endfunction

    // il contatore Gray a 16 bit viene campionato a ogni ciclo di clk: tra due
    // campioni avanza di pochi passi, quindi le differenze sono sempre corrette;
    // le differenze si sommano su 1 ms -> frequenza in kHz
    reg  [31:0] acc;
    always @(posedge clk) begin
        cnt_g_m <= l_cnt_g;
        cnt_g_s <= cnt_g_m;
        cnt_cur <= g2b(cnt_g_s);
        if (!rstn) begin
            gate     <= 32'd0;
            acc      <= 32'd0;
            cnt_last <= 16'd0;
            dclk_khz <= 32'd0;
        end else begin
            acc      <= acc + {16'd0, (cnt_cur - cnt_last)};
            cnt_last <= cnt_cur;
            if (gate == GATE_1MS - 1) begin
                gate     <= 32'd0;
                dclk_khz <= acc + {16'd0, (cnt_cur - cnt_last)};
                acc      <= 32'd0;
            end else begin
                gate <= gate + 32'd1;
            end
        end
    end

    // ---------------- bus ----------------
    reg  [11:0] ram_raddr;
    reg         ram_half;
    reg  [1:0]  ram_rd_pipe;
    wire [23:0] ram_q;

    always @(posedge clk) begin
        if (!rstn) begin
            bus_ack     <= 1'b0;
            bus_rdata   <= 32'd0;
            ram_rd_pipe <= 2'b00;
            r_ctrl      <= 32'd1;           // 1R1T di default
            r_tone_inc  <= 32'd0;
            r_tone_amp  <= 11'd1024;
            r_cap_len   <= 15'd4096;
        end else begin
            bus_ack     <= 1'b0;
            ram_rd_pipe <= {ram_rd_pipe[0], 1'b0};

            if (bus_wr) begin
                bus_ack <= 1'b1;
                if (!bus_addr[17]) begin
                    case (bus_addr[11:2])
                    10'h001: begin r_ctrl     <= bus_wdata;        cfg_tog <= ~cfg_tog; end
                    10'h003: if (bus_wdata[0]) clr_tog <= ~clr_tog;
                    10'h008: begin r_tone_inc <= bus_wdata;        cfg_tog <= ~cfg_tog; end
                    10'h009: begin r_tone_amp <= bus_wdata[10:0];  cfg_tog <= ~cfg_tog; end
                    10'h00C: if (bus_wdata[0] && !cap_busy) arm_tog <= ~arm_tog;
                    10'h00D: begin
                                 if (bus_wdata == 32'd0)              r_cap_len <= 15'd1;
                                 else if (bus_wdata > CAP_DEPTH)      r_cap_len <= CAP_DEPTH;
                                 else                                  r_cap_len <= bus_wdata[14:0];
                                 cfg_tog <= ~cfg_tog;
                             end
                    default: ;
                    endcase
                end
            end

            if (bus_rd) begin
                if (bus_addr[17]) begin
                    ram_raddr   <= bus_addr[14:3];
                    ram_half    <= bus_addr[2];
                    ram_rd_pipe <= 2'b01;
                end else begin
                    bus_ack <= 1'b1;
                    case (bus_addr[11:2])
                    10'h000: bus_rdata <= 32'h41444946;
                    10'h001: bus_rdata <= r_ctrl;
                    10'h002: bus_rdata <= {26'd0, flags_s[3], flags_s[2], 1'b0,
                                           flags_s[1], flags_s[0], (dclk_khz > 32'd1000)};
                    10'h004: bus_rdata <= dclk_khz;
                    10'h005: bus_rdata <= {16'd0, pncnt_s[15:0]};
                    10'h006: bus_rdata <= {16'd0, pncnt_s[31:16]};
                    10'h008: bus_rdata <= r_tone_inc;
                    10'h009: bus_rdata <= {21'd0, r_tone_amp};
                    10'h00D: bus_rdata <= {17'd0, r_cap_len};
                    10'h00E: bus_rdata <= {31'd0, cap_busy};
                    10'h3FE: bus_rdata <= 32'h00000003;
                    10'h3FF: bus_rdata <= {12'd0, 4'd1, 8'd12, 1'b0, 5'h1F, 2'b11};
                    default: bus_rdata <= 32'hDEAD_BEEF;
                    endcase
                end
            end

            if (ram_rd_pipe[1]) begin
                bus_ack   <= 1'b1;
                bus_rdata <= ram_half ? 32'd0
                                      : {{4{ram_q[23]}}, ram_q[23:12], {4{ram_q[11]}}, ram_q[11:0]};
            end
        end
    end

    // ==================================================================
    // Dominio l_clk
    // ==================================================================
    (* ASYNC_REG = "TRUE" *) reg [2:0] cfg_s = 3'd0, clr_s = 3'd0, arm_s = 3'd0;
    reg        l_r1 = 1'b1;
    reg [2:0]  l_src = 3'd0;
    reg [31:0] l_tone_inc = 32'd0;
    reg [10:0] l_tone_amp = 11'd0;
    reg [14:0] l_cap_len = 15'd4096;
    reg [15:0] cfg_tick = 16'd0;

    always @(posedge l_clk) begin
        cfg_s    <= {cfg_s[1:0], cfg_tog};
        clr_s    <= {clr_s[1:0], clr_tog};
        arm_s    <= {arm_s[1:0], arm_tog};
        cfg_tick <= cfg_tick + 16'd1;
        // aggiornamento su cambio configurazione e periodico (nel caso il
        // DATA_CLK sia partito dopo le scritture)
        if ((cfg_s[2] ^ cfg_s[1]) || cfg_tick == 16'd0) begin
            l_r1       <= r_ctrl[0];
            l_src      <= r_ctrl[6:4];
            l_tone_inc <= r_tone_inc;
            l_tone_amp <= r_tone_amp;
            l_cap_len  <= r_cap_len;
        end
    end

    wire       l_clear = clr_s[2] ^ clr_s[1];
    reg        l_arm   = 1'b0;            // impulso registrato (fanout alto verso la cattura)
    always @(posedge l_clk) l_arm <= arm_s[2] ^ arm_s[1];

    // ---------------- PHY ----------------
    wire [5:0] rx_d_rise, rx_d_fall, tx_d_rise, tx_d_fall;
    wire       rx_f_rise, rx_f_fall, tx_frame;

    lsdr_adif_phy i_phy (
        .rx_clk_in_p    (rx_clk_in_p),
        .rx_clk_in_n    (rx_clk_in_n),
        .rx_frame_in_p  (rx_frame_in_p),
        .rx_frame_in_n  (rx_frame_in_n),
        .rx_data_in_p   (rx_data_in_p),
        .rx_data_in_n   (rx_data_in_n),
        .tx_clk_out_p   (tx_clk_out_p),
        .tx_clk_out_n   (tx_clk_out_n),
        .tx_frame_out_p (tx_frame_out_p),
        .tx_frame_out_n (tx_frame_out_n),
        .tx_data_out_p  (tx_data_out_p),
        .tx_data_out_n  (tx_data_out_n),
        .l_clk          (l_clk),
        .rx_d_rise      (rx_d_rise),
        .rx_d_fall      (rx_d_fall),
        .rx_f_rise      (rx_f_rise),
        .rx_f_fall      (rx_f_fall),
        .tx_d_rise      (tx_d_rise),
        .tx_d_fall      (tx_d_fall),
        .tx_frame       (tx_frame)
    );

    lsdr_adif_rx i_rx (
        .clk        (l_clk),
        .r1_mode    (l_r1),
        .d_rise     (rx_d_rise),
        .d_fall     (rx_d_fall),
        .f_rise     (rx_f_rise),
        .f_fall     (rx_f_fall),
        .valid      (rx_valid),
        .ch1_i      (rx1_i),
        .ch1_q      (rx1_q),
        .ch2_i      (rx2_i),
        .ch2_q      (rx2_q),
        .clear      (l_clear),
        .frame_err  (l_frame_err),
        .valid_seen (l_valid_seen),
        .pn1_err    (l_pn1_err),
        .pn2_err    (l_pn2_err),
        .pn1_cnt    (l_pn1_cnt),
        .pn2_cnt    (l_pn2_cnt)
    );

    lsdr_adif_tx i_tx (
        .clk      (l_clk),
        .r1_mode  (l_r1),
        .src      (l_src),
        .tone_inc (l_tone_inc),
        .tone_amp (l_tone_amp),
        .rx1_i    (rx1_i),
        .rx1_q    (rx1_q),
        .rx2_i    (rx2_i),
        .rx2_q    (rx2_q),
        .duc_i    (duc_i),
        .duc_q    (duc_q),
        .duc_req  (duc_req),
        .d_rise   (tx_d_rise),
        .d_fall   (tx_d_fall),
        .frame    (tx_frame)
    );

    // ---------------- cattura ----------------
    (* ram_style = "block" *) reg [23:0] cap_mem [0:CAP_DEPTH-1];

    reg        cap_active = 1'b0;
    reg [11:0] cap_waddr  = 12'd0;
    reg [11:0] cap_left   = 12'd0;      // campioni ancora da scrivere dopo quello corrente
    reg        cap_last   = 1'b0;       // il campione corrente e' l'ultimo
    reg [11:0] l_cap_m1   = 12'd0;      // len-1, precalcolato (configurazione quasi statica)
    reg        done_tog   = 1'b0;
    reg [23:0] ram_q_r;

    assign l_done_tog = done_tog;

    always @(posedge l_clk)
        l_cap_m1 <= l_cap_len[11:0] - 12'd1;

    always @(posedge l_clk) begin
        if (l_arm) begin
            cap_active <= 1'b1;
            cap_waddr  <= 12'd0;
            cap_left   <= l_cap_m1;
            cap_last   <= (l_cap_m1 == 12'd0);
        end else if (cap_active && rx_valid) begin
            cap_mem[cap_waddr] <= {rx1_i, rx1_q};
            if (cap_last) begin
                cap_active <= 1'b0;
                done_tog   <= ~done_tog;
            end else begin
                cap_waddr <= cap_waddr + 12'd1;
                cap_left  <= cap_left - 12'd1;
                cap_last  <= (cap_left == 12'd1);
            end
        end
    end

    always @(posedge clk)
        ram_q_r <= cap_mem[ram_raddr];

    assign ram_q = ram_q_r;

endmodule
