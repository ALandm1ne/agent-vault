# Lecture Materials 材料与证据

## 课程映射

　　两个入口只读写 `.agents/skills/vault-lecture-review/references/course-map.json`，本机工作目录另见 `.agents/vault-local.json`。

　　随 Git 同步，只保存核对过的映射，首次使用前可为空。以 `course_id` + `term` 为联合主键，**禁止写入账号、Cookie、电话、签名 URL 或本机缓存路径**。

- **必填字段**：`course_id`（字符串）、`term`（平台原始学期）、`platform_title`、`vault_directory`（指向已有的 `Academic/` 课程目录）、`verified_on`。
- **硬边界**：先查映射再核对平台元数据和本地目录；重开、同名、跨学期或多班不能沿用旧映射；映射不预建课次、进度或占位。现有 `course_id` 属于 YanheKit 命名空间，AutoSlides 等其他平台另记来源标识并核对日期、节次和学期，不按同数字 ID 合并，也不批量迁移旧映射。

## 工作目录与来源映射

　　外部工作区保存 `course.json`、字幕、视频和 `slides/index.json`。v1.1.2 的 `--fast-transcript` 只在线拉取且只有开始时间；旧版 `.cache/fast-transcript.tsv`、`.cache/subtitles.tsv`、`录播-教师.mp4`、`文字稿.txt` 用兼容脚本读，必剪产物为 `.cache/transcript.tsv` 和 `字幕.txt`。正式材料放入已有课次目录；已有覆盖范围的归档 PDF 直接引用，不重命名上游工作文件。

　　归档选定成果时，在课次目录新建或更新 `Lecture Source Map 课堂来源映射.json`（禁止虚构未转换的页码）：
- **身份**：`upstream_commit`、平台 `course_id`、`term`、课次 `sub_id` 与原标题、完整 `lecture_date`、节次、教学周。
- **位置**：外部工作区相对路径和逻辑名 `YANHEKIT_WORKSPACE`（本机绝对路径只在确实需要回看时标注为本机信息）。
- **字幕**：来源 `platform` 或 `bcut`、引用片段起止秒数（校正稿关联原始识别文件）。
- **画面**：原截图与 `time_s`、正式材料 vault 相对路径、PDF 分卷与从 1 起算的页码、合并帧覆盖范围以及独有信息留存。

　　最小课堂笔记包含：来源链接、实际覆盖时间、主题时间导航、知识内容、作业/考试/通知证据；明确区分老师原话和推断，没覆盖整堂课时如实写明。

## 增量核查与长字幕读取

- **先盘点再复用**：批量核查前先用脚本汇总课程、学期、课次、路径和哈希，再检查已有 `*Findings*.json` 的核查类型、覆盖范围、原日期、发现和写回位置。只有身份和版本完全一致、覆盖所需范围且证据可定位时，才复用原内容（保留原日期，只补查缺口、冲突或变体）；不能因为标着「已归档/已处理」或有旧摘要就跳过核查。
- **可复用区间校验** — [evidence_reuse.py](../scripts/evidence_reuse.py)（只读；环境缺 `pypdf` 时用 `uv run <脚本>`）：
  - `find --root '<课程目录>' --query '<查询.json>'`：查询含 `identity`（`platform`、`course`、`term`、`lecture`）、绝对路径 `source`、`kind`（如 `action-information`）、`unit`（`cue`/`page`）与 `total`；脚本校验 TSV 条数或 PDF 页数并扫描 `reuse_checks`，输出可复用区间、缺口和拒因。视觉质量核查不能替代行动信息提取，旧记录缺契约报未验证（不自动升级状态）；`reusable_content` 只复用内容，写回任务和新通知仍须核对。
  - `make-check --query '<查询.json>' --ranges '[[1,20]]' --checked-on YYYY-MM-DD --evidence '<证据文件>' --locator '<定位>' --unresolved '[]'`：生成固定版本的核查对象写入原 Findings 的 `reuse_checks`（不重复登记）。`evidence` 必须独立于写入文件，防止自引用导致哈希失效；只有确认无缺口时 `unresolved` 才传 `[]`，等老师确认的 DDL 留在原发现里，不记作漏查。
- **全量扫读与长 TSV 分块** — [transcript_chunks.py](../scripts/transcript_chunks.py)（仅支持含 `start_s`/`end_s`/`text` 的原始 TSV，其他格式直接按原样读）：
  1. `python -B <脚本绝对路径> inspect --file '<字幕.tsv>'` 获取哈希和条数。
  2. `read --file '<字幕.tsv>' --sha256 '<返回哈希>' --start-cue 1`（默认每块 `--max-chars` 6000，重叠前 2 条放 `context_cues`，与新范围 `core_cues` 分开；单条超限会报错，必须显式调大上限或减少重叠，禁止截断原文）。
  3. 沿同一哈希和 `next_cue` 续读；源文件哈希一变立刻停止混用；`next_cue: null` 只表示读到了末尾。短字幕一次读完；关键词搜索只用于定位。视觉核查和行动核查分开记（获 DDL 授权时可让同一 reviewer 顺带记下画面里的作业/通知线索，再核对字幕）。
- **子代理与上下文边界**：
  - 盘点、哈希、页数和字段校验交给脚本，少量索引调整主 Agent 直接改；视觉审核交独立 reviewer 子代理。
  - 独立子任务关闭历史继承（支持 `fork_turns` 时传 `"none"`），只传身份、范围、绝对路径、必要规则和输出路径，不复制整段聊天（无法隔离时如实说明）。子代理只返回范围、发现/疑点、证据和产物路径；主 Agent 先看统计或定位行，只复核新增/冲突原证和改动过的完整小节。

## 写回规则

　　AutoSlides/Extractor 的 `timeline.json`、YanheKit 平台截图和录播抽帧 `slides/index.json`，统一经[课件适配脚本](../../vault-slide-archive/references/tools.md)进入独立审核目录；后两者分别记作 `yanhekit-platform` 和 `yanhekit-video`（抽帧必须由 `录播-屏幕.mp4` 或显式 `--source yanhekit-video` 确认）。完整来源映射保留变化/稳定时间、重复回访和缺口；缺口内不能默认沿用上一帧，无时间索引只记可靠顺序。兼容已有来源映射和页码映射，追加本次运行与审核映射引用。

　　写回前先查已有待办、须知和笔记，按课程与作业身份合并；相对截止时间按上课日推算，缺参照或矛盾就标待确认并留时间依据；不拿旧录播覆盖较新的明确通知；生成解答、归档和本人完成/提交分开记。
