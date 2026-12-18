# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Read-only comparison of the vault gitlink, checkout and YanheKit upstream main."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import re
import subprocess

SUBMODULE = ".agents/vendor/yanhekit"
UPSTREAM = "https://github.com/windlandneko/yanhekit"
SHA = re.compile(r"[0-9a-f]{40}")


def git(root: Path, *args: str, timeout: float = 15) -> str:
    environment = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="Never", GIT_OPTIONAL_LOCKS="0")
    result = subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout, env=environment,
    )
    if result.returncode:
        # Git errors can contain credentials or signed URLs; report the operation only.
        raise RuntimeError(f"git {args[0]} failed (exit {result.returncode})")
    return result.stdout.strip()


def remote_main(root: Path, timeout: float) -> str:
    output = git(root, "ls-remote", "--exit-code", UPSTREAM + ".git", "refs/heads/main", timeout=timeout)
    fields = output.split()
    if len(fields) != 2 or not SHA.fullmatch(fields[0]) or fields[1] != "refs/heads/main":
        raise ValueError("Unexpected upstream main response")
    return fields[0]


def inspect(vault: Path, timeout: float = 15) -> dict:
    vault = vault.resolve()
    report = {
        "status": "error", "submodule": SUBMODULE, "locked_sha": None,
        "committed_sha": None, "checkout_sha": None, "upstream_sha": None,
        "compare_url": None, "usable": False, "dirty": False, "warnings": [],
    }
    try:
        root = Path(git(vault, "rev-parse", "--show-toplevel")).resolve()
        if root != vault:
            raise ValueError("--vault must name the parent repository root")
        entries = git(vault, "ls-files", "--stage", "--", SUBMODULE).splitlines()
        if len(entries) != 1:
            raise ValueError("Parent index has no unique YanheKit gitlink")
        mode, locked, stage, path = entries[0].split(maxsplit=3)
        if mode != "160000" or stage != "0" or path != SUBMODULE or not SHA.fullmatch(locked):
            raise ValueError("YanheKit gitlink is missing or conflicted")
        report["locked_sha"] = locked
        committed = git(vault, "ls-tree", "HEAD", "--", SUBMODULE)
        if committed:
            report["committed_sha"] = committed.split()[2]
        if report["committed_sha"] != locked:
            report["warnings"].append("子模块锁定版本尚未随父仓库提交。")
        folder = vault / SUBMODULE
        entry = folder / "skills/yanhekit/scripts/yanhekit.py"
        if not (folder / ".git").exists() or not entry.is_file():
            report.update(status="not_initialized", message="子模块缺失或不完整，请初始化锁定版本。")
            return report
        if Path(git(folder, "rev-parse", "--show-toplevel")).resolve() != folder.resolve():
            raise ValueError("YanheKit is not an independent submodule checkout")
        checkout = git(folder, "rev-parse", "HEAD")
        report["checkout_sha"] = checkout
        report["dirty"] = bool(git(folder, "status", "--porcelain", "--untracked-files=all"))
        report["usable"] = checkout == locked and not report["dirty"]
        if checkout != locked:
            report["warnings"].append("实际检出版本偏离父仓库锁定版本；未自动重置。")
        if report["dirty"]:
            report["warnings"].append("子模块存在本地改动；请检查后再执行其代码，未自动清理。")
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
        report["message"] = f"本地检查失败：{error}"
        return report

    try:
        latest = remote_main(vault, timeout)
        report["upstream_sha"] = latest
        report["compare_url"] = f"{UPSTREAM}/compare/{locked}...{latest}"
        report["status"] = "current" if latest == locked else "update_available"
        report["message"] = "上游与锁定版本一致。" if latest == locked else "发现上游提交变化；仅报告，按指令升级。"
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
        report.update(status="upstream_unconfirmed", message="更新状态未确认；可继续使用完整可用的本地锁定版本。")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vault", type=Path, default=Path(__file__).resolve().parents[4])
    parser.add_argument("--timeout", type=float, default=15, help="Per-command timeout in seconds")
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    report = inspect(args.vault, args.timeout)
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 2 if report["status"] in ("error", "not_initialized") else 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())
