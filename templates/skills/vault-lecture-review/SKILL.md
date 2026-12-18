---
name: vault-lecture-review
description: 在本 Obsidian vault 按需使用 YanheKit 完整功能，包括登录与课程查询、课程文件夹管理、录像/字幕/候选课件截图下载、必剪转录、检索、字幕嵌入和截图工具，并据材料查询课堂作业、通知与复习内容。正式课件审核归档配合 vault-slide-archive。
---

# Vault Lecture Review YanheKit 接入与课堂分析

　　库根目录为本目录上三级。先读根目录和目标课程 `AGENTS.md`；涉及自学辅导读 [Academic 规则](../../../Academic/AGENTS.md)。上游仓库在 `../../../.agents/vendor/yanhekit/`（入口 `skills/yanhekit/scripts/yanhekit.py`），**禁止修改上游工作树**；命令语义、文件格式和 Subagent brief 以[上游 SKILL.md](../../../.agents/vendor/yanhekit/skills/yanhekit/SKILL.md) 为准，本技能负责叠加本库的路径、课程映射、授权、写入和验收规则。

## 1. 调用前提与环境

1. **检查上游更新（仅在执行上游命令前）**：运行 `uv run <本技能绝对路径>/scripts/check_updates.py`（同一任务只跑一次；只读已归档材料不联网；访问 GitHub 检查更新与 `uv` 首次拉取依赖需**科学上网环境**）。查询失败时提示「更新状态未确认」，只要本地锁定版完整就可以继续用；发现版本偏离或本地改动按[维护说明](references/maintenance.md)处理，禁止自动重置或升级。
2. **外部工作目录**：使用环境变量 `YANHEKIT_WORKSPACE` 或 `.agents/vault-local.json` 中的 `paths.yanhekit_workspace`，确认其真实路径在 vault 和子模块之外。
3. **统一调用方式**：`uv run <上游 yanhekit.py 绝对路径> <子命令>`（`uv` 不在 PATH 时按维护说明定位）。旧版目录离线跑 `status`、查询或旧录像截图，改用 `scripts/yanhekit_compat.py`。

## 2. 获取与检索规则

- **查已有 vs 增量核查**：只查本地已有材料时直接读，按[获取与任务分流](references/acquisition.md)依次查正式归档、`AutoSlides`、YanheKit 工作区；批量整理或更新 DDL 先按[材料与证据](references/materials.md)「增量核查与长字幕读取」复用有证据的核查结果。长 TSV 字幕用 `scripts/transcript_chunks.py` 分段读，定位查询用上游 `query`。
- **课程映射**：只用 `.agents/skills/vault-lecture-review/references/course-map.json` 按平台课程 ID 和学期定位 `Academic/` 目录；身份或学期有歧义时先问用户，禁止凭课程名猜。已有本地录像免登录。
- **按需执行与数据安全**：
  - 查作业和通知优先读字幕，只补看必要的截图或片段，不默认下载整段录像或转全套 PDF；全课程下载只在用户明确要求时做。
  - `query` 默认读本地必剪转录，`query --fast-transcript` 在线拉平台快速字幕且不留缓存。
  - **必剪转录外传提醒**：必剪会把音频上传到 Bilibili，运行前必须说明数据去向并确认用户已明确授权（不能从「提取重点」推断同意）；字幕嵌入只在用户要求时对工作副本做。
  - 回答时区分老师原话、概括、补充和不确定项（听不清或日期不明标「待确认」），结合截图核对公式和识别错误；缺时间索引时禁止猜时间到页码的对应关系。

## 3. 归档与写回

- 只查询就只回答所问内容，不顺手归档或改待办；批量归档前先核对课次范围和排除项，完成后按[课堂材料归档交付](../vault-slide-archive/references/delivery.md)报缺项以及考勤、交卷线索。
- 正式课件提取和视觉审核交由 [vault-slide-archive](../vault-slide-archive/SKILL.md)（YanheKit `--slides` 仅作候选参考，平台截图优先，缺失走 Extractor；**parent Agent 不直接做全量视觉审核**）。
- 优先整合已有课次或专题笔记，保留课次 ID、完整日期、教学周、视频时间、原截图和 PDF 页码映射；大录像留在外部工作目录并记清本机路径。
- 作业文件整理用 [vault-homework-organize](../vault-homework-organize/SKILL.md)；获授权写入的待办用 [vault-ddl](../vault-ddl/SKILL.md)，通用课程事务写进 `须知.md`，并按[课件任务信息提取状态](<../../../Engineering/Tools/Vault-Management/Vault Maintenance 知识库维护.md#课件任务信息提取状态>)记录实际读取范围（只读字幕或局部页面不能标完成；整理录播不改变掌握、完成或提交状态）。
- 完成后说清这次实际读了什么、材料路径、关键发现、待确认项以及还没核对的部分。
