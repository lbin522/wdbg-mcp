# VCS + Verdi Debug：VCD vs FSDB、Verdi MCP 与省 token 的 AI Debug 方案

> 实测环境：CentOS 7 / VCS L-2016.06 / Verdi L-2016.06 / Python 3.14（`/opt/eda/envs/oss/bin/python3.14`）。
> 本报告包含本机受控实验、公开资料调研和一个可运行的查询原型。
> 日期：2026-12-28。

## 0. 结论速览

1. **人工/交互式 VCS+Verdi debug，首选 FSDB + KDB**。FSDB 是 Verdi 原生格式，支持波形、源码、driver/load、Temporal Flow、nState、nSchema 联动；VCD 虽然通用、免 Verdi license，但在 Verdi 中通常要转换/加载更慢，也缺少 KDB 源级调试能力。
2. **“省”要分维度**：
   - 磁盘/传输：**FSDB 明显省**。本机 100k 周期同一设计：VCD **37.58 MB**，FSDB **2.09 MB（约 18×）**；公开大文件基准为 3.4 GiB VCD vs 15 MiB FSDB。
   - 仿真/编译：小规模下 **VCD 更快**（本机 100k 周期仿真 CPU 0.20 s vs FSDB 0.32 s；编译 0.74 s vs 0.95 s，含 KDB）。FSDB 多出的成本主要是 PLI/KDB 和压缩写入；规模大、I/O 重时 FSDB 的优势会变大，需按自己的 design 复测。
   - 查询：本机 100 ns 窗口查询 **FSDB 0.10 s vs VCD 解析 0.31 s**；公开大文件基准 **FSDB ~5 s vs VCD ~15 s**，而 FST 约 **0.2 s**（单次独立进程；会话复用/FST 才是大文件反复查询的关键）。
   - License/通用性：**VCD 免费、任何仿真器可产生、适合功耗分析（PTPX）**；FSDB 生成/读取依赖 Verdi license；FST 是开源且查询快的折中。
3. **对 AI/LLM 来说，决定 token 成本的不是“VCD 还是 FSDB”本身，而是“你是否把原始波形喂给模型”**。
   - 原始 VCD 全量 37.6 MB ≈ 940 万 token（按 bytes/4 粗估），不可能进上下文。
   - 同样一个 80 ns 窗口：原始 VCD 片段 7,577 B（≈1.9k token）；`fsdbreport` CSV 265–338 B（≈66–85 token）；本报告原型的紧凑 JSON 481–618 B（≈120–155 token）。**用工具先筛选再给模型，通常能省 8–20×，且保留可追溯性。**
   - 推荐：**FSDB 作为主波形格式；AI 永远通过结构化查询工具读取时间窗/信号/事件**，不要直接读原始波形文本。
4. **Verdi MCP 确实存在，且对“根因型 debug”很有价值，但不是自动省 token 的银弹**：
   - 新版 **Synopsys Verdi Assistant** 官方支持 MCP（Verdi 作为 MCP server），提供面向 waveform/design/assertion/log/coverage 的专用 AI agents 和知识助手；本机 L-2016.06 **不包含** Assistant/MCP，也没有 PyNPI。
   - 它真正快的原因不是 MCP 协议，而是：**复用了已加载的 Verdi/FSDB 会话**，并能调用 Verdi 原生分析（driver trace、Temporal Flow、source cross-probe 等），避免 LLM 自己扫 RTL/波形。
   - MCP 工具同样会消耗上下文（工具 schema、每次返回的字段、调用次数）。要选有 `sample_on_clock` / `find_transitions` / `trace_driver` / `read_source`、带 `max/budget/truncation/resume` 的工具，并优先用长会话/无头 NPI 引擎。
   - 开源替代：`verdi_bridge`（live Verdi GUI，18 个 typed tools，T-2022.06 上验证；盲测 3/3 定位、每例 7 次工具调用）、`TraceWeave`（NPI + Source Graph，FSDB/VCD/FST，Python 3.11+）、`wave-mcp`（FST，37 个工具，Apache-2.0，免 license，但要求 glibc ≥2.28 / Python 3.10–3.13，本机 CentOS 7 glibc 2.17 需容器）。本机 2016 版建议使用本报告的 `wdbg` + `fsdbreport`/`fsdbextract`，或升级 Verdi 后接 MCP。
5. **推荐的省 token 流程**：`日志分诊 → 最小时间窗采样 → driver/source/原生分析 → 假设 → 受控实验 → 记录证据`。每轮只问一个假设，窗口 ≤ ~32 周期、信号 3–6 个、输出 ≤ ~1 KB；先 `first` 找事件，再 `table` 看边沿；避免全量 dump、全量转 VCD、全量列信号。

---

## 1. 比较口径：什么叫“快”、什么叫“省”

“VCD 好还是 FSDB 好”必须拆成几个独立维度，否则容易得出相反结论：

| 维度 | VCD | FSDB |
|---|---|---|
| 波形文件大小 | 大（ASCII 文本） | 小（压缩二进制） |
| 仿真 dump 开销 | 文本格式化/IO，规模大时可能很重 | PLI + 压缩，CPU 略高，文件小 |
| 编译/构建开销 | 低 | 需 PLI（+ KDB 时更高） |
| Verdi 加载/查询 | 需解析/转换，慢；无 KDB 源级联动 | 原生、快；可带 KDB |
| Verdi 源级 debug | 弱/需额外加载；通常不支持完整 nTrace/Temporal Flow | 强：nTrace、Temporal Flow、nState、nSchema、cross-probe |
| License | 无 | fsdb 生成/读取依赖 Verdi |
| 与 AI 的配合 | 文本可流式解析，但原始文本极耗 token | 二进制，必须借助 `fsdbreport`/NPI/MCP |
| 功耗分析（PTPX） | 常用/标准 | 需转换或用其他工具 |
| 跨工具/可移植性 | 最好 | 依赖 Synopsys 生态 |

所以：

- **交互式/团队 Verdi debug：FSDB。**
- **只做 AI 自动分析、没有 Verdi license 或需要跨工具：FST 或“VCD + 定向解析”。**
- **功耗/签核 activity：VCD（按现有 PTPX 流程）。**
- **同一个 FSDB 被反复查询：尽量会话复用（MCP/NPI）或转 FST；不要每轮重新启动一次性 CLI 解析大文件。**

---

## 2. 本机受控实测

### 2.1 实验设置

- 设计：`bench/rtl/bench_top.v`，64×32 FIFO、LFSR、CRC、FSM、多组宽总线；激励确定性、周期数可配。
- 同一个设计、同一激励、100,000 周期；VCS L-2016.06 生成 VCD / FSDB；3 次运行取范围。
- FSDB 版本分别测了仅 PLI、PLI + `-debug_access+all -kdb`（后者用于 Verdi 源级调试）。
- 查询工具：`tools/wdbg.py`（VCD 自研流式解析；FSDB 包 `fsdbreport`/`fsdbdebug`）。
- 复现命令见 [bench/README.md](../bench/README.md)。

### 2.2 生成/编译/仿真

| 指标 | VCD（`$dumpvars`） | FSDB（PLI） | FSDB（PLI + `-debug_access+all -kdb`） |
|---|---:|---:|---:|
| 波形大小 | **37,581,147 B** | **2,078,510 B** | 2,090,084 B |
| 仿真 CPU（VCS log） | 0.19–0.20 s | 0.31–0.34 s | 0.31–0.34 s |
| 仿真 wall（`/usr/bin/time`） | 0.41–0.43 s | 0.52–0.53 s | 0.52–0.54 s |
| 编译 wall（3 次） | 0.72–0.76 s | 0.80–0.81 s | 0.93–0.96 s |
| 编译目录大小 | 1,396 KB | 1,660 KB | 1,948 KB |

