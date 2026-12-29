# wdbg — 面向 AI debug 的紧凑波形查询

`wdbg.py` 把 VCD/FSDB 变成小体积、可截断、结构化的查询结果，避免把原始波形塞进模型上下文。

## 快速使用

```bash
PY=${PYTHON:-python3}   # Python >= 3.10
W=.../wave.fsdb            # 或 wave.vcd

# 1) 找信号（先限定 scope，别一次列全芯片）
$PY wdbg.py signals $W --scope tb.dut --limit 20

# 2) 在错误时间附近，按时钟沿采样 3~6 个信号，最多 32 个周期
$PY wdbg.py table $W \
  --sig tb.dut.crc,tb.dut.state,tb.dut.in_data \
  --t0 400ns --t1 480ns --step edge --clock tb.clk --max-rows 10

# 3) 先找事件（比直接 dump 窗口更省）
$PY wdbg.py first $W --when "tb.dut.state==3 & tb.dut.in_data==c32e78a5" \
  --t0 400ns --t1 480ns

# 4) 只看变化（适合找首个跳变/毛刺）
$PY wdbg.py table $W --sig tb.dut.out_valid,tb.dut.rd_ptr \
  --t0 990000ns --t1 990100ns --step transitions --max-rows 20
```

FSDB 需要 Verdi 的 `fsdbreport`/`fsdbdebug`/`fsdb2vcd`；如果 `VERDI_HOME` 未设置，默认使用
`$VERDI_HOME` 或脚本内置默认值。VCD 只依赖 Python 标准库。

## 输出约定

- 时间统一为 ns；总线默认十六进制。`sig` 给出信号名和位宽，`rows` 是
  `[time_ns, v1, v2, ...]`，避免每行重复列名。
- `truncated: true` 时同时给出 `total_rows` 和 `hint`；请缩小 `t0..t1` 或增大
  `--max-rows`，不要把截断结果当完整证据。
- `step=edge` 使用时钟沿采样；`step=period` 使用固定周期；`step=transitions`
  只输出所选信号发生变化的时间点（VCD 从 `t0` 之后的跳变开始；FSDB 的
  `fsdbreport` 可能在 `t0` 给一行初始值，时间窗边界请结合 `v0`/记录使用）。
- `v0` 是 VCD 在 `t0` 时的值（FSDB 没有单独 `v0` 字段）。

## 作为 MCP server 使用

`wdbg_mcp.py` 是不依赖第三方包的 MCP stdio server，当前暴露 **11 个工具**：
`wave_signals`、`wave_table`、`wave_first`，以及
`verdi_driver`、`verdi_active`、`verdi_load`、`verdi_source`、`verdi_connect`、
`verdi_temporal`、`verdi_fsm`、`verdi_trx`。

### 已接入本机 DSH（web profile）

- 注册位置：`/root/.dsh/profiles/web/cordis.patch.yml` 的 `insert` 条目
  `id: wdbg-mcp`、`serverName: wdbg`。
- 启动命令：`python3 <repo>/tools/wdbg_mcp.py`
  （stdio；已注入 `VERDI_HOME/NOVAS_HOME/license/PATH/WDBG_ROOTS`）。
- 模型可见工具：`mcp__wdbg__wave_*` 与 `mcp__wdbg__verdi_*`（共 11 个）。
- 验证：使用新建的 DSH 会话（同 web profile）确认工具均出现，并实际调用：
  - `wave_signals` 对 `examples/bug_demo/build/wave.fsdb`、`scope=tb.dut`、`limit=5`
    返回 `{"fmt":"fsdb","n":25,"items":[...],"truncated":true}`；
  - `wave_first` 在 400–480 ns 命中 `state=3 & in_data=c32e78a5` 于 460 ns。
  - `verdi_driver` / `verdi_active` 返回 `bench_top.v` 行 70/83；
    `verdi_fsm` 返回 `fsm_count=1`。
- 身份确认：这是**本地自研 `wdbg_mcp.py`**，不是 Synopsys Verdi Assistant/MCP、
  不是 `verdi_bridge`、也不是 `wave-mcp`。`wdbg_mcp.py` 只实现 `initialize`、
  `tools/list`、`tools/call`，不暴露 resources，也不依赖任何官方 Verdi MCP。
- 原配置已备份为 `/root/.dsh/profiles/web/cordis.patch.yml.bak.20261228_181605`。
  如要停用：删除 `cordis.patch.yml` 中 `wdbg-mcp` 的 `insert` 条目并重启/新开会话；
  不要覆盖其他无关配置。
