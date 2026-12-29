`timescale 1ns/1ps
module x_tb;
  reg clk = 0, en = 0;
  reg [7:0] din = 8'h00;
  wire [7:0] dout, mid;
  always #5 clk = ~clk;
  x_dut dut(.clk(clk), .en(en), .din(din), .dout(dout), .mid(mid));
  initial begin
    $fsdbDumpfile("x_wave.fsdb");
    $fsdbDumpvars(0, x_tb);
    #10 en = 1; din = 8'hA5;
    #20 en = 0;
    #30 $finish;
  end
endmodule
