module fsm_test(input wire clk, input wire rst_n, input wire go, output reg [1:0] state);
  localparam [1:0] IDLE=2'd0, BUSY=2'd1, DONE=2'd2;
  always @(posedge clk or negedge rst_n) begin
    if (!rst_n) state <= IDLE;
    else begin
      case (state)
        IDLE: if (go) state <= BUSY;
        BUSY: state <= DONE;
        DONE: state <= IDLE;
        default: state <= IDLE;
      endcase
    end
  end
endmodule
