# agent-vault

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](./LICENSE)

> 从零搭建面向大学生的 **Obsidian + AI Agent 个人学习知识库（Agent Vault）**，安装向导已适配北京理工大学（BIT）。

## 这是什么？为什么要做它？

**agent-vault** 是一个交互式知识库安装器仓库。它帮你在本地搭建一个**专门打理大学日常学习的笔记文件夹**（用通用的 Markdown 纯文本保存，随时可带走），并在里面配好一套给 AI 看的**「使用说明与工具箱」**——让 AI 不只是陪你聊天，而是能直接读懂你的课程目录，帮你盯作业、理课件、一步步辅导自学。

它主要解决大学生日常学习与使用 AI 时的四个痛点：

1. **DDL 与通知四散**：乐学、延河课堂、MOOC、头歌、微信/QQ 群各自发作业，容易漏交或把“写完了”当成“提交了”。本库集中登记各平台任务，用 `todo_ddl.py` 自动汇总到期提醒，严格区分内容完成与实际提交。
2. **课件与录播臃肿**：课堂截屏动辄上百帧、录播动辄几 GB，全塞进笔记库既卡顿又撑爆同步仓库。本库把大文件留在库外统一收纳，并通过 `vault-slide-archive` 独立视觉子代理把重复截图精简为页码可追溯的课件 PDF。
3. **AI 辅导容易“假掌握”**：普通对话容易堆讲义、跳步骤，把“AI 讲过了 / 资料存好了”误当成“自己学会了”。本库通过课程 `AGENTS.md` 与 `vault-interactive-tutor` 守住 **归档 ≠ 读过、讲过 ≠ 掌握、写完 ≠ 已提交** 三条红线。
4. **笔记越堆越乱**：内置 `vault_audit.py` 自动检查脚本，持续帮你排查失效链接、目录规范与空文件。

---

## 强烈推荐配合 Obsidian 使用

本知识库基于 **Obsidian** 桌面端及以下第三方社区插件设计与打磨，**强烈建议配合 Obsidian 使用**：

- **核心推荐插件**：**`Advanced URI`**、**`Git`**
- **可选推荐插件**：**`Excalidraw`**（手绘草图与电路/数学示意图）

> [!NOTE]
> 安装 Obsidian 社区插件、从 GitHub 下载 YanheKit 子模块和首次获取可选的 Python 依赖时，需要能访问对应的服务。

---

## 隐私与仓库安全声明

> [!CAUTION]
> **请务必妥善保管你生成的 Vault 数据！**
>
> 在日常学习过程中，你的 Vault 将会积累大量个人隐私与敏感信息（包括但不限于姓名、学号、课表与教室、作业原稿、成绩、课程群通知、个人随笔及 AI 对话记录）。
>
> - **强烈不建议在 GitHub、Gitee 等代码托管平台将生成的 Vault 仓库设置为「公开（Public）」**；
> - 如需跨设备远程同步，请务必使用**私有仓库（Private Repository）**，并做好本地/加密备份。

---

## 安装前准备

需要 **Python 3.11+** 和 **Git**。可选安装 `uv`，方便运行录播和课件脚本及获取依赖。安装向导目前使用 BIT 预设。

命令行支持 [BIT 预设](presets/bit/preset.json)和[通用高校预设](presets/generic/preset.json)。**TODO** 在向导中加入通用高校预设，并补充其教务渠道和课表指引。

## 3 步快速开始

### 方式一：在 Agent Desktop 中交互式安装（推荐）

适用任何具备文件读写、终端执行、Skills 与子代理能力的完整功能 Agent Desktop（不绑定特定客户端）。

1. **克隆本安装器仓库**（含 YanheKit 子模块）：
   ```bash
   git clone --recurse-submodules https://github.com/ALandm1ne/agent-vault.git agent-vault
   ```
