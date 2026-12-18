# YanheKit Maintenance 子模块与运行维护

## 初始化与同步

　　父仓库用 Git Submodule 锁定上游。首次克隆：`git clone --recurse-submodules <vault-repository-url>`；已有仓库拉取后在根目录初始化：

```powershell
git submodule update --init --recursive -- .agents/vendor/yanhekit
```

　　操作前先检查子模块版本和工作树，有未提交改动或意外偏离先处理，**禁止修改全局 Git 配置，禁止覆盖上游改动**。父仓库暂存区 gitlink 与 HEAD gitlink 不同时要在结果里说明；升级必须随父仓库提交并推送才会跨设备同步。

## 运行环境与命令模板

　　统一用 `uv run` 读取上游 `yanhekit.py` 头部的 Python 3.11+ 依赖声明，由 `uv` 在用户目录管理隔离环境（不在库或子模块里建虚拟环境）。FFmpeg 只用于音频提取、字幕嵌入和流合并，字幕查询与导出不依赖它。

- **环境定位**：新机器按 [uv 官方安装说明](https://docs.astral.sh/uv/getting-started/installation/) 安装（下载 `uv`、拉取 GitHub 子模块与首次准备 Python 依赖包需**科学上网环境**）；Windows 常见安装位置位于 `%USERPROFILE%\.local\bin\uv.exe`，终端没刷新 PATH 时直接用绝对路径或在当前进程临时补 PATH。首次执行会自动准备依赖；已有缓存可用 `uv run --offline`（不要把缺依赖误报成平台故障）。
- **外部工作区与登录**：`YANHEKIT_WORKSPACE` 必须在 vault 外（优先读取环境变量或 `.agents/vault-local.json` 中 `paths.yanhekit_workspace`，显式传 `-o`，不写进课程映射）。登录由用户在本地网页完成，凭据由系统凭据库和 `~/.config/yanhekit/` 管理，禁止经聊天传递。
- **使用范围**：录像、截图、转录、嵌入和 PDF 按目标分别触发，分流规则见[获取与任务分流](acquisition.md)。

```powershell
$yanhekitEntry = (Resolve-Path '.agents/vendor/yanhekit/skills/yanhekit/scripts/yanhekit.py').Path
$cfg = Get-Content '.agents/vault-local.json' -Encoding UTF8 -Raw | ConvertFrom-Json
$yanhekitWorkspace = if ($env:YANHEKIT_WORKSPACE) { $env:YANHEKIT_WORKSPACE } else { $cfg.paths.yanhekit_workspace }
uv run $yanhekitEntry add '<course-id-or-URL>' -o $yanhekitWorkspace
uv run $yanhekitEntry query '<course-folder>' --latest 1 --fast-transcript --match '作业'
uv run .agents/skills/vault-lecture-review/scripts/yanhekit_compat.py query '<cached-lecture-folder>' --fast-transcript --match '作业'
uv run .agents/skills/vault-lecture-review/scripts/yanhekit_compat.py query '<legacy-lecture-folder>' --source subtitles --match '作业'
```

## 使用前检查更新

```powershell
uv run .agents/skills/vault-lecture-review/scripts/check_updates.py
```

　　纯标准库 + Git，只读输出 JSON（支持 `--vault`）。**只在任务要执行上游命令前跑一次**（纯读归档不联网，不定时检查、不自动升级）。

| 返回状态 / 字段 | 处理方式 |
|:---|:---|
| `current` | 上游与锁定版本一致 |
| `update_available` | 上游有新提交（不一定线性向前），继续用完整本地锁定版；只可通过比较链接看差异，**禁止运行未审查的新代码** |
| `upstream_unconfirmed` | 查询失败，告知用户后继续使用完整本地锁定版 |
| `not_initialized` / `error` | 返回非零，先修初始化或配置 |
| `warnings` | 发现本地改动或版本偏离时必须报告并评估，禁止自动重置 |

## 按指令升级与回退

1. 记下旧 gitlink、实际 HEAD 和工作树状态（有本地改动或未知偏离先处理）。
2. 拉取上游 `main`，重点审查 CLI 参数、输出格式、依赖、接口、登录和上传逻辑的变化，确定完整 SHA（不改上游源码）。
3. 先在外部临时 worktree 或隔离副本跑 CLI `--help`、离线 `status`/`query`/`frame`、兼容测试和课件适配测试；全部通过后再切正式子模块并 `git add`（**不自动 `commit`/`push`**）：

```powershell
git -C .agents/vendor/yanhekit fetch origin main
git -C .agents/vendor/yanhekit checkout --detach <reviewed-full-sha>
git add -- .agents/vendor/yanhekit
```

4. 验证失败时保留报错信息；如果已经切换，就恢复升级前提交和对应 gitlink（不动已有暂存）。初接入回退时先保留本地新增材料，再恢复入口文档并移除技能和子模块注册。

## 本地验收

```powershell
uv run .agents/skills/vault-lecture-review/scripts/test_integration.py -v
uv run .agents/skills/vault-slide-archive/scripts/test_lecture_assets.py -v
```

　　本地测试使用标准库，上游集成测试另需安装对应依赖或设置 `YANHEKIT_TEST_UV=1` 由 uv 准备环境，在临时 Git 仓库验证 `uv run` 隔离环境、更新检查、版本偏离、本地改动、锁定恢复以及新旧版 `status`/`query`（不联网登录、不下载、不传音频）。需要指定解释器时可用 `--python <path>`；AutoSlides 内置 FFmpeg/ffprobe 见[课件工具适配](../../vault-slide-archive/references/tools.md)（仅限进程内临时补 PATH），换机或升级后重新验收。
