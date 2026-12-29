# wdbg-mcp

面向 AI 调试的 **VCS + Verdi 波形/因果 MCP server + DSH skill**。
目标：让模型用少量 token 查波形、定位驱动/源码行、看 FSM 覆盖、追 X 态根因，而不是把整个 VCD/FSDB 读进上下文。

> 非 Synopsys 官方项目；不包含 VCS/Verdi。使用需遵守 Synopsys 许可；脚本只在本地调用已安装的 Verdi/VCS。

## 特性

- **11 个 MCP 工具**：3 个波形查询 + 8 个 Verdi 因果/源码/FSM/X 追踪工具。
- **紧凑 JSON**：按时间窗/信号裁剪，带截断提示；不返回整段波形。
- **headless**：Verdi 分析走 `verdi -batch`，不需要 DISPLAY。
- **常驻会话**：`verdi_session.py` 复用已加载的 design/FSDB；首次约 2.9 s，后续约 0.02–0.14 s/次。
- **DSH skill**：`skill/wdbg-debug/` 提供工具选择、token 预算、常见坑（不重复 schema）。
- **可复现实验**：VCD vs FSDB 基准、bug 示例、X 态 fixture、FSM fixture 都在本仓库。

## 目录

```text
tools/
  wdbg.py            # VCD 原生解析 / FSDB(fsdbreport, fsdbdebug) 紧凑查询 CLI
  wdbg_mcp.py        # MCP stdio server（11 个工具）
  verdi_batch.py     # headless Verdi Tcl CLI：driver/active/load/source/connect/temporal/fsm/trx
  verdi_session.py   # 常驻 Verdi batch 会话（MCP 内部使用）
  README.md          # 工具细节与踩坑
docs/
  REPORT.md          # 实测报告：VCD/FSDB、MCP、Verdi 能力、token 对比
  PLAYBOOK.md        # 省 token 的 AI debug 流程速查
skill/wdbg-debug/SKILL.md
config/dsh-wdbg-mcp.example.yml
bench/               # VCD vs FSDB 受控基准（源码 + 结果）
examples/bug_demo/   # 可控 bug 示例 + 小分析产物
examples/x_fsm/      # X 态传播 fixture + FSM fixture
```

## 环境要求

- Python **3.10+**（本机实测 3.14）；只依赖标准库。
- Verdi/VCS（`verdi_*` 工具需要有效的 `verdi`/`fsdb*`/license；`wave_*` 读 VCD 不需要 license）。
- 典型环境变量：

```bash
export VERDI_HOME=/path/to/verdi
export NOVAS_HOME="$VERDI_HOME"
export SNPSLMD_LICENSE_FILE=27000@localhost.localdomain
export LM_LICENSE_FILE=/path/to/Synopsys.dat   # 视安装而定
export PATH="$VERDI_HOME/bin:/opt/eda/bin:$PATH"
```

## 快速开始

```bash
git clone <this-repo-url> wdbg-mcp
cd wdbg-mcp
PYTHON=python3   # 确保 >= 3.10
```

### 作为 MCP server 注册

DSH web profile：把 `config/dsh-wdbg-mcp.example.yml` 的 `insert` 片段合并到
`~/.dsh/profiles/web/cordis.patch.yml`（不要覆盖已有配置），把占位路径替换为实际路径，
然后**新建一个会话**（或按 DSH 方式重载）。

通用 MCP 客户端（示例）：

```json
{
  "mcpServers": {
    "wdbg": {
      "command": "python3",
      "args": ["/abs/path/to/wdbg-mcp/tools/wdbg_mcp.py"],
      "env": {
        "VERDI_HOME": "/path/to/verdi",
        "NOVAS_HOME": "/path/to/verdi",
        "SNPSLMD_LICENSE_FILE": "27000@localhost.localdomain",
        "WDBG_ROOTS": "/path/to/design:/path/to/sim"
      }
    }
  }
}
```

`WDBG_ROOTS` 是可选的可读文件路径白名单（冒号分隔）；不设置时不限制路径。

### 安装 skill（DSH）

```bash
mkdir -p ~/.dsh/skills
cp -r skill/wdbg-debug ~/.dsh/skills/
```

新开会话后可用 `wdbg-debug`；正文在每次加载时重读，DIRECT 编辑即可。

## 工具

| 工具 | 说明 |
|---|---|
| `wave_signals` | 按 scope/pattern 查信号名、位宽 |
| `wave_table` | 小时间窗按 `edge`/`period`/`transitions` 采样 |
| `wave_first` | 找第一个满足条件的时间（最省 token 的事件定位） |
| `verdi_driver` | `srcTraceDriver` 静态 driver 候选 |
| `verdi_active` | `srcActiveTrace` 指定时刻的 active driver |
| `verdi_load` | `srcTraceLoad` load 位置 |
| `verdi_source` | 文件/定义行 + 上下文 |
| `verdi_connect` | 连接/等价信号 |
| `verdi_temporal` | Temporal Flow 生成 + PostScript |
| `verdi_fsm` | NPI 自动发现 FSM + `fsmAnalyzeFSM` 报告 |
| `verdi_trx` | `tfgTrX` X 态根因追踪（返回 causes/trace_path） |

