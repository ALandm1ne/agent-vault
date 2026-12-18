# 更新日志

## [0.1.0] - 2026-12-18

### 新增

- 首个公开版本，提供 Obsidian + AI Agent 本地学习知识库的 7 步 `vault-init` 安装向导。
- 支持通过 JSON 和 `installer/bootstrap.py --config` 无交互安装，并提供路径只读探测。向导使用 BIT 预设，CLI 也支持通用高校预设。
- 内置截止日期跟踪、作业整理、互动自学和资料归档四项技能。可选延河课堂录播与字幕检索、课堂截图精简及页码追溯。
- 提供 `todo_ddl.py` 与 `vault_audit.py`，用于汇总待办、检查链接和目录结构。
- 安装前确认隐私与写入范围。共享配置与本机路径、模型分开保存，安装器在同级目录暂存并校验生成内容后发布。

[0.1.0]: https://github.com/ALandm1ne/agent-vault/releases/tag/v0.1.0
