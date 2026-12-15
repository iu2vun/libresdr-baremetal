// tb_txdma.v - lsdr_txdma da solo con un modello AXI di lettura (latenza e pause casuali).
// Parametri: +mode= +fmt8= +len=<byte> +n=<campioni da leggere> +gap=<cicli l_clk tra due prelievi, >=1> +step=<byte per volta (modo 2)>
// Controlla che i campioni escano nell'ordine atteso (dati = funzione dell'indice), che nel modo 2 non si legga oltre prod.
`timescale 1ns / 1ps
module tb_txdma;
    reg clk = 0, l_clk = 0;
    always #5 clk = ~clk;
    always #4.069 l_clk = ~l_clk;
    reg rstn = 0;
    reg en = 0, fmt8 = 0;
    reg [1:0] mode = 0;
    reg [31:0] base = 32'h2C000000, len = 4096, prod = 0;
    wire [31:0] cons;
    wire done, err, running;
    wire [15:0] starve;
    wire [31:0] araddr; wire arvalid; reg arready = 0;
    reg [63:0] rdata = 0; reg rlast = 0; reg rvalid = 0;
    reg src_rd = 0; wire src_valid; wire [47:0] src_data;

    lsdr_txdma dut (.clk(clk), .rstn(rstn), .en(en), .mode(mode), .fmt8(fmt8), .base(base), .len(len), .prod(prod),
        .cons(cons), .done(done), .err(err), .running(running), .starve_cnt(starve),
        .m_araddr(araddr), .m_arvalid(arvalid), .m_arready(arready), .m_rdata(rdata), .m_rlast(rlast),
        .m_rresp(2'b00), .m_rvalid(rvalid), .l_clk(l_clk), .src_rd(src_rd), .src_valid(src_valid), .src_data(src_data));

    // memoria: campione j (16+16): I = 3j+7, Q = ~(5j) (16 bit);  8+8: I = j+1, Q = ~j (8 bit)
    function [15:0] f_i16(input integer j); f_i16 = 3 * j + 7; endfunction
    function [15:0] f_q16(input integer j); f_q16 = ~(5 * j); endfunction
    function [7:0]  f_i8(input integer j);  f_i8 = j + 1; endfunction
    function [7:0]  f_q8(input integer j);  f_q8 = ~j; endfunction
    function [63:0] word(input integer w);
        integer j;
        begin
            if (fmt8) begin
                j = w * 4;
                word = {f_q8(j+3), f_i8(j+3), f_q8(j+2), f_i8(j+2), f_q8(j+1), f_i8(j+1), f_q8(j), f_i8(j)};
            end else begin
                j = w * 2;
                word = {f_q16(j+1), f_i16(j+1), f_q16(j), f_i16(j)};
            end
        end
    endfunction

    // modello AXI di lettura
    integer lat = 0, beats = 0, wbase = 0, nar = 0;
    reg [1:0] ast = 0;
    reg [31:0] a_lat;
    integer seed = 12345;
    always @(posedge clk) begin
        rvalid <= 0; rlast <= 0;
        case (ast)
        0: begin arready <= ($random(seed) & 3) != 0; if (arvalid && arready) begin
                arready <= 0; wbase = (araddr - base) / 8; beats = 0; lat = 3 + ($random(seed) & 15); ast <= 1; nar = nar + 1;
                if (araddr[11:0] + 128 > 4096) $display("ERRORE: burst attraversa i 4 KB (%h)", araddr);
                if (araddr[6:0] != 0) $display("ERRORE: indirizzo non allineato (%h)", araddr);
            end end
        1: begin arready <= 0; if (lat > 0) lat = lat - 1; else ast <= 2; end
        2: begin
            if (($random(seed) & 7) != 0) begin
                rvalid <= 1; rdata <= word(wbase + beats); rlast <= (beats == 15); beats = beats + 1;
                if (beats == 16) ast <= 0;
            end
        end
        endcase
    end

    // consumatore
    integer gap = 2, gc = 0, n = 1000, got = 0, errs = 0, S, k, exp_i, exp_q;
    reg run_c = 0;
    reg [15:0] gi, gq;
    wire [23:0] di = src_data[47:24], dq = src_data[23:0];
    always @(posedge l_clk) begin
        src_rd <= 0;
        if (run_c && src_valid && got < n) begin
            if (gc == 0) begin
                // il prelievo avviene su src_rd; il dato corrente e' valido ora, lo verifichiamo a src_rd
                src_rd <= 1; gc <= gap - 1;
            end else gc <= gc - 1;
        end
    end
    always @(posedge l_clk) if (src_rd && src_valid) begin
        k = got % S;
        if (fmt8) begin exp_i = {f_i8(k), 16'd0}; exp_q = {f_q8(k), 16'd0}; end
        else begin exp_i = {f_i16(k), 8'd0}; exp_q = {f_q16(k), 8'd0}; end
        if (di !== exp_i[23:0] || dq !== exp_q[23:0]) begin
            if (errs < 5) $display("ERRORE campione %0d: I=%h Q=%h atteso %h %h", got, di, dq, exp_i[23:0], exp_q[23:0]);
            errs = errs + 1;
        end
        got = got + 1;
    end

    integer step = 512, mx = 0;
    initial begin
        if (!$value$plusargs("mode=%d", mode)) mode = 0;
        if (!$value$plusargs("fmt8=%d", fmt8)) fmt8 = 0;
        if (!$value$plusargs("len=%d", len)) len = 4096;
        if (!$value$plusargs("n=%d", n)) n = 1000;
        if (!$value$plusargs("gap=%d", gap)) gap = 2;
        if (!$value$plusargs("step=%d", step)) step = 512;
        S = fmt8 ? len / 2 : len / 4;
        repeat (10) @(posedge clk); rstn <= 1; repeat (5) @(posedge clk);
        if (mode == 2) prod = step;
        en <= 1;
        repeat (60) @(posedge clk);
        run_c <= 1;
        if (mode == 2) begin
            // il firmware rende disponibili 'step' byte alla volta, mai oltre la capacita' del buffer
            while (got < n) begin
                repeat (50) @(posedge clk);
                if (prod - cons <= len - step) prod <= prod + step;
                if (prod - cons > mx) mx = prod - cons;
            end
        end else begin
            while (got < n && !(mode == 0 && done)) @(posedge clk);
            if (mode == 0) begin repeat (200) @(posedge clk); end
        end
        repeat (100) @(posedge clk);
        $display("campioni=%0d errori=%0d done=%0d err=%0d cons=%0d starve=%0d burst=%0d", got, errs, done, err, cons, starve, nar);
        $display("RISULTATO %s", (errs == 0 && !err && ((mode == 0) ? (got == S) : (got >= n))) ? "OK" : "KO");
        $finish;
    end
    initial begin #50000000; $display("TIMEOUT"); $finish; end
endmodule
