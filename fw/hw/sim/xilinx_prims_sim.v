// xilinx_prims_sim.v — modelli comportamentali minimi delle primitive 7-series
// usate nel progetto, solo per simulazione con Icarus Verilog.
`timescale 1ns / 1ps

module BUFG (input I, output O);
    assign O = I;
endmodule

// BUFGCE: CE campionato a clock basso (latch), uscita = I and CE latched: senza impulsi spuri
module BUFGCE (input I, input CE, output O);
    reg ce_l = 1'b0;
    always @(*) if (!I) ce_l = CE;
    assign O = I & ce_l;
endmodule

module IBUFDS #(parameter DIFF_TERM = "FALSE", parameter IOSTANDARD = "DEFAULT")
              (input I, input IB, output O);
    assign O = I;
endmodule

module OBUFDS #(parameter IOSTANDARD = "DEFAULT") (input I, output O, output OB);
    assign O  = I;
    assign OB = ~I;
endmodule

module IOBUF (inout IO, input I, input T, output O);
    assign IO = T ? 1'bz : I;
    assign O  = IO;
endmodule

// IDDR SAME_EDGE_PIPELINED: a ogni fronte di salita Q1 = dato del fronte di salita
// precedente, Q2 = dato del fronte di discesa successivo a quello.
module IDDR #(parameter DDR_CLK_EDGE = "SAME_EDGE_PIPELINED",
              parameter INIT_Q1 = 1'b0, parameter INIT_Q2 = 1'b0,
              parameter SRTYPE = "SYNC")
            (input C, input CE, input D, input R, input S,
             output reg Q1, output reg Q2);
    reg r = 1'b0, f = 1'b0;
    initial begin Q1 = INIT_Q1; Q2 = INIT_Q2; end
    always @(posedge C) r <= D;
    always @(negedge C) f <= D;
    always @(posedge C) begin Q1 <= r; Q2 <= f; end
endmodule

// ODDR SAME_EDGE: D1 e D2 campionati sul fronte di salita, Q = D1 nel semiperiodo
// alto, D2 nel semiperiodo basso.
module ODDR #(parameter DDR_CLK_EDGE = "SAME_EDGE", parameter INIT = 1'b0,
              parameter SRTYPE = "SYNC")
            (input C, input CE, input D1, input D2, input R, input S, output Q);
    reg d1 = INIT, d2 = INIT;
    always @(posedge C) begin d1 <= D1; d2 <= D2; end
    assign Q = C ? d1 : d2;
endmodule
