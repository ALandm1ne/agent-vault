# AGENTS.md — agent-vault 安装器仓库

　　本仓库是 **Obsidian + AI Agent 大学生个人知识库** 的交互式安装器（Installer Repository），**本身不是日常使用的 Obsidian Vault**。

## 入口路由

- 当用户打开本仓库并表达「初始化」「安装」「搭建我的 Vault」「开始」「怎么用」或类似意图时，**必须立即读取并严格按步骤执行** [.agents/skills/vault-init/SKILL.md](.agents/skills/vault-init/SKILL.md)。
- 严禁跳过 `vault-init` 中的欢迎与隐私确认、多选二次确认、写入前的点击确认步骤。
- 安装写入用户指定的目标目录（`target_dir`）与库外工作目录。已有目标目录须经用户明确确认才可整体替换。临时配置按向导存放在系统临时目录，安装器工作树保持原样。
- 若用户明确希望使用命令行无交互生成，可参考 [README.md](README.md) 中的 `python -B installer/bootstrap.py --config <config.json>` 用法。