**解读**：

- FSDB 文件约为 VCD 的 **1/18**（18.1×）；KDB 几乎不增加波形大小，但让编译/目录略增。
- 小规模下 VCD 仿真更快（文本直写），FSDB 多出的约 60% CPU 是压缩/回调成本；当设计更大、dump 信号更多、磁盘/传输成为瓶颈时，这个关系可能反转。**不要只凭“格式”下结论，在自己的典型 case 上测一次。**
- 要 FSDB，优先让 VCS **原生 dump**；`vcd2fsdb` 转出来的文件通常更大（见下）。
- **本机关键坑（已实测）**：VCS L-2016.06 链接 Verdi 2016 的 `pli.a` 时，如果 PATH 中的 `g++` 是 GCC 12（本会话默认 `/opt/gcc12/bin`），会报
  `lto1: fatal error: bytecode stream in file .../pli.a generated with GCC compiler older than 10.0`。
  将 `g++` 切到系统 `/usr/bin/g++`（GCC 4.8.5）即可。VCS 的 FSDB 示例命令：

  ```bash
  export PATH=/opt/eda/bin:/usr/bin:/bin:/opt/eda/envs/oss/bin
  export VERDI_HOME=/home/eda/synopsys/verdi NOVAS_HOME=$VERDI_HOME
  export SNPSLMD_LICENSE_FILE=27000@localhost.localdomain
  vcs -full64 -sverilog -timescale=1ns/1ps -lca -debug_access+all -kdb \
      +define+USE_FSDB \
      -P $VERDI_HOME/share/PLI/VCS/LINUX64/novas.tab \
         $VERDI_HOME/share/PLI/VCS/LINUX64/pli.a \
      your_tb.v rtl/*.v -o simv
  ```

  若只需要波形值、不需要 Verdi 源级 trace，可以不加 `-debug_access+all -kdb`，编译更快；但会失去 nTrace/Temporal Flow 等能力。

### 2.3 格式转换成本

同一个 100k 周期文件：

| 操作 | 结果 | 耗时 |
|---|---:|---:|
| `fsdb2vcd` 全量 | 51.7 MB VCD | 1.28 s |
| `vcd2fsdb` 全量 | 8.37 MB FSDB（原生 FSDB 的 4×） | 0.86 s |
| `vcd2fst` 全量 | 4.72 MB FST | 0.23 s |
| `fsdbextract` 200 ns 切片（`/tb/dut`, level 0） | 5.8 KB FSDB | 0.44 s |
| `fsdb2vcd` 200 ns + scope 切片 | 6.9 KB VCD | 0.45 s |

**解读**：

- 先切时间/层次再转换，产物小、后续查询快；不要把 GB 级 FSDB 全量转 VCD。
- 如果手上只有 VCD 且接下来要反复分析，**转 FST 往往比转 FSDB 划算**（除非需要 Verdi 源级 trace/KDB）。
- `vcd2fsdb` 的压缩效果不如 VCS 原生 FSDB；要 Verdi 调试还是直接 dump FSDB。

### 2.4 查询延迟与输出体积

同一 100 ns 窗口、5 个信号、按时钟沿采样（靠近仿真末尾）：

| 路径 | 耗时（wall） | 峰值 RSS | 输出大小 | 说明 |
|---|---:|---:|---:|---|
| `wdbg` 读 VCD（近末尾） | 0.31 s | 15 MB | 856 B JSON | 流式解析只保留选中信号 |
| `wdbg` 读 FSDB | 0.10 s | 31 MB | 736 B JSON | 调 `fsdbreport`/`fsdbdebug`/`fsdb2vcd -summary` |
| `fsdbreport` 直接输出 CSV | 0.04 s（子命令） | 31 MB | 432 B | 不含工具元数据；最省 token |
| 原始 VCD 时间切片（全信号） | 0.37 s（`fsdb2vcd` 切片） | 47 MB | **7,192 B** | 需要模型自己解码/筛选 |

