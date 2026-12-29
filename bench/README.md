# VCD vs FSDB 受控基准

- `rtl/bench_top.v`：受控小设计（64x32 FIFO + LFSR + CRC + FSM + 多组宽总线），由 plusarg 控制周期数。
- 目标：在相同设计、相同激励、相同周期数下比较 VCD / FSDB / FST 的
  编译耗时、仿真耗时、文件大小、查询延迟和输出 token。
- 该目录只做测量，不修改项目 RTL。

## 运行

```bash
export VERDI_HOME=/path/to/verdi
bash bench/run.sh 100000
```

会在 `bench/build/{vcd,fsdb,fsdb_kdb}/` 生成编译/仿真日志与波形（已被 `.gitignore` 忽略）。
手工复现某一条命令时，可在对应目录执行 `vcs ...` 与 `./simv +CYCLES=100000`。

## 复现环境

```bash
export PATH=/opt/eda/bin:/usr/bin:/bin:/opt/eda/envs/oss/bin
export VCS_HOME=/home/eda/synopsys/vcs
export VERDI_HOME=/home/eda/synopsys/verdi
export NOVAS_HOME=$VERDI_HOME
export SNPSLMD_LICENSE_FILE=27000@localhost.localdomain
export LM_LICENSE_FILE=/home/eda/synopsys/scl/admin/license/Synopsys.dat
```

**本机关键坑**：VCS L-2016.06 链接 Verdi 2016 的 `pli.a` 时，如果 PATH 里的
`g++` 是 GCC 12（本会话默认 `/opt/gcc12/bin`），会报：
`lto1: fatal error: bytecode stream in file .../pli.a generated with GCC compiler older than 10.0`。
将 `g++` 切到系统 `/usr/bin/g++`（GCC 4.8.5）即可；上面的 PATH 顺序已保证这一点。

## 实测结果（100k cycles，VCS/Verdi L-2016.06）

| 指标 | VCD（`$dumpvars`） | FSDB（PLI） | FSDB（PLI + `-debug_access+all -kdb`） |
|---|---:|---:|---:|
| 波形大小 | 37,581,147 B | 2,078,510 B | 2,090,084 B |
| 仿真 CPU（VCS log） | 0.19–0.20 s | 0.31–0.34 s | 0.31–0.34 s |
| 仿真 wall | 0.41–0.43 s | 0.52–0.53 s | 0.52–0.54 s |
| 编译 wall（3 次） | 0.72–0.76 s | 0.80–0.81 s | 0.93–0.96 s |
| 查询（`wdbg table` 近末尾 100 ns） | 0.31 s / 15 MB RSS | 0.10 s / 31 MB RSS | 同左 |

FSDB 波形比 VCD 小约 **18×**；小规模下 FSDB 写入 CPU 约高 1.6×（压缩开销），
编译高约 9–28%；查询快约 3×（本机小文件），且文件越大/查询越重复优势越明显。

转换（同一 100k 周期文件）：

- `fsdb2vcd` 全量：1.28 s → 51.7 MB VCD。
- `vcd2fsdb` 全量：0.86 s → 8.37 MB FSDB（比原生 FSDB 2.09 MB 大 4×）。
- `vcd2fst` 全量：0.23 s → 4.72 MB FST。
- `fsdbextract` 200 ns 切片：0.44 s → 5.8 KB；`fsdb2vcd` 切片：0.45 s → 6.9 KB。

结论：若要 FSDB，尽量让 VCS 原生 dump；只有 VCD 且主要做大量重复分析时，
转 FST 比转 FSDB 更划算（除非需要 Verdi 源级 trace/KDB）。
