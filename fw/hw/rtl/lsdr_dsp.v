// lsdr_dsp.v - blocco DSP completo: registri (pagina 0x02000), router dei punti di prelievo
// (pagina 0x03000), catena DDC (dominio l_clk), memoria di cattura (0x10000-0x1FFFF) e
// attraversamento clk <-> l_clk.
//
// Registri (offset nella pagina, accesso a 32 bit):
//   0x000 ID        RO  0x44535030 "DSP0"
//   0x004 VERSION   RO  0x00000003 (2: CAP_SRC sostituito dal router; 3: solo CH1, bit CTRL[2] ignorato)
//   0x008 CAPS      RO  [7:0] tap FIR  [8] semibanda presente  [23:16] log2 profondita' cattura  [31:24] stadi CIC
//   0x00C CTRL      RW  [0] abilita  [1] semibanda attivo  [2] (riservato: era il canale d'ingresso, ora sempre CH1)
//   0x010 APPLY     WO  [0]=1: applica la configurazione (reset della catena, ricarica FIR, poi riparte se abilitata)
//   0x014 STATUS    RO  [0] catena in funzione  [1] APPLY in corso  [4:2] saturazioni {semibanda, FIR, CIC} (persistenti
//                       fino al prossimo APPLY)
//   0x020 NCO_INC   RW  incremento di fase (f_nco = inc * fs / 2^32)
//   0x024 NCO_POFF  RW  offset di fase
//   0x028 CIC_RM1   RW  [12:0] R-1
//   0x02C CIC_SH    RW  [6:0] shift di scala
//   0x030 CIC_C     RW  [17:0] costante di scala
//   0x040 CAP_CTRL  WO  [0] avvia cattura (dopo l'avvio al primo campione valido del punto scelto)
//   0x044 CAP_LEN   RW  campioni (1..8192)
//   0x048 (libero: era CAP_SRC; la sorgente della cattura e' DST_SEL_0 del router)
//   0x04C CAP_STAT  RO  [0] cattura in corso
//   0x080+4k COEF_k RW  coefficiente FIR k (k = 0..14), 18 bit con segno, Q2.16 (65536 = 1.0)
//   0xFF8, 0xFFC RO VERSION e CAPS (posizione comune a tutte le pagine, passo 6)
// Memoria di cattura: campione n (0..8191) a 0x10000 + 8n = I (24 bit con segno, esteso a 32), +4 = Q.
// Le modifiche ai registri di configurazione hanno effetto solo dopo APPLY.
//
// Router (pagina 0x03000):
//   0x000 ID          RO  0x52545230 "RTR0"
//   0x004 VERSION     RO  2  (2: sorgente 2 assente)
//   0x008 CAPS        RO  [4:0] numero sorgenti (7)  [10:8] numero destinazioni - 1 (7 = 8 posti)
//   0x00C SRC_PRESENT RO  bit k = sorgente k presente
//   0xFF8, 0xFFC      RO  VERSION e CAPS (posizione comune a tutte le pagine, passo 6)
//   0x010 DST_PRESENT RO  bit d = destinazione d presente (0x7: cattura, FFT, streaming)
//   0x040+4d DST_SEL_d RW [4:0] sorgente della destinazione d (d = 0..7)
// Sorgenti: 0 nessuna, 1 RX CH1 grezzo (x2048), 2 riservata (era RX CH2 grezzo), 3 uscita mixer,
//           4 uscita CIC, 5 uscita FIR, 6 uscita finale. Destinazioni: 0 cattura (reset: 6),
//           1 FFT (reset: 0, applicata con l'APPLY dell'FFT), 2 streaming (applicata con l'APPLY dello streaming).
// La cattura legge DST_SEL_0 all'avvio (CAP_CTRL) e parte dopo lo svuotamento del router.
`timescale 1ns / 1ps
module lsdr_dsp (
    input  wire        clk,
    input  wire        rstn,
    input  wire [18:0] bus_addr,
    input  wire [31:0] bus_wdata,
    input  wire        bus_wr,
    input  wire        bus_rd,
    output wire        bus_ack,
    output wire [31:0] bus_rdata,

    input  wire               l_clk,
    input  wire               rx_valid,
    input  wire signed [11:0] rx1_i, rx1_q, rx2_i, rx2_q,

    // streaming verso la DDR (AXI3 master, sola scrittura, dominio clk)
    output wire [31:0] m_awaddr,
    output wire [3:0]  m_awlen,
    output wire        m_awvalid,
    input  wire        m_awready,
    output wire [63:0] m_wdata,
    output wire        m_wlast,
    output wire        m_wvalid,
    input  wire        m_wready,
    input  wire [1:0]  m_bresp,
    input  wire        m_bvalid,
    output wire        m_bready
);
    localparam NTAPS = 15;
    localparam CAP_DEPTH = 8192;

    localparam NSRC = 7, NDST_SLOTS = 8;
    wire sel_reg = (bus_addr[18:12] == 7'h02);
    wire sel_rtr = (bus_addr[18:12] == 7'h03);
    wire sel_ram = (bus_addr[18:16] == 3'b001);

    // risposte del blocco DSP/router (d_*) e dell'FFT (f_*)
    reg         d_ack;
    reg  [31:0] d_rdata;
    wire        f_ack, s_ack;
    wire [31:0] f_rdata, s_rdata;
    assign bus_ack   = d_ack | f_ack | s_ack;
    assign bus_rdata = f_ack ? f_rdata : s_ack ? s_rdata : d_rdata;
    wire [9:0] idx = bus_addr[11:2];

    // ==================================================================
    // Dominio clk: registri
    // ==================================================================
    reg        r_en = 1'b0, r_hb = 1'b1, r_ch = 1'b0;
    reg [31:0] r_inc = 32'd0, r_poff = 32'd0;
    reg [12:0] r_rm1 = 13'd0;
    reg [6:0]  r_sh = 7'd0;
    reg [17:0] r_c = 18'h20000;
    reg [13:0] r_len = 14'd8192;
    reg [4:0]  r_sel [0:NDST_SLOTS-1];
    reg signed [17:0] fir_c [0:NTAPS-1];
    reg        apply_tog = 1'b0, arm_tog = 1'b0;
    integer i0;
    initial begin
        for (i0 = 0; i0 < NTAPS; i0 = i0 + 1) fir_c[i0] = 18'sd0;
        fir_c[0] = 18'sd65536;
        for (i0 = 0; i0 < NDST_SLOTS; i0 = i0 + 1) r_sel[i0] = 5'd0;
        r_sel[0] = 5'd6;
    end

    wire        l_apply_done, l_cap_done, l_running;
    wire [2:0]  l_ovf;
    (* ASYNC_REG = "TRUE" *) reg [2:0] adone_s = 3'd0, cdone_s = 3'd0;
    (* ASYNC_REG = "TRUE" *) reg [4:0] st_m = 5'd0, st_s = 5'd0;
    always @(posedge clk) begin
        adone_s <= {adone_s[1:0], l_apply_done};
        cdone_s <= {cdone_s[1:0], l_cap_done};
        st_m    <= {l_ovf, 1'b0, l_running};
        st_s    <= st_m;
    end
    wire apply_busy = (apply_tog != adone_s[2]);
    wire cap_busy   = (arm_tog   != cdone_s[2]);

    reg  [12:0] ram_raddr;
    reg         ram_half;
    reg  [1:0]  ram_rd_pipe = 2'b00;
    wire [47:0] ram_q;

    always @(posedge clk) begin
        if (!rstn) begin
            d_ack <= 1'b0; d_rdata <= 32'd0; ram_rd_pipe <= 2'b00;
            r_en <= 1'b0; r_hb <= 1'b1; r_ch <= 1'b0;
            r_inc <= 32'd0; r_poff <= 32'd0; r_rm1 <= 13'd0; r_sh <= 7'd0; r_c <= 18'h20000;
            r_len <= 14'd8192;
            for (i0 = 0; i0 < NDST_SLOTS; i0 = i0 + 1) r_sel[i0] <= (i0 == 0) ? 5'd6 : 5'd0;
            for (i0 = 0; i0 < NTAPS; i0 = i0 + 1) fir_c[i0] <= (i0 == 0) ? 18'sd65536 : 18'sd0;
        end else begin
            d_ack       <= 1'b0;
            ram_rd_pipe <= {ram_rd_pipe[0], 1'b0};

            if (bus_wr && sel_reg) begin
                d_ack <= 1'b1;
                case (idx)
                10'h003: begin r_en <= bus_wdata[0]; r_hb <= bus_wdata[1]; r_ch <= bus_wdata[2]; end
                10'h004: if (bus_wdata[0]) apply_tog <= ~apply_tog;
                10'h008: r_inc  <= bus_wdata;
                10'h009: r_poff <= bus_wdata;
                10'h00A: r_rm1  <= bus_wdata[12:0];
                10'h00B: r_sh   <= bus_wdata[6:0];
                10'h00C: r_c    <= bus_wdata[17:0];
                10'h010: if (bus_wdata[0] && !cap_busy) arm_tog <= ~arm_tog;
                10'h011: r_len  <= (bus_wdata == 32'd0) ? 14'd1 :
                                   (bus_wdata > CAP_DEPTH) ? CAP_DEPTH[13:0] : bus_wdata[13:0];
                default: if (idx >= 10'h020 && idx < 10'h020 + NTAPS) fir_c[idx - 10'h020] <= bus_wdata[17:0];
                endcase
            end

            if (bus_wr && sel_rtr) begin
                d_ack <= 1'b1;
                if (idx >= 10'h010 && idx < 10'h010 + NDST_SLOTS) r_sel[idx[2:0]] <= bus_wdata[4:0];
            end

            if (bus_rd) begin
                if (sel_rtr) begin
                    d_ack <= 1'b1;
                    case (idx)
                    10'h000: d_rdata <= 32'h52545230;
                    10'h001: d_rdata <= 32'h00000002;
                    10'h002: d_rdata <= {21'd0, 3'd7, 3'd0, 5'd7};       // NDST_SLOTS-1, NSRC
                    10'h003: d_rdata <= ((32'd1 << NSRC) - 32'd1) & ~32'd4;   // sorgente 2 assente
                    10'h004: d_rdata <= 32'h00000007;         // cattura, FFT, streaming
                    10'h3FE: d_rdata <= 32'h00000002;
                    10'h3FF: d_rdata <= {21'd0, 3'd7, 3'd0, 5'd7};
                    default: d_rdata <= (idx >= 10'h010 && idx < 10'h010 + NDST_SLOTS) ?
                                          {27'd0, r_sel[idx[2:0]]} : 32'd0;
                    endcase
                end else if (sel_ram) begin
                    ram_raddr   <= bus_addr[15:3];
                    ram_half    <= bus_addr[2];
                    ram_rd_pipe <= 2'b01;
                end else if (sel_reg) begin
                    d_ack <= 1'b1;
                    case (idx)
                    10'h000: d_rdata <= 32'h44535030;
                    10'h001: d_rdata <= 32'h00000003;
                    10'h002: d_rdata <= {8'd5, 8'd13, 7'd0, 1'b1, 8'd15};
                    10'h3FE: d_rdata <= 32'h00000003;
                    10'h3FF: d_rdata <= {8'd5, 8'd13, 7'd0, 1'b1, 8'd15};
                    10'h003: d_rdata <= {29'd0, r_ch, r_hb, r_en};
                    10'h005: d_rdata <= {27'd0, st_s[4:2], apply_busy, st_s[0]};
                    10'h008: d_rdata <= r_inc;
                    10'h009: d_rdata <= r_poff;
                    10'h00A: d_rdata <= {19'd0, r_rm1};
                    10'h00B: d_rdata <= {25'd0, r_sh};
                    10'h00C: d_rdata <= {14'd0, r_c};
                    10'h011: d_rdata <= {18'd0, r_len};
                    10'h013: d_rdata <= {31'd0, cap_busy};
                    default: begin
                        if (idx >= 10'h020 && idx < 10'h020 + NTAPS)
                            d_rdata <= {{14{fir_c[idx - 10'h020][17]}}, fir_c[idx - 10'h020]};
                        else
                            d_rdata <= 32'd0;
                    end
                    endcase
                end
            end

            if (ram_rd_pipe[1]) begin
                d_ack   <= 1'b1;
                d_rdata <= ram_half ? {{8{ram_q[23]}}, ram_q[23:0]} : {{8{ram_q[47]}}, ram_q[47:24]};
            end
        end
    end

    // ==================================================================
    // Dominio l_clk: applicazione della configurazione e catena DDC
    // ==================================================================
    (* ASYNC_REG = "TRUE" *) reg [2:0] apply_s = 3'd0, arm_s = 3'd0;
    reg        apply_seen = 1'b0, arm_seen = 1'b0;
    reg        apply_done_tog = 1'b0, cap_done_tog = 1'b0;
    reg        l_en = 1'b0, l_hb = 1'b1, l_ch = 1'b0;
    reg [31:0] l_inc = 32'd0, l_poff = 32'd0;
    reg [12:0] l_rm1 = 13'd0;
    reg [6:0]  l_sh = 7'd0;
    reg [17:0] l_c = 18'h20000;
    reg        ddc_rstn = 1'b0;
    reg        fir_we = 1'b0;
    reg [5:0]  fir_addr = 6'd0;
    reg signed [17:0] fir_data = 18'sd0;
    reg [1:0]  fsm = 2'd0;
    reg [5:0]  fcnt = 6'd0;
    reg [2:0]  ovf_sticky = 3'd0;
    reg signed [17:0] lc [0:NTAPS-1];     // copia dei coefficienti nel dominio l_clk (registro a scorrimento)
    integer i1;

    assign l_apply_done = apply_done_tog;
    assign l_cap_done   = cap_done_tog;
    assign l_running    = ddc_rstn;
    assign l_ovf        = ovf_sticky;

    wire [2:0] ddc_ovf;
    wire        o_v, m_v, c_v, f_v;
    wire signed [23:0] o_i, o_q, m_i, m_q, c_i, c_q, f_i, f_q;

    always @(posedge l_clk) begin
        apply_s <= {apply_s[1:0], apply_tog};
        arm_s   <= {arm_s[1:0], arm_tog};
        fir_we  <= 1'b0;
        if (ddc_rstn) ovf_sticky <= ovf_sticky | ddc_ovf;
        case (fsm)
        2'd0: if (apply_s[2] != apply_seen) begin            // nuova configurazione
                  apply_seen <= apply_s[2];
                  l_en <= r_en; l_hb <= r_hb; l_ch <= r_ch;
                  l_inc <= r_inc; l_poff <= r_poff; l_rm1 <= r_rm1; l_sh <= r_sh; l_c <= r_c;
                  ddc_rstn <= 1'b0;
                  ovf_sticky <= 3'd0;
                  for (i1 = 0; i1 < NTAPS; i1 = i1 + 1) lc[i1] <= fir_c[i1];
                  fcnt <= 6'd0;
                  fsm  <= 2'd1;
              end
        2'd1: begin                                           // reset della catena (>= 16 cicli)
                  fcnt <= fcnt + 6'd1;
                  if (fcnt == 6'd31) begin fcnt <= 6'd0; fsm <= 2'd2; end
              end
        2'd2: begin                                           // ricarica dei coefficienti FIR
                  fir_we   <= 1'b1;
                  fir_addr <= fcnt;
                  fir_data <= lc[0];                   // scorrimento: nessun multiplexer
                  for (i1 = 0; i1 < NTAPS-1; i1 = i1 + 1) lc[i1] <= lc[i1+1];
                  fcnt     <= fcnt + 6'd1;
                  if (fcnt == NTAPS - 1) begin fcnt <= 6'd0; fsm <= 2'd3; end
              end
        2'd3: begin                                           // fine: riparte se abilitata, quando il FIR usa
                  fcnt <= fcnt + 6'd1;                        // gia' tutti i coefficienti (>= 4 cicli)
                  if (fcnt == 6'd7) begin
                      ddc_rstn <= l_en;
                      apply_done_tog <= apply_seen;
                      fsm <= 2'd0;
                  end
              end
        endcase
    end

    lsdr_dsp_ddc i_ddc (
        .clk(l_clk), .rstn(ddc_rstn),
        .cfg_nco_inc(l_inc), .cfg_nco_poff(l_poff),
        .cfg_cic_rm1(l_rm1), .cfg_cic_sh(l_sh), .cfg_cic_c(l_c),
        .cfg_hb_en(l_hb),
        .cfg_fir_we(fir_we), .cfg_fir_addr(fir_addr), .cfg_fir_data(fir_data),
        .in_valid(rx_valid),
        .in_i(rx1_i), .in_q(rx1_q),
        .out_valid(o_v), .out_i(o_i), .out_q(o_q),
        .mix_valid(m_v), .mix_i(m_i), .mix_q(m_q),
        .cic_valid(c_v), .cic_i(c_i), .cic_q(c_q),
        .fir_valid(f_v), .fir_i(f_i), .fir_q(f_q),
        .ovf(ddc_ovf)
    );

    // ---------------- router ----------------
    // RX grezzi portati a 24 bit con la scala dell'uscita del mixer (x2048), registrati
    reg        raw_v = 1'b0;
    reg [47:0] raw1 = 48'd0;
    always @(posedge l_clk) begin
        raw_v <= rx_valid;
        raw1  <= {rx1_i[11], rx1_i, 11'd0, rx1_q[11], rx1_q, 11'd0};
    end

    reg  [4:0]  l_sel0 = 5'd6;
    wire [4:0]  l_sel1, l_sel2;
    wire        rt_v, ft_v, st_v2;
    wire [47:0] rt_d, ft_d, st_d2;
    lsdr_route #(.NSRC(NSRC), .NDST(3)) i_route (
        .clk       (l_clk),
        .src_valid ({o_v, f_v, c_v, m_v, 1'b0, raw_v, 1'b0}),
        .src_data  ({o_i, o_q, f_i, f_q, c_i, c_q, m_i, m_q, 48'd0, raw1, 48'd0}),
        .sel       ({l_sel2, l_sel1, l_sel0}),
        .dst_valid ({st_v2, ft_v, rt_v}),
        .dst_data  ({st_d2, ft_d, rt_d})
    );

    // ---------------- FFT (destinazione 1) ----------------
    wire        fclk, fce, tr_v, tr_first, tr_last;
    wire [12:0] tr_ad;
    wire [15:0] tr_d, tr_n;
    wire [2:0]  tr_mode;
    wire [31:0] tr_blk;
    wire [3:0]  tr_l2n;
    lsdr_fft i_fft (
        .clk       (clk),
        .rstn      (rstn),
        .bus_addr  (bus_addr),
        .bus_wdata (bus_wdata),
        .bus_wr    (bus_wr),
        .bus_rd    (bus_rd),
        .bus_ack   (f_ack),
        .bus_rdata (f_rdata),
        .rsel      (r_sel[1]),
        .l_rsel    (l_sel1),
        .l_clk     (l_clk),
        .s_valid   (ft_v),
        .s_data    (ft_d),
        .fclk_o    (fclk),
        .fce_o     (fce),
        .st_v      (tr_v),
        .st_first  (tr_first),
        .st_last   (tr_last),
        .st_ad     (tr_ad),
        .st_d      (tr_d),
        .st_n      (tr_n),
        .st_mode   (tr_mode),
        .st_blk    (tr_blk),
        .st_l2n    (tr_l2n)
    );

    // ---------------- streaming (destinazione 2 e tracce) ----------------
    lsdr_stream i_stream (
        .clk       (clk),
        .rstn      (rstn),
        .bus_addr  (bus_addr),
        .bus_wdata (bus_wdata),
        .bus_wr    (bus_wr),
        .bus_rd    (bus_rd),
        .bus_ack   (s_ack),
        .bus_rdata (s_rdata),
        .rsel      (r_sel[2]),
        .l_rsel    (l_sel2),
        .l_clk     (l_clk),
        .s_valid   (st_v2),
        .s_data    (st_d2),
        .fclk      (fclk),
        .fce       (fce),
        .t_v       (tr_v),
        .t_first   (tr_first),
        .t_last    (tr_last),
        .t_ad      (tr_ad),
        .t_d       (tr_d),
        .t_n       (tr_n),
        .t_mode    (tr_mode),
        .t_blk     (tr_blk),
        .t_l2n     (tr_l2n),
        .m_awaddr  (m_awaddr),
        .m_awlen   (m_awlen),
        .m_awvalid (m_awvalid),
        .m_awready (m_awready),
        .m_wdata   (m_wdata),
        .m_wlast   (m_wlast),
        .m_wvalid  (m_wvalid),
        .m_wready  (m_wready),
        .m_bresp   (m_bresp),
        .m_bvalid  (m_bvalid),
        .m_bready  (m_bready)
    );

    // ---------------- cattura (destinazione 0) ----------------
    (* ram_style = "block" *) reg [47:0] cap_mem [0:CAP_DEPTH-1];
    reg [13:0] l_len = 14'd8192;
    reg        cap_active = 1'b0;
    reg [2:0]  cap_wait = 3'd0;           // svuotamento del router dopo il cambio di sorgente
    reg [12:0] cap_waddr = 13'd0;
    reg [13:0] cap_left = 14'd0;
    reg        sv_r = 1'b0;               // ingresso della cattura registrato
    reg [47:0] sd_r;
    reg [47:0] ram_q_r;

    always @(posedge l_clk) begin
        sv_r <= rt_v & cap_active;           // esclude i campioni precedenti all'armo
        sd_r <= rt_d;
    end

    always @(posedge l_clk) begin
        if (cap_wait != 3'd0) begin
            cap_wait <= cap_wait - 3'd1;
            if (cap_wait == 3'd1) cap_active <= 1'b1;
        end else if (!cap_active) begin
            if (arm_s[2] != arm_seen) begin
                arm_seen   <= arm_s[2];
                l_sel0     <= r_sel[0];
                l_len      <= r_len;
                cap_wait   <= 3'd4;          // latenza del router (2) + margine
                cap_waddr  <= 13'd0;
                cap_left   <= r_len;
            end
        end else if (sv_r) begin
            cap_mem[cap_waddr] <= sd_r;
            cap_waddr <= cap_waddr + 13'd1;
            cap_left  <= cap_left - 14'd1;
            if (cap_left == 14'd1) begin
                cap_active   <= 1'b0;
                cap_done_tog <= arm_seen;
            end
        end
    end

    always @(posedge clk)
        ram_q_r <= cap_mem[ram_raddr];
    assign ram_q = ram_q_r;
endmodule
