# Acquisition 获取与任务分流

　　本技能接入 YanheKit v1.1.2 课程目录流程。按任务需要运行最小命令，已有材料直接复用，不默认整门课下载、转录或嵌入字幕。

## 任务分流

| 用户目标 | 入口与最小材料 |
|:---|:---|
| 登录、查询课程 | `login`、`courses --term ...`、`search ...` |
| 创建或刷新课程工作区 | `add <course-id-or-URL>... -o <workspace>` |
| 查看已有工作区 | `status [<course-folder>...]`（旧版目录用兼容脚本） |
| 下载录像或提取截图 | `download <course-or-lecture-folder>...`（只选需要的资源） |
| 查询作业、考试、通知 | `query`（优先必剪转录，快速初筛加 `--fast-transcript`） |
| 提取正式课件 | 先查平台截图，缺失时把屏幕录像交给 AutoSlides Extractor |
| 查看旧版工作区 | `scripts/yanhekit_compat.py status/query/frame`（不改名、不迁移原文件） |
| 只查已有 PDF | 直接读归档材料（不触发登录或更新检查） |

## 常用命令（v1.1.2）

　　完整参数以子模块 `skills/yanhekit/SKILL.md` 和 `--help` 为准。新版下载目标是课程或课次目录，不再对远程课程 ID 直接传 `-l`。

| 命令／选项 | 用途与注意点 |
|:---|:---|
| `courses`／`search` | 查已选或全平台课程；`search` 支持 `--term`、`--college`、`--sort`、`--page`、`--limit` |
| `add` | `add <course-id-or-URL>... -o <workspace>`，创建或刷新 `course.json` 和课次目录 |
| `status` | 离线检查必剪转录、录像、字幕嵌入、截图、PDF 页数和笔记（旧快速缓存用兼容脚本读） |
| `query --fast-transcript` | 在线拉平台快速字幕并刷新 `course.json`，打印片段，不存缓存（`download` 无此选项） |
| `download --classroom`／`--screen` | 下载 `录播-教室.mp4`、`录播-屏幕.mp4` |
| `download --slides` | 从屏幕录像抽候选截图；需要留源录像作后续核对时同时传 `--screen` |
| `download --transcribe` | 调用必剪转录（**音频会上传至 Bilibili，必须先获用户明确授权**） |
| `transcribe` | 对已有课程或课次目录转录，生成 `.cache/transcript.tsv` 和 `字幕.txt` |
| `replace` | 批量修正已有转录里确认重复出现的错别字（不确定的词跳过） |
| `embed` | 把转录字幕写入录像工作副本（会替换视频文件，仅按请求执行） |
| `query` | `query <target>... [--latest N] [--fast-transcript] [-m/--match <regex>] [--start] [--end]` |
| `frame` | `frame <lecture-folder> <time>... [--view classroom\|screen]` |
| `sheet`／`similar` | 对带时间索引的候选截图生成联系表或列出相似组（不自动删帧） |
| `pdf` | 按编号或范围（如 `1-4,7,9-12`）生成候选 `课件.pdf` 并清空工作区联系表；正式归档仍须过课件审核 |
| `drop` | 删除空课次目录并在 `course.json` 标 dropped（可带 `--reason`，仅用户明确要求清理时跑） |

| 旧版材料 | v1.1.2 对应与读取方式 |
|:---|:---|
| `录播-教师.mp4` | `录播-教室.mp4` |
| `.cache/subtitles.tsv`／`.cache/fast-transcript.tsv` | 由 `yanhekit_compat.py` 离线读；新版 `--fast-transcript` 仅在线查询不保存缓存 |
| `文字稿.txt` | `字幕.txt` |
| `export` 生成的 SRT／VTT | 仅由 `embed` 内部生成，或使用显式外部字幕文件 |

　　`yanhekit_compat.py` 只读旧路径和当前本地转录，不迁移或删除旧文件。上游 `query` 逐片段忽略标点和部分语气词，且支持跨最多 3 个相邻片段匹配正则；兼容脚本只逐片段匹配原文。

## 获取与核对要点

- **查找顺序**：课程正式归档 → AutoSlides 目录（`.agents/vault-local.json` 中 `paths.autoslides_dir`） → `YANHEKIT_WORKSPACE`（`.agents/vault-local.json` 中 `paths.yanhekit_workspace`）。核对平台、课程、学期、完整日期和节次；跨平台同数字 ID 或同名课程不能合并。
- **更新检查与登录**：只在执行上游命令前跑一次 `scripts/check_updates.py`（纯读归档不联网）；联网失败但本地锁定版完整时，说明情况后继续用。登录由用户在本地网页完成，已有本地文件免登录；下载目录必须在 vault 外，`--overwrite` 只在缓存失效或用户要求重下时加。
- **字幕选型**：离线缓存用兼容脚本；在线初筛用 `query --fast-transcript`（会刷新 `course.json`，筛出来的片段不能冒充带结束时间的原始 TSV 归档）；拿到音频上传授权后再用 `transcribe` + `query`。重要题号、DDL、通知必须配合截图、正式转录或音频复核，拿不准标「待确认」。
- **课件提取与完整度**：`--slides` 是屏幕抽帧，只用来定位候选；正式课件优先用平台截图，缺截图时走 AutoSlides Extractor 并保留完整时间线。`--slides --screen` 产物标 `yanhekit-video`，平台截图标 `yanhekit-platform`。核对视频实际时长和缺失段，短录播不要写成覆盖整堂课。