2. **在你的 Agent Desktop 中打开 `agent-vault` 目录**，直接发送：
   ```text
   帮我初始化我的 Vault
   ```
   Agent 会触发 [`vault-init` 安装向导](.agents/skills/vault-init/SKILL.md)。向导共 7 步（Step 0–6），依次完成隐私确认、目录配置、功能多选、课件审核说明（按需）、课表和学期周历配置、点击确认生成、入门教程。
3. **打开生成的 Vault（日常 Obsidian + Agent 双开）**：
   - 本 Vault 的日常使用方式是 **Obsidian 与 Agent 双开**：用 **Obsidian** 打开目标 Vault 文件夹浏览笔记与待办，同时在 **Agent** 中将该 Vault 文件夹作为工作区打开处理日常查 DDL、归档资料、整理课件与辅导自学（本安装器仓库留作参考或更新用）；
   - 在 Obsidian 中按需安装并启用推荐的 **`Advanced URI`** 和 **`Git`** 插件。打开根目录的 `To-Do-List.md`，可右键固定标签页，方便随时查看待办。

### 方式二：命令行无交互安装（CLI）

克隆后，在仓库外准备 UTF-8 配置文件，例如 `D:/Study/setup.local.json`。以下示例使用空课表，无建档课程，并关闭可选技能。

```json
{
  "preset": "bit",
  "target_dir": "D:/Study/我的笔记",
  "downloads_dir": "D:/Study/Downloads",
  "semester": "2026-2027-1",
  "week1_monday": "2026-08-31",
  "optional_skills": [],
  "courses": [],
  "timetable": {"schedule": [], "undetermined_courses": [], "adjustments": []}
}
```

从克隆所在的上一级目录运行以下命令。

```powershell
cd agent-vault
python -B installer/bootstrap.py --config 'D:/Study/setup.local.json'
```

