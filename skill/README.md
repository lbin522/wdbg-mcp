# wdbg-debug skill

一页版决策/预算/坑位速查，面向 DSH/Claude/Codex 等支持 skill 的 agent。

## 安装（DSH）

```bash
mkdir -p ~/.dsh/skills
cp -r wdbg-debug ~/.dsh/skills/
```

新开会话即可在 skill 目录看到 `wdbg-debug`。正文在每次加载时重读，直接修改
`~/.dsh/skills/wdbg-debug/SKILL.md` 即可。

skill 不包含工具 schema 或实现，只引用本仓库的 `docs/REPORT.md`、`docs/PLAYBOOK.md`
和 `tools/README.md`；使用时请保留本仓库（或把引用路径改为实际克隆路径）。
