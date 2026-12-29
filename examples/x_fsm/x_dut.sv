`timescale 1ns/1ps
module x_dut (
  input  wire       clk,
  input  wire       en,
  input  wire [7:0] din,
  output reg  [7:0] dout,
  output reg  [7:0] mid
);
  reg [7:0] uninit;
  always @(posedge clk) begin
    if (en) uninit <= din;
    mid  <= uninit + 8'h01;
    dout <= mid;
  end
endmodule
