---
name: vault-resource-archive
description: 在本 Obsidian 库归档或移动通用附件、图片、PDF 和论文材料，修复引用并核实哪些 Downloads 副本已完整留档可回收。只找或检查文件时不移动；作业专属附件和正式课件走对应专门技能。
---

# Vault Resource Archive 通用资源归档

　　先读[资源归档规范](<../../../Engineering/Tools/Vault-Management/Resource Archiving 资源归档规范.md>)和目标目录规则。专属材料直接分流，不走通用流程：作业附件用 [vault-homework-organize](../vault-homework-organize/SKILL.md)，正式课件（若已启用 `vault-slide-archive`）走对应课件技能。只问位置、大小或可清理项时只读核查，不移动文件。

## 1. 归档与修复引用

1. 确认目标材料、所属笔记和最深一层合适目录；批量操作前保留原路径对照，先检查同名文件、现用嵌入和工具依赖，禁止只凭文件名判重覆盖。
2. 原样移动前后核对文件哈希。要求压缩归档照片或图片时，按[资源归档规范](<../../../Engineering/Tools/Vault-Management/Resource Archiving 资源归档规范.md#资源文件>)等比降分辨率、保证主要信息可读，逐张核查并附来源映射。单卷达到 50 MB 时提示分卷。
3. 修复受影响的 Markdown 链接、嵌入、URL 编码路径和配置引用，只更新受影响的索引。按[变化类型](<../../../Engineering/Tools/Vault-Management/Vault Maintenance 知识库维护.md#按变化维护>)跑检查并抽查目标链接；归档课堂通知或材料时，发现考勤或交卷线索顺带在回复中单列报出（不启动课件提取）。

## 2. Downloads 副本清理

- 照片压缩归档（含多页照片合成 PDF）和文档转 PDF 共用 `.agents/vault-config.json` 的 `preferences.source_cleanup`。首次值为 `null` 时，询问用户并保存默认选择：`recycle`（核验后移入系统回收站）、`keep`（保留）或 `ask`（每次询问）。未答复或未获准时保留。仅处理 `.agents/vault-local.json` 中 `paths.downloads_dir` 下本次确切的源文件，先核对原件哈希、来源映射、页序、完整性和可读性。精密读数、原始实验数据、有现用依赖、核验失败或回收站不可用时一律保留原件，严禁永久删除。
- 其他材料仅在用户明确要求清理且已完整留档、哈希一致、无现用依赖时处理。
- 只把核准的下载目录源文件移入**系统回收站**（移前核对真实路径和目录范围，目录里混有未核准文件时不得整目录回收）；回收站不可用时保留原件，**严禁永久删除**。完成后列清已归档、已回收、仍保留的文件及原因。
