# Slide Acceptance 课件验收与按需检查

　　AutoSlides/Extractor 保留帧和平台截图按顺序进入审核工作区；独立 Harness reviewer 按 `review-manifest.v1.json` 生成 PDF 与 `review.json`，并输出 `review-report.v1.json`。parent Agent 只读结构化报告和少量阻塞证据，明确区分原生处理结果与 reviewer 实查结论。

　　首次审核或可用模型清单与 `.agents/vault-local.json` 的 `models.known_models_snapshot` 不一致时，先解释逐帧审核的用途并请用户选择支持视觉和工作区写入的轻量模型完整 ID。询问是否保存默认值与清单快照，确认后才可调度。

## 基本验收要求

- **身份与运行状态**：核对课程、日期、节次、输入范围及运行状态，只有运行成功的产物才能进入 PDF 交付。
- **顺序与体积**：按 `source-map.json` 顺序保图，核对原图、PDF 页码和分卷映射一致，记录哈希、媒体时间、回访和缺口（无时间就只记顺序）。单卷达到 50,000,000 字节时给出警告，建议在保证清晰的前提下分卷，不阻断验收；原图、录像、回收站和裁剪备份留在库外。
- **主 Agent 抽查**：核对候选数 → 正式页数、去留原因、映射和体积，抽看实际 PDF 首尾页、代表公式页和分卷边界，并按 `spot_checks` 对照最大合并组的原图与成品页（含纯题面时另核一例能否独立作答），记下页码、来源帧和结论。怀疑漏项时只退回相关分组：保留未通过的取证输出，在同一工作区用新 manifest 和新输出目录只复核退回组，禁止覆盖旧包或原归档。
- **AI 过滤边界**：默认接受 AutoSlides 保守过滤结果；多过滤、`ai_filtered`、`ml_not_slide`/`ml_maybe_slide` 备份及对应 `gap` 不单独触发复查回收站。

## 精简选页规则

　　按 `source-map.json` 完整顺序逐一检查相邻画面（包含联系表跨页衔接处，不只看 `similar`、页脚或光标）。按候选文件名认图，在每个合并边界定点核对原帧、组尾帧与下组首帧的页脚及细微新标注，逐帧写明 `covered_by`；不设固定页数或压缩率指标。

| 课堂画面 | 选页方式 |
|:---|:---|
| 连续逐行补全公式、图或结论 | 只留完整清晰覆盖前帧的代表帧（通常是末帧；末帧切换、模糊或被挡时，往前选最完整清晰的那一帧） |
| 普通例题先题面再解答 | 分别保留条件与图形足够作答的**干净题面**，以及完整解答；没有独立题面时不要伪造（「解法二」或带首行推导的不是纯题面） |
| 替换、擦除或纠正 | 保留呈现独有推导、批注、符号/箭头或开关状态的帧；短暂出现的作业、签到或小测要求必留 |
| 翻页或隔段回访 | 画面相似也不能跨段合并，时间线保留回访和缺口；拿不准就保留并写理由 |

　　上述审核只针对原生**保留候选**；只有确认缺页、裁剪异常或用户要求时，才定点回查原录像、回收站或裁剪备份（补帧要记独立来源、准确秒数和视频哈希；无时间材料只记可靠顺序，禁止编造秒数）。

## 审核产物与联合校验

　　辅助命令统一由 [review_artifacts.py](../scripts/review_artifacts.py) 提供（缺依赖时用 `uv run <脚本>`）：

