---
name: vault-slide-archive
description: 在本 Obsidian vault 查找、获取或提取指定课程的 PPT/课件，将 AutoSlides 或平台截图、屏幕录像转为可追溯的课件 PDF，维护源帧与页码映射。只查找时不转换；课堂作业查询和录播内容分析使用 vault-lecture-review。
---

# Vault Slide Archive 课件获取与归档

　　库根目录为本目录上三级，动手前先读根目录和目标课程 `AGENTS.md`。只查找时返回核对后的路径，不下载、不转换；生成 PDF 前先读[资源归档规范](<../../../Engineering/Tools/Vault-Management/Resource Archiving 资源归档规范.md>)。如已安装，[上游 SKILL.md](../../../.agents/vendor/yanhekit/skills/yanhekit/SKILL.md) 定义 `yhkt-ppt` 与 Subagent brief 语义，本技能负责本库的路径、参数、映射、独立审核路由和归档验收；**parent Agent 不直接做全量视觉审核**（`uv run` 首次拉取 `Pillow` / `pypdf` / `PyMuPDF` 依赖需**科学上网环境**）。

## 1. 查找材料与预处理

- **批量范围**：先按[课堂材料归档交付](references/delivery.md)确定真实课次和排除项。
- **查找顺序**：课程正式归档 → AutoSlides 目录（`.agents/vault-local.json` 中 `paths.autoslides_dir`） → `YANHEKIT_WORKSPACE`（`.agents/vault-local.json` 中 `paths.yanhekit_workspace`）。审核中间产物落在库外 `paths.slide_review_dir`。核对课程、完整日期、节次、平台和学期，禁止凭同名或跨平台 ID 合并。
- **平台与录像提取**：需要平台资源时可配合 `vault-lecture-review` 获取（平台截图优先；YanheKit `--slides` 只作候选定位；缺截图时用屏幕录像走 AutoSlides Extractor）。已有本地录像免登录，按[工具适配](references/tools.md)运行 `scripts/lecture_assets.py`（`extract`、`prepare`）建库外工作区，启用原生后处理（pHash 去重、ML 分类、自动裁剪），保留回收站、裁剪备份、`source-map.json` 和 `timeline.json`（可用 `--source yanhekit-video` 建候选，但不替代 Extractor 时间线；提取失败如实报告，禁止降阈值全抽充数）。
- **成品规则**：教师原版 PPT/PDF 原样保留；新截图 PDF 默认精简，不重排旧归档；不附带转录或音频上传。

## 2. 独立视觉审核路由

1. 已安装 YanheKit 且有完整时间索引时，先按上游流程跑 `yhkt-ppt` 的 `sheet` 和 `similar`（或 `uv run ... yanhekit.py sheet/similar`）；其余情况跳过，在库外按 `source-map.json` 生成联系表。
2. 用 `scripts/review_dispatch.py manifest` 生成 `review-manifest.v1.json`（只包含单课次绝对路径、范围、来源映射、时间线、输出契约及下方路由策略，不复制原图、录像或长日志）：

```json
{
  "capabilities": ["vision", "workspace-write"],
  "strategy": "lowest-cost",
  "fallback": "fail-closed"
}
```

3. 从宿主获取当前可用子代理目录，执行 `review_dispatch.py route --catalog '<目录.json>'`。模型按成本列出供选择。遇到 `needs_model_selection`（尚未保存）或 `model_list_changed`（与 `.agents/vault-local.json` 的 `models.known_models_snapshot` 不同，或默认模型已不可用）时，暂停并说明独立审核者逐帧核对公式、批注和去重边界，生成可追溯的 PDF。展示候选与变化，请用户选择轻量、支持 `vision` 和 `workspace-write` 的非主代理完整模型 ID。没有候选时说明缺少的能力，等待处理。
4. 本次选择用 `--model '<完整 ID>'`。询问是否记为默认，经同意才执行 `review_dispatch.py save-model --catalog '<目录.json>' --model '<完整 ID>'`，将 `models.visual_reviewer` 与当前快照保存到本机配置，目录不变且模型可用时不再询问。用同一目录生成 `dispatch-request`，仅提交 `ready` 请求，保持 `fork_turns: "none"`。拒绝裸别名、无能力的模型和主代理回退。实际模型与请求不符时按 `routing_mismatch` 暂停，禁止归档。
5. 运行记录留在库外，记清 `dispatch_id`、`parent_thread_id`、`reviewer_thread_id`、`requested_model`、`effective_model`、`fork_turns`、候选数、fresh/cached input 与 output tokens 及状态（缺失留未知，累计快照先去重或取差再汇总）。只有模型一致、PDF 与 `review.json` 齐全且校验通过时，`review-report.v1.json` 才可记为 `pass`。

## 3. 验收、归档与关联询问

- 生成与校验前先读[课件验收](references/review.md)（含[精简选页规则](references/review.md#精简选页规则)）：用 `review_artifacts.py init` 建骨架 → reviewer 逐帧判定并 `compose` 生成有序 PDF → 写完报告跑 `validate` 联合校验并输出页码映射（复用 `validate-review` / `validate-report`）。审核不通过保持失败状态，禁止覆盖原归档。
- **parent Agent 抽查**：核对运行成功状态、页数与映射一致、文件大小（达到 50 MB 提示分卷，不阻断验收）和 `spot_checks`（首尾页、代表公式页、分卷边界、最大合并组、一例纯题面）；怀疑漏项只退回对应分组，并读取行动发现写入已授权项。
- **归档入库**：正式 PDF 放入最深一层合适的课次目录，更新课次笔记和课程索引，并按[课件任务信息提取状态](<../../../Engineering/Tools/Vault-Management/Vault Maintenance 知识库维护.md#课件任务信息提取状态>)标为「未提取」（旧材料缺依据标「待核实」；验收通过不等于提取完成）。原录像、截图和中间文件留库外；只有主入口变化才改 Home。
- **交付与关联更新询问**：按[交付规范](references/delivery.md)先交归档成果并列出缺项、考勤与交卷线索，再按[课件归档后的关联更新](<../../../Engineering/Tools/Vault-Management/Vault Maintenance 知识库维护.md#课件归档后的关联更新>)列清单询问「全部更新 / 只更新指定项 / 暂不更新」（批量归档合并问一次；已明确授权的直接做，不提前扫全文）。