`courses` 每项至少提供 `{"name":"示例课程"}`，可加英文 `domain`、`slug`。`timetable` 可省略，排课行至少包含 `course_name`。完整课表字段见[向导 Step 4a](.agents/skills/vault-init/SKILL.md#step-4a--整理课表并选择建档课程)。向导可由 AI 读取 Excel、PDF、截图或文字，CLI 只接收整理好的 JSON。

## 两个目录和本机配置

- `target_dir` 建议使用新目录。根目录可用中文，内部目录使用英文。若目标已存在，向导会显示目录内容并要求确认。CLI 默认拒绝已有目录（包括空目录）。设置 `"overwrite_target": true` 后，安装器会用通过验证的新 Vault **整体替换已有目录及其内容**。顶层预留 `Inbox/`，课程内预留 `Slides/` 和 `Homework/`。
- `downloads_dir` 省略时使用系统下载目录。它与目标目录互不包含，路径尚不存在时会在安装期间创建。库外缓存默认在其下的 `Agent-Vault/`，与安装器冲突时改用 `Agent-Vault-Cache/`，必要时追加编号。`backups_dir` 默认为缓存根目录下的 `Backups/`，可在配置中指定，用于存放审计基线和手动备份。
- `.agents/vault-config.json` 保存共享设置。`.agents/vault-local.json` 已加入生成 Vault 的 Git 忽略列表，换机后需要重建该文件中的本机绝对路径和模型设置。安装时，启用录播技能会默认初始化 YanheKit。首次独立审核课件时，可选择支持视觉与工作区写入的轻量模型，并保存完整模型 ID 和清单快照。

从安装器根目录运行 `python -B installer/bootstrap.py --probe-paths` 可只读探测目录候选。加上 `--target-dir` 和 `--downloads-dir` 可检查指定路径。

> 💡 **Tips**：Windows 下在资源管理器中选中任意文件或文件夹后，按 **`Ctrl + Shift + C`** 快捷键即可直接复制完整路径（粘贴时若带有双引号，安装脚本会自动去除）。

---

## 安装后日常怎么用

1. **当成默认 AI 入口（随问随走 + 主支线分窗）**：查概念、核参数、丢群聊或报错截图打一句「讨论」聊完即走，不必事事建笔记；有留存价值的想法再补一句「存进 `Essays/`」。长任务占主对话，小概念另开新窗不污染主线，阶段收尾顺手 `/compact`。
2. **少打字、多甩图/路径 + 短口令管 DDL**：考试表、作业平台页直接截屏登记 DDL，交完回一句「已提交，移除」；下载资料或手写照片拖路径让 Agent 归档为 PDF；对某条待办存疑随时反问「这条从哪得出来的？查一下课件和本周录播」。
3. **`Inbox/` 单入口中转 + 先讨论再执行**：网页剪藏（可把 Obsidian Web Clipper 配置 JSON 交给 Agent 改为默认进 `Inbox/`）、下载包与零散备忘全由 Agent 分拣归位，确认留档后再清理 `Downloads` 旧副本；随笔放 `Essays/` 免挂索引；跨目录大整理前先说「先讨论方案，别改」，看清方案后再引用点选执行。
4. **一句话续学与考前组合拳**：说「继续 XX 自学，周日晚上考」自动按停点推进，支持拍手写草稿批改、外部网课目录对照本校课件防超纲、带答案真题一键洗成无答案刷题 PDF、「我说思路、你代算」速刷，以及考前按错题生成手机竖屏 15 分钟速览 PDF。
5. **让 Vault 越用越懂你**：读新方向或听讲座后顺手问「结合我库里的现状，这和我有什么相关？」；每次调出顺手的讲解节奏、文档排版习惯或省上下文策略，直接让 Agent 写进规则/偏好文档长期生效。

---

## 技能生态与自定义扩展

安装完成后，启用的技能会直接写入目标 Vault 的 `.agents/skills/`（可选同步镜像到 `.claude/skills/`）：

- **4 个内置核心技能**：`vault-ddl`（DDL 与多平台提交跟进）、`vault-homework-organize`（作业归档与编号）、`vault-interactive-tutor`（结合课件与进度的互动自学与答疑）、`vault-resource-archive`（通用资料归档与重复下载清理提示）。
- **2 个可选增强技能**：`vault-lecture-review`（基于 [YanheKit](https://github.com/bitoolkit/yanhekit) 的延河课堂录播与字幕检索，面向 BIT）、`vault-slide-archive`（独立视觉子代理精简课件并保留页码映射）。CLI 省略 `optional_skills` 时，`bit` 默认启用这两项，`generic` 默认启用课件精简。

### 进阶 DIY Tips

本仓库保持通用纯净，不包含个人排版偏好与单门课程特化脚本，你可以按需自由扩展：

1. **自定义文档与报告排版偏好**：你随时可以让 Agent 添加自己的“Word 文档制作偏好”“实验报告编写偏好”等，让 Agent 按你的字体、风格与公式排版习惯出稿以减少“Made by AI 的味道”。
2. **为课程建立专属 Skill**：你可以仿照 `.agents/skills/` 里的现有技能，给高频课程或实验课写专属技能（例如自己做一个「实验报告 skill」，用来核对原始数据、拟合绘图和排版打印件）。
3. **后期防仓库膨胀与多端同步思路（进阶可选）**：日常笔记和作业直接用私有 Git 仓库即可，初期无需折腾；如果后续存入了大量教材、课程包或大体积附件导致 Git 仓库变大，可以按需让 Agent 帮你把 `Inbox/` 设为本地暂存不进 Git，并搭建「Git 管纯文本 + 加密对象存储（如 `rclone crypt` + Cloudflare R2 等）管大文件 + `pre-commit` 大文件拦截钩子」的双轨同步方案。

---

## 许可协议

本仓库原创内容采用 [MITNC-1.0](./LICENSE)（`LicenseRef-MITNC-1.0`）协议。`vendor/` 下的第三方子模块保留其原有协议。