公开的大文件基准（[wavepeek issue #17](https://github.com/kleverhq/wavepeek/issues/17)，同一测试）：

| 格式 | 大小 | 单次查询 wall / 峰值 RAM |
|---|---:|---:|
| FSDB | 15 MiB | 4.7–5.2 s / ~2.0 GB |
| VCD | 3.4 GiB | 14.8–15.0 s / ~5.35 GB |
| FST | 35 MiB | **0.2–0.28 s / ~105 MB** |

**解读**：

- FSDB 查询比 VCD 快，但一次性短进程启动/读取 FSDB 的 setup 成本固定；重复 10 次独立调用，公开基准显示 FSDB 约 149 s、VCD 约 436 s、FST 约 8.7 s。
- 因此“多轮 AI debug”需要：**长会话 MCP/NPI**、**FST/wave-mcp**，或至少先用 `fsdbextract`/`fsdb2vcd` 把窗口切小。
- 本机 2 MB 的小文件上 FSDB 单次 0.1 s，尚可接受；不要把这个结果外推到大 FSDB。

### 2.5 真实设计冒烟

对已有项目 `/root/prj/rm0481_i3c_v2` 的 `tgt_dccc.fsdb`（69 KB，1798 个 var）做了冒烟：

- `wdbg signals` 正常列出层次/信号（`tb_i3c_top_r6` 下 1798 个）；
- `fsdb2vcd` 转出 1.3 MB VCD（约 19×；非受控对比，但量级一致）；
- `wdbg table` 能按时钟沿查询顶层/子模块信号。

说明原型不只适配玩具设计；但大设计上建议按 scope 限定信号，避免一次列出全部。

---

## 3. VCD vs FSDB 选择矩阵

| 场景 | 首选 | 理由/备注 |
|---|---|---|
| VCS + Verdi 人工调试、需要 driver/源级/Temporal Flow | **FSDB + KDB** | Verdi 原生，省磁盘，源级联动 |
| AI agent 接 Verdi MCP（2026.x / verdi_bridge） | **FSDB + MCP** | MCP 工具围绕已加载 FSDB/KDB；避免重复解析 |
| AI agent，无 Verdi license / 纯 headless CI | **FST（wave-mcp）或 VCD + 定向解析** | FST 重复查询最快；VCD 最通用、无 license |
| 已有巨大 VCD，只做少量一次性查询 | VCD 定向解析；必要时切小窗 | 避免全量 `vcd2fsdb` 的 1.28 s/51 MB 转换成本 |
| 已有巨大 VCD，要多次/多信号分析 | **转 FST**（或切窗转 FSDB） | 公开基准 FST 0.2 s vs VCD 15 s |
| 大回归、只保留失败波形 | **失败用例 FSDB（或 FSDB+FST）** | 参考 VeriPower：失败才 dump，L1 用 `fsdbreport` 读小窗 |
| 门级后仿/功耗（PTPX） | **VCD** | PTPX 流程常用；与调试波形的目标不同 |
| 极小模块单测/快速上手 | VCD 足够 | 无 PLI/license 负担；但 AI 查询前仍要过滤 |
| 需要 FSDB 但没有 Verdi license | 改 VCD/FST，或确认 license | FSDB CLI/波形读取也依赖 Verdi |

---

## 4. Verdi MCP 与 Verdi 原生能力

### 4.1 官方：Verdi Assistant + MCP（新版 Verdi）

Synopsys 官方博客（2026-02-27）明确说明：

- Verdi Assistant 是“下一代 AI debug automation”，包含**专用 AI agents**，覆盖 waveform/design/assertion/log/coverage 数据，用于根因分析；并用自然语言做多步、可复用的一站式操作（例如“Trace the drivers for signal XYZ”）。
- 带 **Knowledge Assistant**，可访问 SolvNetPlus 文档/培训知识库；Verdi 也与 VS Code 集成。
- **Verdi Assistant 支持 MCP**：外部 LLM/AI 应用作为 MCP client 请求调试服务，**Verdi 作为 MCP server**。原文见 [Using AI to Debug More Quickly & Accurately](https://www.synopsys.com/blogs/chip-design/using-ai-to-debug-more-quickly-and-accurately.html)；[SemiEngineering 报道](https://semiengineering.com/faster-verification-debug-with-ai/) 补充了“跨 design、waveform、assertion、log、coverage 推理”的描述。

**本机情况**：`/home/eda/synopsys/verdi` 是 **Verdi3_L-2016.06-1**，没有 Assistant/MCP 组件，也没有 PyNPI（只看到 NPI C 头文件/库和 `tcl85`/`tcl86` access 库）。要使用官方 MCP，需要升级到包含 Verdi Assistant 的版本（公开资料指向 2026.x，实际以安装 release notes 为准），并遵守公司对设计数据/许可证的要求。

**它为什么可能更快**：

- 不重新起进程解析 FSDB，直接复用一个已加载的 Verdi 会话/模型；
- 直接调用 Verdi 的专业分析（driver/load、Temporal Flow、source cross-probe），而不是让 LLM 从 RTL 文本猜因果；
- 专用 agent 可以把多步操作封装成一次高层请求，减少外部 agent 的工具调用次数。

**但它不自动省 token**：

- 工具 schema、每次 tool result 的字段、以及 agent 内部的多轮调用都会消耗上下文；官方 Assistant 的内部模型调用可能另有 license/计费/部署要求。
- 如果只是问“某信号在 990 ns 是多少”，直接 `fsdbreport`/`wdbg` 更便宜；MCP 的价值在**需要交互式选择信号、driver/source 分析、GUI 同步**时。
- 需要确认 MCP server 返回的字段是否可裁剪、是否支持 `max/budget/truncation/resume`、是否能按时间窗/周期数限制结果；否则仍可能把大输出倒进上下文。

### 4.2 开源 MCP/工具生态（本机可借鉴）

| 项目 | 形态/能力 | 依赖/兼容性 | 适用性 |
|---|---|---|---|
| [verdi_bridge](https://github.com/RuihongY/verdi_bridge) | 18 个 typed MCP tools；live Verdi 的 nWave/nTrace：`sample_on_clock`、`find_transitions`、`trace_driver`、`read_source`、`read_log` 等；有 budget/truncation/resume | Python 3.11+；Verdi Tcl 8.6；项目在 Verdi T-2022.06-SP2 / VCS U-2023.03 上验证；需 GUI/X（大窗口可走 headless `pynpi` 引擎） | 有较新 Verdi、要“边看波形边问”的交互式 debug；本机 2016 不建议直接套用 |
| [TraceWeave](https://github.com/gokeshenzhen/TraceWeave) | MCP server；日志/编译记录 + VCD/FSDB/FST + RTL source；Verdi NPI → Source Graph；driver/consumer 追踪、X 追踪、按周期采样、波形对比 | Python 3.11+；FSDB 需 Verdi FSDB Reader SDK/NPI；MIT | 新版 Verdi/有 NPI 的 headless 根因分析；本机 2016 未验证 |
| [wave-mcp](https://github.com/Tencent/wave-mcp) | 37 个 MCP 工具；FST 直读、VCD/FSDB 自动转 FST；层次/信号/值、driver/load、X 追踪、波形 diff、浏览器波形器；多 session | Python 3.10–3.13；glibc ≥2.28；`pylibfst`/`pyslang`；本机 CentOS 7 glibc 2.17 需容器/离线 bundle | 免 Verdi license、并行/批量、FST 路线；与 VCS+Verdi 的 2016 环境隔离 |
| [fsdb-mcp](https://github.com/hjxxlogic/fsdb-mcp) | 10 个 MCP 工具；基于 pynpi 读 FSDB：scope/signal/value/changes/search | 需 Verdi NPI + pynpi + 有效 license；Python 3.10+；本机 2016 无 PyNPI | 较新 Verdi 的轻量 FSDB MCP；2016 不可用 |
| [fsdb-cli](https://github.com/HuaBanXingKong/fsdb-cli) | fsdb CLI + AI skill；`info/scope/value/range/export/strobe/forces`；封装 `fsdbreport` 等 | 在 Verdi O-2018.09-SP2 上验证；README 明确 2018 的 pynpi 不能可靠查信号，统一走 `fsdbreport` | 说明老 Verdi 的现实路线：**fsdbreport 而非 pynpi**；本机 2016 可借鉴 |
| [rtl-waveform-debug](https://github.com/HsinTiger/rtl-waveform-debug) | 不是 MCP；VCD→WaveJSON + DeepSeek skill；用 WaveDrom 做“人机共同时序图” | 纯文本工具链；适合小窗口/人对齐 | 适合设计意图对齐/报告截图；大窗口 WaveJSON 文本会膨胀，不建议作为主要查询接口 |
| [VeriPower](https://github.com/chipweaver/veripower)（PR #8） | agentic chip 流程；失败用例 dump FSDB，L1 用 `fsdbreport` 读特定信号/周期窗口，L2 做受控实验 | 需要 VCS/Verdi；将“观察真实运行”与“受控实验”分开 | 与本报告推荐的分层 triage 方法一致，可作为流程参考 |

**来自 verdi_bridge 的实证（重要且克制）**：

- 独立盲测 3 个新注入 bug（UART/AXI-Lite/arbiter）：agent 通过 live Verdi MCP 在每例 7 次、共 21 次工具调用内完成定位，提交修复后 9/9 仿真通过；工具包括 scope/signal 查找、采样、driver trace、读源码。见 [blind-validation](https://github.com/RuihongY/verdi_bridge/blob/main/docs/blind-validation.md)。
- 但 8-case 配对试点中，A（无 Verdi）和 B（有 Verdi MCP）都 8/8 定位，且**两组都没用工具**——因为题目的 bug 仅靠 RTL/日志就能定位（天花板效应）。这提醒我们：**不要指望“接了 MCP 就一定更快/更准”；简单 bug 先用日志+源码，只有需要内部信号/传播路径时才上波形工具。** 见 [paired-pilot](https://github.com/RuihongY/verdi_bridge/blob/main/docs/paired-pilot.md)。
- verdi_bridge 的 `trace_driver` 也可能返回初始化/复位行而非故障行，工具结果仍要人/agent 判断；GUI 请求串行、多调用不是事务。见 [validation](https://github.com/RuihongY/verdi_bridge/blob/main/docs/validation.md)。

### 4.3 Verdi 自身哪些功能最值得让 AI 用

按“能否显著减少推理/查询”排序：

1. **nTrace：driver/load trace + source cross-probe**。给出驱动的 RTL 行/层次/信号，而不是让 LLM 从文本猜；`verdi_bridge` 直接提供 `trace_driver`/`read_source`。**最高价值**。
2. **Temporal Flow View（TFV）**：把坏值沿组合/时序逻辑反向追到根因，跨多个周期；对 X 态、错误传播、握手/状态机问题尤其有效（本机 Verdi 文档 `verdi3.pdf`/`VerdiTut.pdf` 也包含 Temporal Flow 章节）。
3. **nState**：看 FSM 状态、转移条件、执行次数；对状态机/握手类 bug 比翻波形高效。
4. **nSchema**：逻辑锥/原理图，配合 cross-probe 看“为什么这个值”，适合驱动追踪后的确认。
5. **断言/事务/覆盖率**：把“失败断言/事务”与波形的具体 cycle 绑定；比从零查输出更直接。
6. **标准波形查询**：point/window/transition/按周期采样；这是本报告 `wdbg`/`fsdbreport`/MCP 的基础能力。

**MCP/原生分析使用要点**：

- 让 MCP 工具直接调用这些分析，而不是让 LLM 重写解析器；
- 查询时限定 `scope + time window + max`；采样按 `posedge/negedge`，避免把 delta/glitch 全部返回；
- 先 `trace_driver`/`Temporal Flow` 得到少量候选行，再读源码；**不要把“driver 列表”直接当结论**（可能多候选/初始化行）；
- 让 AI 把结论写成文件（时间、信号、行号、证据、假设、实验），而不是把原始数据反复留在上下文。

---

## 5. 推荐的 AI Debug 工作流（省 token、快）

### 5.1 六步漏斗

1. **日志分诊（不读波形）**
   - 从 `sim.log`/scoreboard 提取：首个错误时间/周期、期望/实际、seed、失败用例、是否 X/timeout。
   - 工具：`grep`/Python 小脚本；输出 ≤ 5 行。
   - 目的：先判断“能否只看日志/源码解决”（verdi_bridge 的配对试点证明很多 bug 可以）。
2. **定位时间窗与参考信号**
   - 以错误时间为中心，取 `[t-2周期, t+1周期]`（或错误前 20~32 周期）；选 3–6 个信号：clock/reset、握手 valid/ready、关键状态、出错数据、上游输入。
   - 先用 `first`/`changes` 找事件，再用 `table --step edge` 看边沿；不要一上来 dump 大窗口。
3. **原生因果分析（需要时）**
   - 用 Verdi MCP 的 `trace_driver`/`Temporal Flow`，或 `verdi_bridge`/TraceWeave；本机 2016 无 MCP 时用源码搜索/静态分析定位 driver，再读 30–80 行 RTL。
   - 输出：候选 source line（file:line）+ 为什么；不要只贴整份 RTL。
4. **形成可证伪假设**
   - 一句话：“当 X 条件成立时，Y 应在下一拍变化，但波形在 t 仍为旧值，因为 RTL 的 Z 分支……”。
   - 用一个最小查询确认/否证（而不是继续广泛采样）。
5. **受控实验**
   - 加断言/probe/force，或只改一个变量/一个条件，重跑最小激励；对比 pass/fail 或 FSDB diff。
   - 注意：被动单次波形无法替代受控实验（VeriPower 的 L1/L2 也这样区分）。
6. **验证与记录**
   - 重跑失败用例 + 相邻回归；把证据（时间、信号、查询、行号、修复 diff、结果）写到一个小文件。
   - 增量/缓存查询结果；下轮只用摘要，不重复拉原始输出。

### 5.2 Token/时间预算规则

| 规则 | 建议 |
|---|---|
| 每轮查询信号数 | 3–6 个（先输出/握手，再状态，再输入） |
| 每轮周期数 | ≤ 32 个时钟周期（先 `first` 再小窗） |
| 每次输出 | ≤ 1 KB（约 250 token）；超过就缩小窗口/信号或分页 |
| 原始波形 | **禁止**把 VCD/FSDB 全文/大段给模型；只给工具的紧凑结果 |
| 列表 | 不 `list all`；用 `--scope`/`--match`，`limit ≤ 20` |
| 优先工具 | `first`（找事件）> `changes`（跳变）> `table edge`（小窗）> 原始 CSV/JSON |
| 复用 | 同一波形查询缓存；长会话/NPI/FST；避免重复启动 `fsdbreport` 大文件 |
| MCP | 工具数量/描述尽量小；只用需要的 server；启用 `max/budget/truncation/resume`；别重复同样的 tool call |
| 上下文 | 大结果落文件，只把摘要/句柄放上下文；用“文件:行号”定位源码 |
| 停止条件 | 连续两次查询没有新信息 → 换假设或上原生 driver/Temporal Flow，不要穷举 |

### 5.3 工作示例（可复现）

`examples/bug_demo/bench_bug.v` 是受控示例：DUT 的 CRC 在 `in_data[7:0]==8'hA5` 时多注入一个 bit；TB 有独立参考模型。5000 周期、FSDB 164 KB / VCD 2.2 MB。运行后日志只给：

```text
[MISMATCH] t=470000 cycle=39 crc=d0731fa0 exp=d0731ea0
```

**步骤 1：小窗口查询**（不读整个波形）

```bash
$PY tools/wdbg.py table examples/bug_demo/build/wave.fsdb \
  --sig tb.dut.crc,tb.dut.state,tb.dut.in_data \
  --t0 400ns --t1 480ns --step edge --clock tb.clk --max-rows 10
```

返回 481 B 的紧凑 JSON。关键行：

| t (ns) | crc | state | in_data |
|---:|---|---:|---|
| 445 | afd589ea | 3 | ca21a0bb |
| 455 | b9e33503 | 3 | 98719ede |
| 465 | d0731fa0 | 3 | c32e78a5 |
| 475 | 0fd9bdf8 | 4 | 71f9d1c0 |

**步骤 2：读源码相关行**（297 B）：`crc <= ... ^ mix ^ ((in_data[7:0]==8'hA5) ? 32'h100 : 0);`，问题定位。若用 Verdi，可用 `trace_driver`/nTrace 直接跳到该行；本机 2016 用搜索/静态分析代替。

**步骤 3：修掉条件、重跑**，确认参考模型无 mismatch。

**对比**：

| 材料 | 字节 | 约 token（bytes/4） |
|---|---:|---:|
| 上述 80 ns 原始 VCD 切片（全信号） | 7,577 | ~1,894 |
| 上述 3 信号 `fsdbreport` CSV | 265 | ~66 |
| 上述 3 信号 `wdbg` JSON | 481 | ~120 |
| 日志 mismatch 行 | 55 | ~14 |
| 源码 6 行 | 297 | ~74 |
| 完整 VCD（5000 周期） | 2,210,502 | ~552,626 |

这个例子里，**查询工具 + 6 行源码**约 200–250 token 的“模型可见材料”；如果直接把 80 ns 原始 VCD 片段给模型，约 1.9k token 且还要 decipher ID/信号名；若给完整 VCD 则不可行。注意示例是合成 bug，用来量化“查询方式”的差异，不代表真实项目 bug 都这么显眼。

### 5.4 工具选型建议（按你的环境）

- **有新版 Verdi Assistant/MCP**：用 FSDB + KDB；让 MCP client 接 Verdi；先从 `sample_on_clock`/`find_transitions`/`trace_driver` 这类小查询开始。大窗口用其 headless/NPI 引擎（若支持），避免 GUI 阻塞。
- **有 Verdi 但无官方 MCP**：优先 `verdi_bridge`（若版本/Tcl 兼容）或 `TraceWeave`；否则用本报告 `wdbg` + `fsdbreport` + `fsdbextract`，配合源码搜索；`fsdb-mcp` 需 PyNPI，本机 2016 不可用。
- **没有 Verdi license / 只做离线 AI 分析**：失败用例导出 VCD 或 FSDB 后转 FST，用 `wave-mcp`（在兼容容器中）；或小规模用 `wdbg` 直接读 VCD。
- **本机 L-2016.06**：实际可用的是 `fsdbreport`/`fsdbextract`/`fsdbdebug`/`fsdb2vcd` + 本报告 `wdbg`/MCP；不要依赖 `pynpi`（无）或官方 Assistant（无）。若大量重复分析，建议升级或引入 FST 方案。

### 5.5 原型说明

- `tools/wdbg.py`：VCD/FSDB 查询 CLI，输出紧凑 JSON；支持 `signals`、`table`（edge/period/transitions）、`first`；有截断提示；VCD 不需要 license。
- `tools/wdbg_mcp.py`：无第三方依赖的 MCP stdio server。当前 **11 个工具**：`wave_signals`、`wave_table`、`wave_first`，以及 `verdi_driver`、`verdi_active`、`verdi_load`、`verdi_source`、`verdi_connect`、`verdi_temporal`、`verdi_fsm`、`verdi_trx`。支持 `WDBG_ROOTS` 路径限制；已用 JSON-RPC 测试通过，`tools/list` 实测约 8.1 KB（~2.0k token；eager 模式下常驻上下文；也可把 profile 配成 `toolLoading: on-demand` 摊薄）。
- **已接入 DSH web profile**：`/root/.dsh/profiles/web/cordis.patch.yml` 中的 `wdbg-mcp` 条目注册 `serverName: wdbg`（stdio 运行本地 `wdbg_mcp.py`）。在新会话中确认 10 个 `mcp__wdbg__*` 工具均可用；实测 `verdi_active` 返回 `tb.dut.crc` 在 470 ns 的活动赋值行 83，`verdi_fsm` 找出 1 个 FSM 并生成报告。注意：这是本地自研 `wdbg`，不是 Verdi 官方 Assistant/MCP、`verdi_bridge` 或 `wave-mcp`。原配置备份在 `cordis.patch.yml.bak.20261228_181605`。
- 局限：`verdi_*` 由 `verdi_session.py` 维护常驻 `verdi -batch` 会话（MCP 内首次约 2.9 s 加载，后续约 0.02–0.14 s；`verdi_batch.py` 单次 CLI 仍走一次性模式用于兼容/对照）；`wave_*` 不支持位选条件；`verdi_temporal` 输出视觉 PostScript 而非文本图。详见 [tools/README.md](../tools/README.md)。

### 5.6 为什么本机默认接 `wdbg`，而不是 `verdi_bridge`

**结论：不是 `verdi_bridge` 能力差，而是当前本机条件不匹配、试错成本高；`wdbg` 是“今天就能 headless 用”的最小方案。**

本机事实（实测/文档）：

- Verdi 是 **L-2016.06-1**；`verdi_bridge` 文档记录的验证环境是 **Verdi T-2022.06-SP2-1 + VCS U-2023.03-SP2 + Tcl 8.6.11**，测试了 T-2022.06 的 nWave/nTrace Tcl API；2016 上这些 API 是否存在/行为一致**未验证**（本机虽有 `tcl86_library`，不等于 nWave API 齐全）。
- 本机 Verdi **没有 PyNPI**（`VERDI_HOME` 下找不到 `pynpi`/`npi*.py`）；`verdi_bridge` 的大窗口 headless NPI 引擎依赖 `pynpi`，没有它只能退回 GUI 线程路径。
- 本机 agent 的 `DISPLAY` 未设置、无运行中的 X server；`verdi_bridge` 是 **live Verdi GUI** 方案，需要用 `-play bridge.tcl` 启动/接入 nWave GUI，并保持 GUI 存活；其项目文档也注明“attach to arbitrary pre-existing GUI 未单独验证”。本环境未装 `verdi-bridge`（`pip show` 无）。
- `wdbg` 是纯 stdio + `fsdbreport`/`fsdbdebug`，**无需 GUI、无需 PyNPI、零第三方依赖**，已在本机 VCD/FSDB 实测；适合当前 headless agent 沙箱。

能力/成本对照：

| 维度 | `wdbg`（现接入） | `verdi_bridge` |
|---|---|---|
| 定位 | 无状态、headless 的紧凑波形查询 | 连接 live Verdi GUI 的完整调试会话 |
| 工具数/上下文 | 11 个工具；`tools/list` 实测约 8.1 KB（~2.0k token），可配 on-demand | 18 个 typed tools（waveform+driver/source+GUI）；schema/返回字段更多，常驻上下文成本更高 |
| 因果分析 | 已封装 `verdi_driver`/`active`/`load`/`source`/`connect`/`temporal`/`fsm`（2016 batch，见 §5.7、§5.8） | 有 `trace_driver`、`read_source`、`goto_source`、`read_log`，可减少 RTL/波形穷举轮次 |
| 部署 | Python stdlib + Verdi CLI；不改 Verdi 启动方式 | 需 MCP client Python 3.11+、Verdi Tcl adapter、启动/保持 GUI、私有目录、可选 SSH；大窗口还需 PyNPI |
| 环境兼容 | 当前 L-2016.06 已实测可用 | 主要是 T-2022.06 验证；本机 2016 风险大；无 PyNPI 时无 headless 大查询 |
| 性能 | 每次调用起 `fsdbreport`/`fsdbdebug`；小 FSDB 约 0.1 s，大 FSDB 有固定 setup（公开基准约 5 s/次） | 复用已加载 GUI 会话（warm query 约 0.1 s；`sample_on_clock` 4×64 约 0.18 s 量级）；NPI 大查询有 10 s budget/resume |
| 交互/可视 | 无 GUI、无 cursor/window 操作 | 可加信号、设 cursor/time window、跳错误、source/goto；请求串行，非事务，用户移动窗口会影响上下文 |
| 并行/CI | 无共享 GUI，易并发/批处理 | GUI 线程串行；需处理锁/session/超时，不适合高并发 |
| 安全边界 | 简单 `WDBG_ROOTS` 路径限制；无任意代码执行 | 私有目录、无任意 Tcl/shell、source/log roots 限制；测试更系统但攻击面更大 |
| 维护 | 自研小工具，可改；能力有限 | 外部项目，能力全但版本敏感、需随 Verdi 升级同步 |
| 实证 | 本机全链路已跑通 | 盲测 3/3、每例 7 次调用；但配对试点显示简单 bug 两组都不用工具（不代表通用增益） |

**取舍建议**：

- **当前 L-2016.06 + headless 沙箱**：保留 `wdbg` 作为默认；driver/source 用 grep/静态分析/读 RTL；不强行上 `verdi_bridge`。
- **若升级到 T-2022.06+ 且能提供 Xvfb/Xvnc + PyNPI**：`verdi_bridge` 更值得用于“根因型”debug（driver trace/Temporal Flow/GUI 同步）；可与 `wdbg` 并存（不同 `serverName`，桥接按需启用），`wdbg` 继续做小窗、批处理、低成本采样。
- **若升级到含 Verdi Assistant 的 2026.x**：优先官方 Assistant/MCP 的专用 agents；但要确认 license、数据合规，以及 tool result 的截断/预算控制。

### 5.7 2016 版 Verdi 的 batch Tcl 能力实测（修正“只能 GUI”的直觉）

结论：**driver/load/source trace 以及 Temporal Flow 的生成，在 L-2016.06 上可以通过 `verdi -batch`（无需 DISPLAY）用 Tcl 完成；MCP 只是把这层 Tcl 包成工具。** 之前“`wdbg` 无 driver/source”是**当前原型未实现**，不是 2016 Verdi 不支持。

实测环境/方法：

- `verdi -batch -nologo -play script.tcl`；脚本内 `debImport -verilog|-sv -top <top> -f <filelist>`、`debLoadSimResult <fsdb>`；无需 X。示例：`verdi -batch` 运行不设 `DISPLAY`，返回 0；无窗口也能执行 `src*`/`tfg*` 命令（Verdi 仍打印 `/tmp/.X11-unix` 警告，可忽略）。
- 小设计 `bench/rtl/bench_top.v` + `bench/build/fsdb_kdb/wave.fsdb`；结果文件在 `examples/x_fsm/`，封装 CLI 在 `tools/verdi_batch.py`。

| 能力 | Tcl 命令 | 实测结果 |
|---|---|---|
| 静态 driver | `srcTraceDriver <signal>` | `tb.dut.crc` → `tb.dut .../bench_top.v 70`（reset 赋值；**首个 driver 不一定是故障行**） |
| active driver | `srcCreateWindow -scope <scope>`；`srcSetCursorTime <ticks>`；`srcActiveTrace -win <win> <signal>` | 光标 470 ns 时为 `... 83`（正常赋值行）；说明 active 分析在 batch 下可用 |
| load | `srcTraceLoad <signal>` | 返回 load 位置（本次为 TB `expected = crc ^ lfsr`，line 204；结果会受窗口/作用域影响） |
| source | `srcGetFileName` / `srcGetDefLine` / `srcGotoLine` | 返回文件、行号；可直接读源码片段（`srcGotoLine` 为 GUI 导航） |
| Temporal Flow | `tfgBehaviorAnalysis -scope ...`；`tfgGenerate -scope ... -ref 'sig#ticks' -startWithStmt -schFG`；`tfgGetWindow`；`tfgPrint -win ... -file ...` | 全部在 batch 下成功；`tfgGenerate` 生成 Flow View，`tfgPrint` 输出 14.5 KB PostScript（本机 `tfg_cli.ps`）；`tfgTrX -batchInput/-batchOutput` 也存在（用于 X 追踪，需正确 folder 名） |
| nState | `npi_nl_iterate/scan` 枚举 `npiNlFSMInst` + `fsmAnalyzeFSM -instance <FSM> -fsdb ... -output ...` | **已跑通**：NPI 递归枚举 `fsm_tb.dut.fsm_test:FSM0:3:13:FSM`，`fsmAnalyzeFSM` 输出 1.8 KB 报告（state table、转移条件、状态/转移命中数、未覆盖状态）。nState 窗口本身（`fsmOpen/fsmCreateWindow`）在 batch 下不可用。 |
| batch 持久化 | `after` + `vwait` | 在 `-batch` 下可运行事件循环（`after 1000`/`vwait` 成功），因此可做请求文件轮询的常驻 headless adapter；无需每次重载 design。 |

**命令输出/局限**：

- `srcTraceDriver` 返回“第一个 traced result”，这次是复位赋值行 70；要定位活动赋值要配合 `srcActiveTrace`（时间点）或 `srcTraceLoad`/`srcTraceFanIn`/Temporal Flow，并交叉验证。不要把它直接当结论。
- driver/load 的结果会随 nTrace 窗口/作用域/当前选中对象变化（同一例子无窗口时 `srcTraceDriver` 返回 83，有窗口时返回 70；`srcTraceLoad` 在 TB/RTL 间也不同）。MCP 工具应显式创建 scope window、设置时间，并在结果里带 `signal/scope/time/window` 上下文。
- `srcActiveTrace` 需要在创建 nTrace 窗口后设置 cursor time；不带窗口/时间会返回 `Can't find any value change before current time` 或选到 TB 端口连接行。
- Temporal Flow 的 `tfgGenerate`/`tfgPrint` 在 batch 下能生成视图，但输出是**视觉图（PostScript）**；如果 MCP 要返回 token 友好的文本，应优先用 `srcActiveTrace`/`srcTraceDriver`/`srcTraceLoad`，或 `tfgTrX -batchInput/-batchOutput`（X 追踪）并裁剪结果，而不是把 PS 原文塞进上下文。
- nState：`fsmAnalyzeFSM` 需要 nState 的 FSM instance 名；已通过 NPI 网表模型（`npi_nl_iterate -type npiNlInst` 递归，`npiNlInstType == 4` 即 `npiNlFSMInst`）在纯 headless 下自动发现实例名，再调用 `fsmAnalyzeFSM`。注意：若用 else 条件/宏分支，需把 `+define+` 一并传给 Verdi，保证编译分支与仿真一致（否则 active trace/源码行会落到错误分支）。

**MCP 可行性**：`tools/verdi_batch.py` 已把 `driver`/`load`/`source`/`active`/`temporal` 封装成命令行并输出 JSON（如 `{"ok":true,"found":true,"signal":"tb.dut.crc","time":"470ns","scope":"tb.dut","file":"...","line":83}`）。MCP server 只需：

1. 把上述命令作为 tool 的 `subprocess` 实现（或常驻 batch adapter 复用已加载 design/FSDB，避免每次 ~3 s 重载）；
2. 每次返回 `signal/scope/time/file/line/truncated` 等少量字段；
3. 对 `driver` 返回多个候选/需要上下文时做“假说验证”而不是单行裁决；
4. 把 `srcActiveTrace` 作为“某时刻的真实 driver”工具，`srcTraceDriver` 作为“静态候选”工具，命名/描述上区分。

因此 **`verdi_bridge` 做的 driver/source 能力并非其独有**；它只是把同样的 `srcTraceDriver`/`srcGetFileName` 等 Tcl 命令封装进 MCP（它在 GUI 会话中运行）。在 2016 上我们也可以用 batch 实现；代价是命令/窗口上下文更脆弱、需要自己处理。当前选择不默认接入 `verdi_bridge` 仍是环境/维护成本问题，不是“2016 做不到”。

### 5.8 当前 wdbg MCP 的能力与实测（新增 7 个因果工具）

**能力清单（11 个工具）**

| 工具 | 底层 | 返回（紧凑 JSON） | 典型用途 |
|---|---|---|---|
| `wave_signals` | VCD 解析 / `fsdbdebug` | `n`, `items:[path:width]`, `truncated` | 先找信号，避免猜名字 |
| `wave_table` | VCD 解析 / `fsdbreport` | `sig`,`rows:[[t,v...]]`,`truncated` | 小窗口按时钟沿/周期/跳变采样 |
| `wave_first` | VCD 解析 / `fsdbreport -exp` | `found`,`t_ns`,`v` | 先找事件时刻，最省 token |
| `verdi_driver` | `srcTraceDriver` | `scope/file/line` | 静态 driver 候选（可能是 reset/init 行） |
| `verdi_active` | `srcCreateWindow`+`srcSetCursorTime`+`srcActiveTrace` | `scope/file/line` | **指定时间的真实/active driver** |
| `verdi_load` | `srcTraceLoad` | `scope/file/line` | 找 load（结果受窗口影响） |
| `verdi_source` | `srcGetFileName`+`srcGetDefLine` | `file`,`line`,`lines[]`（±context） | 源码定义/上下文 |
| `verdi_connect` | `srcGetConnectedSignalList` | `count`,`signals[]` | 等价/连接信号（跨 TB/DUT 端口） |
| `verdi_temporal` | `tfgBehaviorAnalysis`+`tfgGenerate`+`tfgPrint` | `ba/gen/win/ps` | 生成 Temporal Flow 图（PostScript） |
| `verdi_fsm` | NPI `npiNlFSMInst` + `fsmAnalyzeFSM` | `instances[]`，可选 `report` | 自动发现 FSM 并导出状态/转移报告 |

**DSH 实测（新会话）**：10 个 `mcp__wdbg__*` 工具全部出现；调用均成功，例如：

- `verdi_driver`（`tb.dut.crc`）：`{"ok":true,"found":true,"scope":"tb.dut","file":".../bench_top.v","line":70}`
- `verdi_active`（`tb.dut.crc`, `470ns`）：`line=83`
- `verdi_fsm`（`fsm_tb`）：`fsm_count=1`，`instances=["fsm_tb.dut.fsm_test:FSM0:3:13:FSM"]`
- `verdi_temporal`：`ba=0/gen=0/win=.../print=0`，生成 `mcp_tfg.ps`（约 14.5 KB）
- 接入常驻会话前，每次 `verdi_*` 约 **2.9–3.5 s**（进程启动 + `debImport` + `debLoadSimResult` + 命令）；接入 `verdi_session.py` 后，MCP 同一设计/FSDB 首次约 2.9 s，后续 driver/active/load/source/connect 约 0.02–0.08 s，temporal 约 0.14 s；`wave_*` 小窗口约 0.1–0.3 s。

**为什么需要 `+define+`**：bug demo 的源码有 `` `ifdef INJECT_BUG `` 分支；不传 `+define+INJECT_BUG` 时 Verdi 解析的是 else 分支，active trace 不落到故障分支（甚至落到 TB 端口连接行）。把 `+define+INJECT_BUG` 写入 filelist（或工具传入）后，`verdi_active` 在 470 ns 精确返回故障行 **85**。因此 filelist/define 必须与产生 FSDB 的仿真配置一致。

### 5.9 前后对比实验（同一 bug，同一日志）

场景：`examples/bug_demo/bench_bug.v`，TB 参考模型报
`[MISMATCH] t=470000 cycle=39 crc=d0731fa0 exp=d0731ea0`（日志行 58 B）。

**路径 A：仅旧波形工具 `wave_*` + grep/读 RTL**

1. 读日志行（58 B）。
2. `wave_table` 400–480 ns（3 信号）→ 481 B；看到 465 ns 时 `crc=d0731fa0`、`in_data=c32e78a5`。
3. `grep 'crc <='` RTL → 3 个候选（lines 85、88、168），198 B。
4. 读 RTL 82–89 行（336 B），结合 `ifdef`/define 判断哪一行被编译/激活。

合计约 **1.07 KB**、4 次工具调用；**没有直接给出“当前时刻哪条赋值生效”**，要人/模型从候选推断。

**路径 B：新增因果工具**

1. 读同一日志行（58 B）。
2. `verdi_active`：`tb.dut.crc @470ns` → `{"file":"...","line":85}`，输出约 160 B；直接给出活动赋值行。
3. 读该行上下文 83–87 行（243 B）。

合计约 **461 B**、3 次调用；**直接给出活动赋值行**，不靠 grep 猜分支。字节数在示例中省约 **57%**，且证据强（active trace）而非推断。

注意：本示例很小；收益主要在“多候选 driver/多分支/共享同名信号”时放大。`verdi_*` 每次约 3 s，纯速度不如 `wave_*`（0.1–0.3 s）；这是精确因果证据换来的固定开销。

**同一实验的量化汇总（含耗时与工具开销）**

| 指标 | 旧路径（wave_* + grep/read） | 新路径（+verdi_*） | 变化 |
|---|---:|---:|---|
| bug 场景模型可见材料 | ~1,073 B | ~461 B | **-57%** |
| bug 场景工具调用 | 4 | 3 | -1 |
| 是否直接给出活动赋值行 | 否（候选推断） | **是（line 85）** | 证据更强 |
| bug 场景耗时（首次） | 0.08 s | 3.23 s（含加载） | 首次略慢 |
| bug 场景耗时（预热后） | 0.08 s | **0.04 s**（active，常驻会话） | 约 2× 快 |
| 长 FSM：状态采样 vs nState 报告（首次） | 23,110 B / 0.08 s | 1,809 B / 3.22 s | **-92% token**，首次略慢 |
| 长 FSM 预热后 | 0.08 s | **0.05 s**（报告，常驻会话） | 约 1.6× 快 |
| MCP 工具 schema（eager） | 2.1 KB / 3 工具 | 8.1 KB / 11 工具 | +6.0 KB（~1.5k token） |

结论：**新 MCP 的主要收益是“少 token、少轮次、证据更直接”**（尤其多候选 driver / 长 FSM 覆盖）。接入 `verdi_session.py` 后，同一 design/FSDB 的多次 causal 查询只付一次约 2.9 s 的加载成本，预热后约 0.02–0.14 s/次；如果只调用一次 causal 工具，仍比 `wave_*` 慢，这是“精确因果证据”的固定成本。`verdi_session.py` 还支持按 design/FSDB 复用、LRU 上限 4 个会话（`WDBG_SESSION_MAX`）、空闲 1800 s 退出（`WDBG_SESSION_IDLE`）和父进程存活检查，避免留下孤儿 Verdi 进程。

**nState 对比（长 FSM 运行 2000 周期，`fsm_long`）**

| 方式 | 输出 | 大小 | 耗时 | 说明 |
|---|---|---:|---:|---|
| 旧 `wave_table`（state 每时钟沿，2003 行） | JSON rows | **23,110 B** | 0.08 s | 只有值序列，不含转移条件/命中统计 |
| 新 `verdi_fsm`（NPI+`fsmAnalyzeFSM`） | 状态表/转移条件/命中数/未覆盖状态 | **1,809 B** | 3.22 s | 固定大小；长运行 token 优势明显 |

**“其他 Verdi 能力”评估**

已封装/值得封装：

- `srcTraceDriver`、`srcActiveTrace`、`srcTraceLoad`、`srcGetFileName/DefLine`、`srcGetConnectedSignalList`（已接入）。
- Temporal Flow（生成+打印已验证接入；文本化暂未做）。
- NPI netlist FSM 发现 + `fsmAnalyzeFSM`（已接入）。

暂不建议封装（或需要进一步验证）：

- `srcTraceFanIn/FanOut`：Tcl 参考显示返回值是 1/0（主要驱动 GUI 选中/导航），不直接返回列表；要拿列表需 NPI L1/其他 API，收益/复杂度不如现有 `verdi_connect`。
- `srcGotoLine`/`srcShow*`/`srcSearchString`：GUI 导航/文本搜索，headless 下 `grep`/`read` 已足够。
- `wv*`（nWave GUI 光标/缩放）：headless 无需 GUI；值查询已有 `wave_*`。
- `tfgTrX`（X 根因）：有 `-batchInput/-batchOutput`，但需要正确的 folder 名；当前缺少稳定 X 注入 fixture，尚未验证，可作为下一项。
- `fsmGetState/fsmGetTransition` 等 nState 窗口 API：batch 下窗口创建失败；已用 `fsmAnalyzeFSM` 报告替代。

### 5.10 `verdi_trx`：X 态根因追踪（tfgTrX batch）

已按 `tfgTrX` 的批量模式接入 MCP（工具名 `verdi_trx`）。一个可控的 X 传播 fixture：

```systemverilog
// examples/x_fsm/x_dut.sv
reg [7:0] uninit;                  // 从未初始化
always @(posedge clk) begin
  if (en) uninit <= din;
  mid  <= uninit + 8'h01;          // X 传播
  dout <= mid;                     // X 传播
end
```

波形（`x_tb.dut.dout` 在 25 ns 仍为 X）：

| 信号 | 25 ns | 35 ns |
|---|---|---|
| `uninit` | X（之后由 `en` 写为 A5） | A5 |
| `mid` | X | A6 |
| `dout` | X | A6 |

**有效调用方式（本机 2016 实测）**：

```bash
PY=/opt/eda/envs/oss/bin/python3.14
$PY tools/verdi_batch.py trx --top x_tb --filelist examples/x_fsm/x.f --lang sv \
    --fsdb examples/x_fsm/x_wave.fsdb \
    --signal x_tb.dut.dout --time 25ns --out examples/x_fsm/trx.rst
```

底层 Tcl（headless batch，无需 DISPLAY）：

```tcl
debImport -sv -top x_tb -f x.f
debLoadSimResult x_sim/x_wave.fsdb
tfgSetupTFV
tfgBehaviorAnalysis -scope {x_tb.dut} -loopUnroll 0 -clockSkew 0
tfgTrX -win [tfgGetWindow] -folder {x_tb.dut#25000} -time 25000 x_tb.dut.dout \
       -batchOutput trx.rst -showTracePath -causeCnt 1 -noBBox
```

**关键发现**：

- **必须同时给 `-time <ticks>` 和信号位置参数**；只给 `-folder`+`-time` 不产生结果（本机 2016 实测返回 0 且无输出）；`-time <ticks> <signal>` 才生效。
- `tfgSetupTFV` 在 2016 上存在且返回 1；`tfgBehaviorAnalysis` 后 `tfgGetWindow` 可得到窗口句柄。`tfgTrX` 会向已有 `.rst` 追加内容，工具会先删除旧文件避免脏数据。
- 本 fixture 返回（紧凑 JSON，约 350 B）：

```json
{"ok":true,"signal":"x_tb.dut.dout","time":"25ns","ticks":25000,
 "found":true,"root":"x_tb.dut.dout#25000.000",
 "causes":[{"signal":"x_tb.dut.uninit[7:0]","time":"0",
            "reason":"X from un-initialized storage element"}],
 "trace_path":["x_tb.dut.dout#25000","x_tb.dut.mid#15000","x_tb.dut.uninit#0"],
 "raw_chars":197}
```

  即根因是未初始化存储单元，路径 `dout#25ns ← mid#15ns ← uninit#0`；`causes[].reason` 来自 Verdi 文本输出。

**性能/边界**：

- 首次调用（加载 design+FSDB）约 **2.9 s**；常驻会话预热后同请求约 **0.06 s**。
- `tfgTrX` 在大/复杂设计上可能很慢且吃内存（公开实测在大型 SoC 上需要加 `-maxLev`、并要防 5–10 GB 级内存；本机小设计正常）。工具已透传 `--max-lev`；建议同时保留超时/内存保护，不要把复杂设计上的 tfgTrX 当作免费操作。
- 本机只验证了“未初始化寄存器→组合→寄存器”的传播；触发器/复位/多驱动/黑盒/跨模块的根因与 `-causeCnt`/`-noBBox` 行为未做全面验证；结果仍应结合 `verdi_active`/波形交叉验证。
- 对比手工路径（`verdi_active` 逐级 + `wdbg` 找 X 起始时间/信号），`verdi_trx` 一次调用直接给出根因与 trace path，但它依赖 Verdi 行为分析引擎，且边界（黑盒/长链）时可能退化。

---

## 6. 复现与文件

- 基准设计/结果/环境： [bench/README.md](../bench/README.md)
- 查询工具： [tools/wdbg.py](../tools/wdbg.py)、[tools/verdi_batch.py](../tools/verdi_batch.py)、[tools/verdi_session.py](../tools/verdi_session.py)、[tools/wdbg_mcp.py](../tools/wdbg_mcp.py)、[tools/README.md](../tools/README.md)
- 受控 bug 示例： [examples/bug_demo/bench_bug.v](../examples/bug_demo/bench_bug.v)、分析产物在 `examples/bug_demo/analysis/`
- 公开资料链接见 §7；仓库不包含第三方文档摘录/PDF，避免再分发版权内容。

本机常用环境：

```bash
export PATH=/opt/eda/bin:/usr/bin:/bin:/opt/eda/envs/oss/bin
export VCS_HOME=/home/eda/synopsys/vcs
export VERDI_HOME=/home/eda/synopsys/verdi
export NOVAS_HOME=$VERDI_HOME
export SNPSLMD_LICENSE_FILE=27000@localhost.localdomain
export LM_LICENSE_FILE=/home/eda/synopsys/scl/admin/license/Synopsys.dat
PY=/opt/eda/envs/oss/bin/python3.14
```

> Token 估算统一按 `bytes/4` 粗估（ASCII 文本/JSON；不同模型 tokenizer 会有差异）。本文的相对数量级差异（10× 以上）不受此影响。FSDB 是二进制，不能直接按字节折算 token；它必须经工具/转换后才能进入模型上下文。

---

## 7. 参考资料

外部：

- Synopsys, [Using AI to Debug More Quickly & Accurately](https://www.synopsys.com/blogs/chip-design/using-ai-to-debug-more-quickly-and-accurately.html)（Verdi Assistant、MCP server、Knowledge Assistant、VS Code 集成）
- SemiEngineering, [Faster Verification Debug With AI](https://semiengineering.com/faster-verification-debug-with-ai/)
- wavepeek, [Public performance guide for waveform formats](https://github.com/kleverhq/wavepeek/issues/17)（FSDB/VCD/FST 大小与查询基准）
- Tencent, [wave-mcp](https://github.com/Tencent/wave-mcp)（FST 37 工具、免 license、系统要求）
- RuihongY, [verdi_bridge](https://github.com/RuihongY/verdi_bridge)（18 个 live Verdi MCP 工具、盲测/配对试点）
- gokeshenzhen, [TraceWeave](https://github.com/gokeshenzhen/TraceWeave)（Verdi NPI + Source Graph；FSDB/VCD/FST）
- hjxxlogic, [fsdb-mcp](https://github.com/hjxxlogic/fsdb-mcp)（pynpi + FSDB MCP）
- HuaBanXingKong, [fsdb-cli](https://github.com/HuaBanXingKong/fsdb-cli)（fsdbreport 封装；2018 pynpi 限制）
- HsinTiger, [rtl-waveform-debug](https://github.com/HsinTiger/rtl-waveform-debug)（VCD→WaveJSON + DeepSeek skill）
- chipweaver, [veripower PR #8](https://github.com/chipweaver/veripower/pull/8)（失败 FSDB + `fsdbreport` L1 + 受控实验 L2）
- EcrioniX, [Verdi Debug Tool guide](https://ecrionix.org/tools/verdi/)（Temporal Flow/nSchema/nState/cross-probing 概述）

本机：

- Verdi 文档：`/home/eda/synopsys/verdi/doc/verdi3.pdf`、`VerdiTut.pdf`、`nAnalyzer.pdf`（nTrace/nState/nSchema/Temporal Flow 等）
- 本机版本：Verdi3_L-2016.06-1；无 Assistant/MCP/PyNPI；`fsdbdebug`/`fsdbreport`/`fsdbextract`/`fsdb2vcd`/`fsdb2ns` 等可用
- 本报告实测原始输出：`bench/results/`、`examples/bug_demo/analysis/`（大波形/运行日志不提交；按 bench/README 与 examples README 重跑）