1. **初始化骨架**：`init --manifest '<manifest>' --requested-model '<调度模型>' --dispatch-id '<请求 ID>'`（新 manifest 的 `page_selection` 为 `compact-builds/v1`，拒绝覆盖已有文件；空骨架不会通过校验，`effective_model` 和逐图去留由实际 reviewer 填写；预调度阶段 `effective_model: null` 时不能冒充已知身份，必须取运行时证据）。
2. **合成与联合校验**：reviewer 填完 `review.json` → 跑 `compose --manifest <manifest>` 按保留帧直出有序 PDF（无时间索引同样适用）→ 写完报告跑 `validate --manifest '<manifest>'`（联合校验格式、路由模型一致、原图哈希、全部候选都有处置、PDF 真实页数，精简版加查每页实际显示图与顺序；有报错必须先修再交，parent Agent 不另写临时校验脚本）。
3. **写出页码映射**：归档前给 `validate` 加 `--page-map '<输出PDF同目录>/page-map.json'`（同步正式改名加 `--archive-name '<正式文件名.pdf>'`，全部校验通过且返回 `ready` 才会写入；相同映射可重跑，冲突则拒写）。产物为 `schema_version: 1`（顶层 `pdf`，每页含 `pdf_page`/`pdf_file`/代表帧原图/哈希/已有时间；精简页附按源序排列的 `represented_files`，含代表帧和直接 `covered_by` 帧，`non_slide` 不绑页）。旧 manifest 和映射保持原样不重编号；联检不能替代视觉审核与主 Agent 抽查。历史完整记录可用 `validate-review` 单查，排查局部异常不补造全套记录。

　　主代理验收时给 `validate` 加 `--dispatch-request '<请求.json>'`，核验请求模型、manifest 与报告的 `dispatch_id`。有宿主回执时再加 `--receipt '<回执.json>'` 核对同一请求及实际模型。无回执可省略该参数。归档时将 `page-map.json` 重命名为 `Slide Page Map 页码映射.json`，与正式 PDF 同目录保存。

### 报告与处置字段契约

`review-report.v1.json` 固定使用 `yanhekit-slide-review-report/v1`：

```json
{
  "schema": "yanhekit-slide-review-report/v1",
  "status": "pass",
  "dispatch_id": "<请求 ID>",
  "requested_model": "<所选完整模型 ID>",
  "effective_model": "<所选完整模型 ID>",
  "candidate_count": 0,
  "kept_count": 0,
  "removed_count": 0,
  "pdf_pages": 0,
  "uncertain_pages": [],
  "blocking_findings": [],
  "artifacts": {"pdf": "...", "review": "..."}
}
```

- **`pass` 硬条件**：`requested_model == effective_model`、不得擅自退回主 Agent（parent）模型、PDF 和 `review.json` 都存在，且 `kept_count + removed_count = candidate_count`。没有合格视觉 reviewer 或模型不一致时必须填 `status: "routing_mismatch"`，写清阻塞原因并暂停运行（`fail-closed`），严禁归档。
- **`review.json` 字段**（统一用工作区 `slides/` 文件名）：

| 字段 | 内容与校验要求 |
|:---|:---|
| `kept` | 按课堂顺序保留的文件名数组 |
| `removed` | `{file, kind, reason}` 数组；`covered` 必须带指向保留帧的 `covered_by` 和覆盖说明，`non_slide` 必须写清非教学依据 |
| `uncertain` | `{file, reason, evidence}` 数组（`evidence` 为实查路径，图片必须保留）；复查后仍存疑补 `resolution: "retained_after_recheck"` 与非空 `recheck` |
| `question_pages` | 新精简审核**必填**：纯题面文件名数组（没有就填 `[]`，禁止列解答页） |
| `groups` | 可选，内容分组与边界说明 |
| `visual_review` | 实际审核者填 `reviewer`、`status`、`checks` 与 `source_coverage`（不指定固定模型；兼容历史 `main_review`）。全部查完才设 `status: "complete"`；`checks` 含 `merges`/`boundaries`/`formulas`，各自带 `evidence` 与 `result`；`source_coverage` 记 `"checked"`、`evidence`、`unresolved`（未复查 AI 删除不自动算遗漏） |

## 交付清单

　　写清输入范围、工具版本、候选数 → 正式页数、合并与非课件处理、PDF 体积、来源与页码映射、抽查范围和剩余疑点。原材与中间产物留库外，正式材料进最深一层课程目录（归档不改变学习、作业完成或提交状态）。