- 注意：已运行的旧会话/旧 turn 可能不会立即看到新 MCP 工具；新开一个会话最稳妥。
  修改 profile 配置可触发 wdbg MCP 在运行中重载（本轮因把 `toolCallTimeoutMs` 从 120000 调到 180000 而重载）。
- **常驻会话**：MCP 的 `verdi_*` 工具由 `verdi_session.py` 按 `(top, filelist/design, fsdb, lang)` 复用常驻
  `verdi -batch` 进程；首次约 2.9 s（加载 design/FSDB），后续同请求约 0.02–0.14 s。默认最多 4 个会话
  （`WDBG_SESSION_MAX`），空闲 1800 s 退出（`WDBG_SESSION_IDLE`），并检查父进程存活；MCP 退出时清理。
  `verdi_batch.py` 作为命令行使用时仍走一次性模式（便于单次/对照）。
- 工具 schema 开销：eager 模式下 `tools/list` 约 8.1 KB（~2.0k token）；如果只偶尔用波形，
  可在 profile 里把 `toolLoading: on-demand`，由 agent 按需加载，减少常驻上下文。

示例客户端配置：

```json
{
  "mcpServers": {
    "wdbg": {
      "command": "python3",
      "args": ["/abs/path/to/wdbg-mcp/tools/wdbg_mcp.py"],
      "env": {
        "VERDI_HOME": "/path/to/verdi",
        "WDBG_ROOTS": "/path/to/design:/path/to/sim"
      }
    }
  }
}
```

我们自己的 `tools/list` 当前 11 个工具约 8.1 KB（约 2.0k tokens），说明“工具 schema 本身也吃上下文”；
工具越多，启动成本越高。若只在少数场景使用，可在 DSH profile 把 `toolLoading` 设为 `on-demand`，
或保留 3 个 `wave_*` 工具、按需启用 `verdi_*`。

## 局限

- FSDB 每次调用都会启动一次 `fsdbreport`/`fsdbdebug`（本机 2 MB 文件约 0.1 s；
  公开大文件基准约 5 s/次）。大文件、多轮交互应使用 Verdi MCP/NPI 长会话、
  FSDB 切片或 FST（wave-mcp 等）来复用已加载数据。
- `wdbg.py` 本身只做波形值/事件查询；driver/load/source/active/temporal/FSM 由
  `verdi_batch.py`（以及 `wdbg_mcp.py` 的 `verdi_*` 工具）封装 Verdi batch Tcl 实现。
  没有 Verdi 时再用静态源码分析/搜索。
- 不支持对信号做位选（如 `in_data[7:0]`）作为查询条件；请查询整信号后在
  后处理中看字段，或扩展工具。
- 当前 `--t1` 必填是有意的：窗口越大，token 和解析成本越高。

## Verdi 命令行因果查询（`verdi_batch.py`）

`wdbg.py` 只包了波形值/事件；**2016 Verdi 本身有 driver/load/source/Temporal Flow 的 Tcl 命令**，
可以用 `verdi -batch -nologo -play script.tcl`（无需 DISPLAY）调用。已封装：

```bash
PY=${PYTHON:-python3}   # Python >= 3.10
export VERDI_HOME=/path/to/verdi
export SNPSLMD_LICENSE_FILE=27000@localhost.localdomain

# 静态 driver 候选（返回 scope/file/line）
$PY verdi_batch.py driver --top tb --design bench/rtl/bench_top.v \
    --signal tb.dut.crc

# 指定仿真时刻的真实/active driver（需要 FSDB；--time 支持 ns）
$PY verdi_batch.py active --top tb --design bench/rtl/bench_top.v \
    --fsdb bench/runs/fsdb_kdb/wave.fsdb --signal tb.dut.crc --time 470ns

# load / 源码定义
$PY verdi_batch.py load --top tb --design bench/rtl/bench_top.v --signal tb.dut.crc
$PY verdi_batch.py source --top tb --design bench/rtl/bench_top.v \
    --signal tb.dut.crc --context 2

# Temporal Flow 生成 + PostScript 输出（视觉图，不直接适合 token）
$PY verdi_batch.py temporal --top tb --design bench/rtl/bench_top.v \
    --fsdb bench/runs/fsdb_kdb/wave.fsdb --scope tb.dut \
    --ref 'tb.dut.crc#470000' --out /tmp/tfg

# 连接/等价信号
$PY verdi_batch.py connect --top tb --design bench/rtl/bench_top.v --signal tb.dut.crc

# FSM 自动发现 + 生成 nState 报告
$PY verdi_batch.py fsm --top fsm_tb --filelist examples/x_fsm/fsm_tb.f --lang sv \
    --fsdb examples/x_fsm/fsm_wave.fsdb \
    --instance 'fsm_tb.dut.fsm_test:FSM0:3:13:FSM' --out fsm_rpt.log

# X 态根因追踪（tfgSetupTFV + tfgBehaviorAnalysis + tfgTrX -batchOutput）
$PY verdi_batch.py trx --top x_tb --filelist examples/x_fsm/x.f --lang sv \
    --fsdb examples/x_fsm/x_wave.fsdb \
    --signal x_tb.dut.dout --time 25ns --out trx.rst
```

