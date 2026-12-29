# x_fsm

两个小 fixture：

- **X 传播**：`x_dut.sv` 的 `uninit` 未初始化，`mid <= uninit + 1`，`dout <= mid`；
  25 ns 时 `x_tb.dut.dout` 仍为 X。
- **FSM**：`fsm_test.sv` 的 3 状态机（IDLE/BUSY/DONE），`fsm_tb.sv` 和
  `fsm_tb_long.sv` 分别产生短/长 FSDB。

## 运行

```bash
cd examples/x_fsm
export VERDI_HOME=/path/to/verdi
bash run.sh x      # 生成 x_wave.fsdb
bash run.sh fsm    # 生成 fsm_wave.fsdb 和 fsm_long.fsdb
```

## X 根因

```bash
python3 ../../tools/verdi_batch.py trx --top x_tb --filelist x.f --lang sv \
  --fsdb x_wave.fsdb --signal x_tb.dut.dout --time 25ns --out trx.rst
```

预期 `causes` 指向 `x_tb.dut.uninit[7:0]`（`X from un-initialized storage element`），
`trace_path` 为 `dout#25000 → mid#15000 → uninit#0`。`expected/trx.rst` 是 Verdi 原始输出。

## FSM 报告

```bash
python3 ../../tools/verdi_batch.py fsm \
  --top fsm_tb_long --filelist fsm_long.f --lang sv \
  --fsdb fsm_long.fsdb \
  --instance 'fsm_tb_long.dut.fsm_test:FSM0:3:13:FSM' \
  --out fsm_report.log
```

先用 `--top fsm_tb_long --filelist fsm_long.f --lang sv` 不带 `--instance` 调用可自动发现
instance 名。`expected/fsm_report.txt` 是参考报告。
