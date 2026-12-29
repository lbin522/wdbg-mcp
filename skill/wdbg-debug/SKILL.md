---
name: wdbg-debug
description: 用 wdbg MCP 做 AI 辅助的 VCS+Verdi 波形/因果调试，省 token 且少轮次。适用于：仿真失败定位、波形查询、driver/load/source trace、Temporal Flow、FSM 覆盖、X 态根因追踪。触发词：Verdi 调试、波形调试、FSDB、VCD、fsdbreport、verdi_active、X 态、状态机调试、debug 根因。
---

# wdbg-debug（一页速查）

完整论证与实测见仓库 `docs/REPORT.md`；流程骨架见 `docs/PLAYBOOK.md`；工具细节/限制见
`tools/README.md`。本文只放决策与约束，不重复 schema。若把 skill 安装到 `~/.dsh/skills/`，
请用克隆仓库的绝对路径访问上述文档。

## 0. 前提与边界

- MCP server 名 `wdbg`（DSH web profile，stdio 启动本地 `tools/wdbg_mcp.py`），不是 Synopsys Verdi Assistant，也不是 `verdi_bridge`。
- 当前 11 个工具：`wave_signals`、`wave_table`、`wave_first`；`verdi_driver`、`verdi_active`、`verdi_load`、`verdi_source`、`verdi_connect`、`verdi_temporal`、`verdi_fsm`、`verdi_trx`。
- 需要 `VERDI_HOME=/path/to/verdi` 与有效 license；`verdi_*` 走 headless `verdi -batch` 常驻会话。
- 没有 Verdi license 时，只用 `wave_*`（VCD 也能读）或外部工具。

## 1. 工具选择（按问题类型）

| 问题 | 先用 | 再看 |
|---|---|---|
| 不知道信号名 | `wave_signals`（限定 scope + limit） | — |
| 某时刻/某事件是否存在 | `wave_first` | `wave_table`（小窗） |
| 看时序/握手是否错 | `wave_table`（`edge`/`period`/`transitions`） | `verdi_active` 定位赋值行 |
| 某信号当前由哪条赋值驱动 | `verdi_active`（给 time+fsdb） | `verdi_driver`（静态候选） |
| 静态 driver/load/源码行 | `verdi_driver`/`verdi_load`/`verdi_source` | `verdi_connect` |
| 跨 TB/DUT 等价/连接 | `verdi_connect` | — |
| FSM 状态/转移/覆盖率 | `verdi_fsm`（先列实例，再出报告） | `wave_table` 查具体时刻 |
| X 态从哪来 | `verdi_trx`（一次给根因+路径） | `verdi_active` 交叉验证 |
| 视觉因果图 | `verdi_temporal`（PostScript，非文本） | 文本根因优先 `verdi_active`/`verdi_trx` |

## 2. 调用约定

- 公共参数：`top` + `filelist`（或 `design[]`）+ `signal`；`verdi_active`/`verdi_trx` 还需 `fsdb` + `time`（如 `470ns`/`25ns`）。
- 有 `` `ifdef `` 条件分支时，`filelist` 必须带与仿真一致的 `+define+<宏>`；否则 Verdi 解析的源码分支与 FSDB 不符，`verdi_active` 会指错行。
- `verdi_fsm` 两步：先 `verdi_fsm(top,filelist,lang)` 取 `instances[]`；再把精确 `instance` + `fsdb` 传入拿报告。
- `verdi_trx` 返回 `causes[]` 与 `trace_path[]`；`tfgTrX` 只验证过未初始化寄存器→组合→寄存器的传播，黑盒/长链可能退化，务必交叉验证。

## 3. 省 token 预算（硬约束）

- 每轮只问一个假设；信号 3–6 个；时间窗 ≤ 32 个时钟周期；输出 ≤ 1 KB。
- 先 `wave_first` 找事件，再 `wave_table` 看窗口；不要一上来 dump 大窗口。
- 不把原始 VCD/FSDB 或整段 `.rst` 塞进上下文；工具 JSON 已裁剪，`.rst` 只在需要时 `read` 局部。
- `verdi_driver` 可能返回 reset/init 行；要“当前生效赋值”优先 `verdi_active`；多候选时不要只凭一个行号下结论。
- `wave_*` 不支持位选条件；需要位选先取整信号再后处理，或用 `srcTraceDriver -range` 场景另行处理。

## 4. 性能与生命周期

- `verdi_*` 首次加载 design+FSDB 约 2.9 s；常驻会话复用时约 0.02–0.14 s/次；`wave_*` 小窗约 0.08–0.3 s。
- 只调用一次 causal 工具时，`verdi_*` 的固定加载成本可能不划算；先在纯日志/小窗能解决时不要上 `verdi_*`。
- 会话按 `(top, filelist/design, fsdb, lang)` 复用，LRU 上限 4（`WDBG_SESSION_MAX`），空闲 1800 s 退出（`WDBG_SESSION_IDLE`），父进程退出会清理。
- `verdi_trx` 在大/复杂设计上可能很慢、吃内存；加 `max_lev` 并设合理超时，不要把 tfgTrX 当免费操作。
- 修改 RTL/重跑 FSDB 后，MCP 可能仍持有旧会话；新开会话或重启 MCP 最稳（会话 key 含文件 mtime，但仅改 RTL 不重建 FSDB 时仍建议重启）。

## 5. 推荐六步流程

1. **日志分诊**：取首个错误时间/周期、期望/实际、seed；先判断能否只靠日志/源码解决。
2. **小窗定位**：`wave_first` → `wave_table`；确认出错信号与时刻。
3. **因果/源码**：`verdi_active`（活跃赋值）或 `verdi_driver`/`verdi_source`；状态机用 `verdi_fsm`，X 用 `verdi_trx`。
4. **一句可证伪假设**：用一个最小查询确认/否证。
5. **受控实验**：只改一个条件/变量，最小激励重跑，对比 pass/fail 或波形。
6. **记录**：时间、信号、源码行、命令、结果写小文件；回归验证；不要把大结果留在上下文。

## 6. 常见坑

- `fsdbreport` 输出可能带前导 `*`/时间单位差异；`wdbg` 已统一为 ns。
- `verdi_temporal` 是视觉 PostScript 图，不是紧凑文本图；token 敏感时用 `verdi_active`/`verdi_trx`。
- `srcTraceFanIn/FanOut`、`wv*` GUI 命令、nState 窗口 API 未封装（headless 不适合/返回非列表）；文本搜索用 grep/read。
- `tfgTrX` 的 `-time` 模式必须同时给 `-time <ticks>` 和信号位置参数；工具已封装正确形式，不要手写简化版。
