`timescale 1ns/1ps
module fsm_tb_long;
  reg clk=0, rst_n=0, go=0;
  wire [1:0] state;
  integer i;
  always #5 clk = ~clk;
  fsm_test dut(.clk(clk), .rst_n(rst_n), .go(go), .state(state));
  initial begin
    $fsdbDumpfile("fsm_long.fsdb");
    $fsdbDumpvars(0, fsm_tb_long);
    #20 rst_n = 1;
    for (i = 0; i < 2000; i = i + 1) begin
      @(negedge clk);
      go = (i % 5 == 0);
    end
    #20 $finish;
  end
endmodule
