# AI Debug Playbook：VCS + Verdi（省 token 版）

> 一页速查；完整论证、实测数据和生态调研见 [REPORT.md](REPORT.md)。

## 铁律

1. **不把原始 VCD/FSDB 文本/二进制喂给模型**；只给工具返回的紧凑结果。
2. **先日志/源码，后波形**：简单 bug 往往不需要波形工具（verdi_bridge 配对试点中两组都靠 RTL/日志解决）。
3. **先找事件，再看窗口**：`first/changes` 优先于大 `table`。
4. **每轮一个问题/一个假设**：窗口 ≤ 32 周期、信号 3–6 个、输出 ≤ 1 KB。
5. **因果优先用 Verdi 原生分析**（nTrace driver/load、Temporal Flow、nState），不要仅靠 LLM 推断。
6. **原生工具结果不是结论**：driver trace 可能返回初始化/复位行；需交叉验证。
7. **受控实验 > 被动观察**：单次波形只能说明现象；改一个变量/条件重跑才能确认因果。

## 六步流程

| 步骤 | 做什么 | 产出/工具 |
|---|---|---|
| 1. 分诊 | 从日志取首错时间/周期、期望/实际、seed、失败用例 | `grep`/脚本；≤5 行 |
| 2. 小窗 | 以错误为中心 ±2 周期，选 3–6 个信号；先 `first` 再 `table --step edge` | `wdbg.py first/table`；≤1 KB |
| 3. 因果 | driver/load、Temporal Flow、状态机视图；没有 MCP 时读相关 RTL | Verdi MCP / nTrace / grep；30–80 行 RTL |
| 4. 假设 | 写一句可证伪的因果句（条件 X → 下一拍 Y，实际 t 仍为旧值） | 1 条最小查询确认 |
| 5. 实验 | 只改一个变量/加断言/probe，最小激励重跑；或对比 pass/fail 波形 | VCS 重跑；Verdi compare |
| 6. 记录 | 证据/行号/查询/修复 diff/回归结果写到小文件；复用缓存 | 压缩上下文，便于续跑 |

## 工具命令

**MCP（已接入 DSH，11 个工具）**

```text
mcp__wdbg__wave_signals     找信号
mcp__wdbg__wave_table       小窗采样（edge/period/transitions）
mcp__wdbg__wave_first       找事件时刻
mcp__wdbg__verdi_driver     静态 driver 候选（可能是 reset 行）
mcp__wdbg__verdi_active     指定时间的 active driver（最直接）
mcp__wdbg__verdi_load       load
mcp__wdbg__verdi_source     定义文件/行 + 上下文
mcp__wdbg__verdi_connect    连接/等价信号
mcp__wdbg__verdi_temporal   生成 Temporal Flow 图（PostScript）
mcp__wdbg__verdi_fsm        自动发现 FSM + nState 状态/转移报告
mcp__wdbg__verdi_trx        X 态根因追踪（tfgTrX，返回 causes/trace_path）
```

调用因果工具时：`top` + `design[]`（或 `filelist`）+ `signal`；`verdi_active` 还需 `fsdb`+`time`；有 `` `ifdef `` 时 filelist 必须带 `+define+`。MCP 的常驻会话首次约 2.9 s（加载 design/FSDB），后续约 0.02–0.14 s；小窗 `wave_*` 约 0.1–0.3 s。

```bash
PY=${PYTHON:-python3}   # Python >= 3.10
W=/path/wave.fsdb     # 或 .vcd

# 找信号：限定 scope，限制条数
$PY wdbg.py signals $W --scope tb.dut --limit 20

# 先找事件
$PY wdbg.py first $W --when "tb.dut.state==3 & tb.dut.in_data==c32e78a5" \
  --t0 400ns --t1 480ns

# 小窗按时钟沿采样
$PY wdbg.py table $W --sig tb.dut.crc,tb.dut.state,tb.dut.in_data \
  --t0 400ns --t1 480ns --step edge --clock tb.clk --max-rows 10

# 只看跳变
$PY wdbg.py table $W --sig tb.dut.out_valid,tb.dut.rd_ptr \
  --t0 990000ns --t1 990100ns --step transitions --max-rows 20
```

FSDB 必需：`VERDI_HOME`、Verdi license、`fsdbreport`/`fsdbdebug`/`fsdb2vcd`。
VCS 生成 FSDB 的 PLI 若出现 LTO 错误，把 `g++` 切到系统 GCC 4.8.5（见报告 §2.2）。

## 选择

- 有 Verdi/新版 MCP：**FSDB + KDB + MCP**；用 `sample_on_clock`/`find_transitions`/`trace_driver`/`read_source`；长会话复用。
- 本机 Verdi L-2016.06：**FSDB + `wdbg`/`fsdbreport`**；源码搜索补 driver 分析；无官方 MCP/PyNPI。
- 无 Verdi license：**FST + wave-mcp**，或小规模 VCD + `wdbg`；不要在 2016 上依赖 `pynpi`。
- 已有大 FSDB、多轮分析：切窗/scope 后再查，或 FST；不要每轮重新 `fsdbreport` 全文件。
- 功耗/签核 activity：VCD（PTPX 流程）。

## Token 预算（bytes/4 粗估）

| 材料 | 约 token | 用法 |
|---|---:|---|
| 完整 VCD（100k 周期示例） | ~9.4M | 禁止 |
| 80 ns 原始 VCD 切片（全信号） | ~1.9k | 不推荐 |
| `fsdbreport` CSV（3–5 信号） | 66–108 | 可接受 |
| `wdbg` JSON（3–5 信号） | 120–155 | 推荐 |
| 6 行 RTL | ~74 | 推荐 |
| 11 个 wdbg 工具的 schema（eager） | ~2,000 | 可配 on-demand；工具越少越好 |

## 停止/升级条件

- 同一假设连续 2 次查询无新信息 → 换假设，或上 driver/Temporal Flow。
- 日志/小窗无法定位传播路径 → 请求 Verdi MCP/原生 driver trace，而不是继续加大窗口。
- 怀疑 X 态/多周期传播 → 直接 Temporal Flow，而不是穷举采样。
- 大文件查询单次 > 2 s → 切窗、换 FST、或改用长会话/NPI。

## 结束前

- [ ] 有自动 PASS/FAIL 判据，而不是只有打印
- [ ] 有“修复前/后”或受控实验对比
- [ ] 回归/相邻用例验证
- [ ] 证据记录（时间、信号、源码行、命令、结果）
- [ ] 没有把完整波形/大段无关源码留在上下文