参数和限制见 [tools/README.md](tools/README.md)。

## 最小示例

### Bug demo：从日志到活动赋值行

```bash
cd examples/bug_demo
export VERDI_HOME=/path/to/verdi
export PATH="$VERDI_HOME/bin:$PATH"
bash run.sh          # 编译仿真，产出 build/wave.fsdb，打印 [MISMATCH]

# 1) 小窗看波形（可选）
python3 ../../tools/wdbg.py table build/wave.fsdb \
  --sig tb.dut.crc,tb.dut.state,tb.dut.in_data \
  --t0 400ns --t1 480ns --step edge --clock tb.clk --max-rows 10

# 2) 470ns 的 active driver
python3 ../../tools/verdi_batch.py active --top tb \
  --filelist bench_bug.f --fsdb build/wave.fsdb \
  --signal tb.dut.crc --time 470ns
```

输出应指向 `bench_bug.v` 的故障行（本机 2016 实测为 85）。`bench_bug.f` 含 `+define+INJECT_BUG`，与仿真一致；否则 Verdi 会解析到另一分支。

### X 态根因

```bash
cd examples/x_fsm
export VERDI_HOME=/path/to/verdi
bash run.sh x        # 生成 x_wave.fsdb
python3 ../../tools/verdi_batch.py trx --top x_tb --filelist x.f --lang sv \
  --fsdb x_wave.fsdb --signal x_tb.dut.dout --time 25ns --out trx.rst
```

应返回未初始化寄存器 `x_tb.dut.uninit[7:0]` 与路径 `dout#25000 → mid#15000 → uninit#0`。

### FSM 报告

```bash
cd examples/x_fsm
bash run.sh fsm      # 生成 fsm_long.fsdb
python3 ../../tools/verdi_batch.py fsm --top fsm_tb_long --filelist fsm_long.f --lang sv
# 把返回的 instances[0] 传给 --instance，并加 --fsdb fsm_long.fsdb --out fsm_report.log
```

## 实测摘要（本机 CentOS 7 / VCS+Verdi L-2016.06）

| 指标 | VCD | FSDB | FSDB+KDB |
|---|---:|---:|---:|
| 100k 周期波形 | 37.58 MB | 2.09 MB | 2.09 MB |
| 编译 wall（3 次） | 0.72–0.76 s | 0.80–0.81 s | 0.93–0.96 s |
| 仿真 CPU | 0.19–0.20 s | 0.31–0.34 s | 0.31–0.34 s |
| 100 ns 窗口查询 | 0.31 s | 0.10 s | 同左 |

- FSDB 文件约为 VCD 的 **1/18**；小规模下 VCD 写入 CPU 更低，但反复查询/源级 debug 用 FSDB 更划算。
- MCP 常驻会话：**首次约 2.9 s**（加载 design+FSDB），**后续约 0.02–0.14 s/次**；`wave_*` 小窗约 0.08–0.3 s。
- bug 示例：材料约 1,073 B → 461 B（−57%），且 `verdi_active` 直接给活动赋值行；长 FSM：波形采样 23,110 B → nState 报告 1,809 B（−92%）。
- MCP `tools/list` 11 个工具约 **8.1 KB**（~2.0k token）；工具少或配 `toolLoading: on-demand` 更省上下文。

完整数据、Verdi MCP 生态、Temporal Flow/FSM/X 细节见 [docs/REPORT.md](docs/REPORT.md) 和 [docs/PLAYBOOK.md](docs/PLAYBOOK.md)。

## 重要限制

- `verdi_*` 依赖 `verdi -batch`；无 license 时只能用 `wave_*`（VCD）或外部工具。
- 条件编译 `` `ifdef `` 时，filelist 必须包含与仿真一致的 `+define+`，否则源码分支/active trace 可能指错。
- `verdi_driver` 返回的是**第一个**静态 driver，可能是复位/初始化行；要当前生效赋值用 `verdi_active`。
- `verdi_trx` 在复杂设计上可能很慢、吃内存；用 `max_lev`/`timeout` 保护，并交叉验证。
- `verdi_temporal` 输出 PostScript 图（视觉），不直接适合 token；文本根因优先 `verdi_active`/`verdi_trx`。
- `verdi_*` 首次加载约 3 s；只调用一次时可能不如小窗 `wave_*`。

## License

MIT。见 [LICENSE](LICENSE)。

## 参考

- 工具/踩坑：[tools/README.md](tools/README.md)
- 报告：[docs/REPORT.md](docs/REPORT.md)
- 流程：[docs/PLAYBOOK.md](docs/PLAYBOOK.md)
- Skill：[skill/wdbg-debug/SKILL.md](skill/wdbg-debug/SKILL.md)
