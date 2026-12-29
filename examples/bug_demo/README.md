# bug_demo

可控 bug 示例：FIFO/LFSR/CRC 数据通路中的 CRC 在 `in_data[7:0] == 8'hA5` 时多注入一个
bit。TB 有独立参考模型，所以仿真只打印一行 mismatch：

```text
[MISMATCH] t=470000 cycle=39 crc=d0731fa0 exp=d0731ea0
```

## 运行

```bash
cd examples/bug_demo
export VERDI_HOME=/path/to/verdi
bash run.sh
```

需要 VCS 和 Verdi PLI。`run.sh` 生成的 `build/wave.fsdb` 不属于仓库。

## 观察点

```bash
python3 ../../tools/wdbg.py table build/wave.fsdb \
  --sig tb.dut.crc,tb.dut.state,tb.dut.in_data \
  --t0 400ns --t1 480ns --step edge --clock tb.clk --max-rows 10

python3 ../../tools/verdi_batch.py active --top tb \
  --filelist bench_bug.f --fsdb build/wave.fsdb \
  --signal tb.dut.crc --time 470ns
```

`bench_bug.f` 包含 `+define+INJECT_BUG`，必须与仿真一致；否则 Verdi 解析到另一分支。
`analysis/` 保存了本次实验的紧凑输出（`table3.json`、`raw3.csv`、`raw.vcd`、
`source_excerpt.txt`），用于说明 token 对比；完整波形不提交。