实测注意：

- `srcTraceDriver` 返回**第一个** driver；本机例子返回 reset 赋值（line 70），不代表故障行。要定位活动赋值请用 `active`（`srcActiveTrace` + `srcSetCursorTime`）或 Temporal Flow，并交叉验证。
- driver/load 结果受 nTrace window/作用域/选中对象影响；同一信号无窗口和有窗口可能返回不同行。工具应显式带 `scope/time` 上下文。
- `active` 需要先创建 nTrace window 并设置 cursor time；直接调用 `srcActiveTrace` 可能报 "Can't find any value change..."。
- `temporal` 需要 FSDB；`tfgGenerate`/`tfgPrint` 在 batch 下可跑，但输出是 PostScript 图。若只要文本，优先用 `active`/`driver`/`load`；`tfgTrX -batchInput/-batchOutput` 可用于 X 追踪（需正确的 folder 名）。
- nState：`fsmAnalyzeFSM` 需要精确 FSM instance 名；已通过 NPI 网表模型（`npi_nl_iterate -type npiNlInst` 递归，`npiNlInstType==4` 即 `npiNlFSMInst`）自动发现，然后生成报告。nState 窗口类命令（`fsmOpen`/`fsmCreateWindow`）在 `-batch` 下不可用，但报告路径可用。
- `verdi_batch.py` 每次 `verdi -batch` 都要重新 `debImport` + `debLoadSimResult`（本机小设计约 3 s）；MCP 通过 `verdi_session.py` 复用常驻进程（首次约 2.9 s，后续约 0.02–0.14 s）。每次请求会重新创建 nTrace 窗口，避免上一次 `srcTraceLoad`/active trace 的窗口状态影响下一次结果。
- **宏/条件编译**：如果 RTL 有 `` `ifdef ``，filelist 里必须带对应的 `+define+<宏名>`，与仿真一致；否则 Verdi 解析的源码分支与 FSDB 不一致（active trace 会指错行）。示例：`examples/bug_demo/bench_bug.f` 末尾有 `+define+INJECT_BUG`。
- **FSM 发现与报告**（`verdi_fsm`）：先不带 `--instance` 调用，得到 NPI 枚举的 FSM instance 名；再把 `--instance` + `--fsdb` 传入生成 nState 报告。nState 的窗口类命令在 `-batch` 下不可用，但 `fsmAnalyzeFSM` 报告可用。
- **Temporal Flow**：`verdi_temporal` 输出 PostScript 图（视觉），不直接适合 token；需文本根因时优先 `verdi_active`/`verdi_driver`/`verdi_trx`。
- **X 追踪（`verdi_trx`）**：先用 `tfgSetupTFV`（或 `tfgBehaviorAnalysis` 初始化），再用 `tfgTrX -folder <scope>#<ticks> -time <ticks> <signal> -batchOutput <rst> -causeCnt N -noBBox -showTracePath`。`-time` 模式要同时给 `-time <ticks>` 和 signal 位置参数；只给 `-time` 不生效（本机 2016 实测）。`tfgTrX` 会向已有 `.rst` 追加，工具已先删除旧文件。返回解析出的 `causes[]`（signal/time/reason）与 `trace_path[]`。`tfgTrX` 在大/复杂设计上可能很慢且占内存，建议加 `--max-lev`（工具透传 `-maxLev`）并注意超时/内存；本机小设计实测 25 ns 的未初始化寄存器根因定位正常，FF/组合/时钟路径未做全面验证。
- **不支持/不适合 headless**：`srcTraceFanIn/FanOut`（Tcl 返回 1/0，主要驱动 GUI 选择）、`srcGotoLine`、`wv*` GUI 光标/缩放、nState 窗口 API。文本搜索用 grep/read 即可。
