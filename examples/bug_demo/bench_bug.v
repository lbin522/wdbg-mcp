`timescale 1ns/1ps

// Controlled benchmark design for VCD vs FSDB experiments.
// Small enough to run quickly, but with wide/active buses so the dump format
// differences are visible.
module fifo_mem #(
    parameter DEPTH = 64,
    parameter WIDTH = 32
) (
    input  wire             clk,
    input  wire             rst_n,
    input  wire             wr_en,
    input  wire [5:0]       wr_ptr,
    input  wire [WIDTH-1:0] wr_data,
    input  wire             rd_en,
    input  wire [5:0]       rd_ptr,
    output reg  [WIDTH-1:0] rd_data
);
    reg [WIDTH-1:0] mem [0:DEPTH-1];

    always @(posedge clk) begin
        if (wr_en) mem[wr_ptr] <= wr_data;
    end

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n)      rd_data <= {WIDTH{1'b0}};
        else if (rd_en)  rd_data <= mem[rd_ptr];
    end
endmodule

module datapath (
    input  wire        clk,
    input  wire        rst_n,
    input  wire        in_valid,
    input  wire [31:0] in_data,
    input  wire [2:0]  op,
    output reg  [31:0] out_data,
    output reg         out_valid,
    output reg  [3:0]  state,
    output reg  [31:0] crc,
    output reg  [31:0] lfsr,
    output reg  [6:0]  wr_ptr,
    output reg  [6:0]  rd_ptr,
    output reg  [31:0] fifo_rd_data,
    output reg         fifo_wr_en,
    output reg         fifo_rd_en
);
    localparam [3:0] S_IDLE = 4'd0, S_WRITE = 4'd1, S_READ = 4'd2,
                     S_ROTATE = 4'd3, S_DRAIN = 4'd4;

    wire [31:0] lfsr_next = {lfsr[30:0], lfsr[31] ^ lfsr[21] ^ lfsr[1] ^ lfsr[0]};
    wire [31:0] mix = (in_data << 3) ^ (in_data >> 5) ^ {24'h0, op, in_valid, 4'h0};

    fifo_mem #(.DEPTH(64), .WIDTH(32)) u_fifo (
        .clk     (clk),
        .rst_n   (rst_n),
        .wr_en   (fifo_wr_en),
        .wr_ptr  (wr_ptr[5:0]),
        .wr_data (lfsr ^ mix),
        .rd_en   (fifo_rd_en),
        .rd_ptr  (rd_ptr[5:0]),
        .rd_data (fifo_rd_data)
    );

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            state        <= S_IDLE;
            out_data     <= 32'h0;
            out_valid    <= 1'b0;
            crc          <= 32'h0;
            lfsr         <= 32'hACE1_1234;
            wr_ptr       <= 7'd0;
            rd_ptr       <= 7'd0;
            fifo_wr_en   <= 1'b0;
            fifo_rd_en   <= 1'b0;
        end else begin
            lfsr       <= lfsr_next;
            out_valid  <= 1'b0;
            fifo_wr_en <= 1'b0;
            fifo_rd_en <= 1'b0;

            if (in_valid) begin
`ifdef INJECT_BUG
                // bug: one extra bit is injected into CRC for a specific payload
                crc <= {crc[28:0], crc[31:29]} ^ mix ^
                       ((in_data[7:0] == 8'hA5) ? 32'h0000_0100 : 32'h0000_0000);
`else
                crc <= {crc[28:0], crc[31:29]} ^ mix;
`endif
                case (op)
                    3'd0: begin
                        state        <= S_IDLE;
                        fifo_wr_en   <= 1'b1;
                        wr_ptr       <= (wr_ptr == 7'd63) ? 7'd0 : wr_ptr + 7'd1;
                    end
                    3'd1: begin
                        state      <= S_READ;
                        fifo_rd_en <= 1'b1;
                    end
                    3'd2: begin
                        state <= S_ROTATE;
                    end
                    3'd3: begin
                        state <= S_DRAIN;
                    end
                    default: begin
                        state    <= S_WRITE;
                        out_data <= fifo_rd_data ^ mix;
                        out_valid <= 1'b1;
                    end
                endcase
            end else if (fifo_rd_en || fifo_wr_en) begin
                // keep the pipeline moving in drain cycles
                state <= S_IDLE;
            end

            if (state == S_READ) begin
                rd_ptr <= (rd_ptr == 7'd63) ? 7'd0 : rd_ptr + 7'd1;
            end

            if (op == 3'd2 && in_valid) begin
                out_data  <= fifo_rd_data ^ lfsr_next;
                out_valid <= 1'b1;
            end
        end
    end
endmodule

module tb;
    reg         clk;
    reg         rst_n;
    reg         in_valid;
    reg  [31:0] in_data;
    reg  [2:0]  op;

    wire [31:0] out_data;
    wire        out_valid;
    wire [3:0]  state;
    wire [31:0] crc;
    wire [31:0] lfsr;
    wire [6:0]  wr_ptr;
    wire [6:0]  rd_ptr;
    wire [31:0] fifo_rd_data;
    wire        fifo_wr_en;
    wire        fifo_rd_en;

    integer cycles;
    integer i;
    integer seed;
    integer errors;
    reg [31:0] expected;
    integer first_err;
    reg [31:0] ref_crc;
    reg [31:0] sampled_in_data;
    reg [2:0]  sampled_op;
    reg        sampled_valid;

    wire [31:0] tb_mix = (in_data << 3) ^ (in_data >> 5) ^
                         {24'h0, op, in_valid, 4'h0};

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            ref_crc         <= 32'h0;
            sampled_in_data <= 32'h0;
            sampled_op      <= 3'd0;
            sampled_valid   <= 1'b0;
        end else begin
            if (in_valid) ref_crc <= {ref_crc[28:0], ref_crc[31:29]} ^ tb_mix;
            sampled_in_data <= in_data;
            sampled_op      <= op;
            sampled_valid   <= in_valid;
        end
    end

    always #5 clk = ~clk;

    datapath dut (
        .clk          (clk),
        .rst_n        (rst_n),
        .in_valid     (in_valid),
        .in_data      (in_data),
        .op           (op),
        .out_data     (out_data),
        .out_valid    (out_valid),
        .state        (state),
        .crc          (crc),
        .lfsr         (lfsr),
        .wr_ptr       (wr_ptr),
        .rd_ptr       (rd_ptr),
        .fifo_rd_data (fifo_rd_data),
        .fifo_wr_en   (fifo_wr_en),
        .fifo_rd_en   (fifo_rd_en)
    );

    initial begin
        if (!$value$plusargs("CYCLES=%d", cycles)) cycles = 50000;
        if (!$value$plusargs("SEED=%d", seed)) seed = 32'h1234_5678;
        clk       = 1'b0;
        rst_n     = 1'b0;
        in_valid  = 1'b0;
        in_data   = 32'h0;
        op        = 3'd0;
        errors    = 0;
        first_err = -1;

`ifdef USE_FSDB
        $fsdbDumpfile("wave.fsdb");
        $fsdbDumpvars(0, tb);
`else
        $dumpfile("wave.vcd");
        $dumpvars(0, tb);
`endif

        repeat (8) @(posedge clk);
        #2 rst_n = 1'b1;

        for (i = 0; i < cycles; i = i + 1) begin
            @(negedge clk);
            if (first_err < 0 && crc !== ref_crc) begin
                first_err = i;
                $display("[MISMATCH] t=%0t cycle=%0d crc=%08x exp=%08x",
                         $time, i, crc, ref_crc);
            end
            in_valid = ((i % 7) != 0);
            seed     = seed * 1664525 + 1013904223;
            in_data  = seed;
            op       = (i / 13) % 5;
            if ((i % 997) == 0) begin
                op       = 3'd1;
                in_valid = 1'b1;
            end
        end

        @(negedge clk);
        in_valid = 1'b0;
        repeat (4) @(posedge clk);
        #1;
        expected = crc ^ lfsr;
        if (^expected === 1'bx) errors = errors + 1;
        $display("[SUMMARY] cycles=%0d crc=%08x lfsr=%08x out_valid=%0d errors=%0d",
                 cycles, crc, lfsr, out_valid, errors);
        if (first_err >= 0)
            $display("[SUMMARY] first_mismatch_cycle=%0d", first_err);
        $finish;
    end
endmodule
