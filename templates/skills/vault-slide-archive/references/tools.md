# Tools and Sources 工具与来源适配

## 本机工具

- **AutoSlides Extractor 2.0.0**（可选本地抽帧工具）：可从 [AutoSlides-Extractor Releases](https://github.com/bit-admin/AutoSlides-Extractor/releases/expanded_assets/v2.0.0) 获取（访问 GitHub 下载及 `uv run` 首次拉取 Python 依赖包需**科学上网环境**）。换机先核[命令行接口](https://github.com/bit-admin/AutoSlides-Extractor#command-line-guide)，禁止自动升级或修改系统 PATH / GUI 配置。
- **查找顺序**：`--extractor` → `AUTOSLIDES_EXTRACTOR` → PATH `SlidesExtractor` → `%LOCALAPPDATA%/VaultTools/AutoSlidesExtractor/2.0.0` 唯一便携程序 → `%ProgramFiles(x86)%/AutoSlides Extractor/AutoSlidesExtractor.exe`（显式路径无效或便携程序不唯一时直接报错）。运行记录里写明实际版本和哈希。
- **原生后处理参数**（禁用 `--compatible`，它会关闭后处理且与其他参数互斥）：
  `--write-timeline --json --phash-redundant --phash-exclusion --ml-classify --ml-autocrop-maybe --ml-postcrop-dedup --ssim-threshold 0.9985 --enable-downsampling true --downsample-width 480 --downsample-height 270 --chunk-size 100 --jpeg-quality 95`
  - 阈值、排除列表、模型及是否删 `may_be_slide` 沿用本机保存设置。删图留 `.extractorTrash/`，裁剪原图留 `.extractorCrop/`，`resolution` 记入 `timeline.json`；两份备份和日志留库外，`prepare` 只复制保留帧。复查删裁时读原提取根目录，不把后处理前后的帧数混在一起；参数和脚本哈希计入指纹（旧兼容产物不复用）。
- **FFmpeg / ffprobe**：本机路径示例，实际位置和版本请现场核对。AutoSlides 5.2.3 附带 `C:/Program Files/AutoSlides/resources/media-tools/ffmpeg.exe` 与 `ffprobe.exe`（`n9.0.2-17-g2a571b6068-20260930`）。只允许在进程内临时补 PATH；截取片段时记清请求起点和媒体时间基准（流复制受关键帧对齐影响）。

## 外部运行目录与调度链路

　　输出目录依次取 `--output`、环境变量、`.agents/vault-local.json`。提取用 `AUTOSLIDES_DIR` 或 `paths.autoslides_dir`，审核准备用 `SLIDE_REVIEW_DIR` 或 `paths.slide_review_dir`。调度输出须为审核工作区内独立 JSON，禁止覆盖输入或审核产物。暂停时不写文件，内容冲突先查明原因，确认替换才加 `--overwrite`。

```powershell
$assetsEntry = (Resolve-Path '.agents/skills/vault-slide-archive/scripts/lecture_assets.py').Path
uv run $assetsEntry extract --video '<existing-screen-video>' --output '<external-extraction-root>'
uv run $assetsEntry prepare --input '<material-directory>' --source extractor --output '<external-processing-root>'
```

- **路径边界**：从库根解析脚本入口（在其他目录用绝对路径）；输入和输出互不包含，且全部放在 vault 与子模块之外，脚本不删源文件。
- **`prepare --source` 枚举**：`autoslides`、`extractor`、`yanhekit-platform`、`yanhekit-video`、兼容别名 `yanhekit`、`auto`。`auto` 依次按 `.cache/slide-source.json` 和是否存在 `录播-屏幕.mp4` 判断视频抽帧还是平台截图；缺时间时沿清单顺序（只记已有时间），无清单用可靠文件名自然序，**禁止编造秒数**。
- **运行状态与复用**：按输入、工具、参数和脚本哈希分目录并写入 `run.json`。只有完成态且产物哈希一致才可复用；`running`、`failed`、`cancelled` 均算失败，禁止进入 PDF 交付。
- **审核调度链路**：`prepare` 后按需出联系表和相似组 → `uv run <review_dispatch.py> manifest --workspace '<returned-workspace>'` → `dispatch-request --manifest '<manifest>' --catalog '<catalog.json>' --output '<request.json>'`（默认 stdout 只打印路径、路由和计数，全量加 `--full-output`）→ 映射 `requested_model`、`fork_turns: "none"` 与 `prompt` 交 Harness 调度 reviewer（不能丢掉隔离配置）。reviewer 用 `artifact_helper` 建骨架、填 `review.json`、`compose --manifest` 出 PDF、`review_artifacts.py validate --manifest` 联检并出映射；`review_dispatch.py validate-report` 只读摘要，不代替联合校验；无阻塞不代表无行动项。详看[课件验收与按需检查](review.md)。

　　首次调用 `route --catalog '<catalog.json>'` 或清单变化时，按主技能说明让用户选择完整模型 ID。清单使用对象数组，每项含 `model`、`capabilities`（如 `["vision","workspace-write"]`），可附 `available`、`role` 和 `cost_rank`。按成本排序仅用于展示，不自动选取首项。仅在得到许可后用 `save-model` 保存选择。

## 工作区结构与时间线语义

- **审核工作区**：`slides/`（原图副本）、`source/`（原始时间线/索引与元数据）、`source-map.json`（原文件、哈希、审核编号、完整事件、请求来源与解析后的 `source_type`）。课程身份由 Agent 核对，不能因为格式一致就合并来源。
- **联系表与相似候选**：有完整时间时另写 `slides/index.json`，**仅用于** YanheKit `sheet` / `similar`（仅在已安装 YanheKit 时可用，否则直接由 manifest 工具生成联系表）：

```powershell
$yanhekitEntry = (Resolve-Path '.agents/vendor/yanhekit/skills/yanhekit/scripts/yanhekit.py').Path
uv run $yanhekitEntry sheet '<returned-workspace>' --columns 3 --rows 4
uv run $yanhekitEntry similar '<returned-workspace>' --distance 12
```

  - `sheet` 会清空当前 `.cache` 旧联系表，所以只在独立工作区跑；`similar` 感知哈希容易把不同公式步骤归到一组，禁止自动删帧。无时间材料跳过上游工具，由 manifest 工具直接生成带外标文件名的联系表。
- **时间线字段**：保留 `changeAt`、`confirmedAt`、原事件和 `resolution`；回访保留 `duplicateOf` 与独立时间；`gap` 保留原因、起点和下边界；末事件结束时间未知时不外推；缺口内或无时间材料禁止假设「上一帧一直有效」。
- **归档映射兼容**：正式归档继续更新 `Lecture Source Map 课堂来源映射.json` 和页码映射，附上本次运行与审核映射引用；页码按保留帧和 `covered_by` 派生，疑点如实记录、不迁移旧档；平台截图、录像抽帧和原版 PPT 各自标明。
