`timescale 1ns/1ps
module fsm_tb;
  reg clk=0, rst_n=0, go=0;
  wire [1:0] state;
  always #5 clk = ~clk;
  fsm_test dut(.clk(clk), .rst_n(rst_n), .go(go), .state(state));
  initial begin
    $fsdbDumpfile("fsm_wave.fsdb");
    $fsdbDumpvars(0, fsm_tb);
    #20 rst_n = 1;
    #10 go = 1;
    #20 go = 0;
    #40 go = 1;
    #10 go = 0;
    #40 $finish;
  end
endmodule
