"""Deterministic Obsidian + AI Agent Vault bootstrapper for agent-vault."""
from __future__ import annotations

import argparse
import ctypes
from datetime import date
import importlib.util
import json
import locale
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from typing import Any
import uuid

REPO_ROOT = Path(__file__).resolve().parents[1]
PRESETS_DIR = REPO_ROOT / "presets"
TEMPLATES_DIR = REPO_ROOT / "templates"
OPTIONAL_SKILLS = ("vault-lecture-review", "vault-slide-archive")
STANDARD_EMPTY_DIRS = ("Inbox",)
VENDOR_NOTE = ".agents/vendor/yanhekit/skills/yanhekit/SKILL.md"
RESERVED = re.compile(r"(?i)(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)")
SEGMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")
_WINDOWS_DOCUMENTS_GUID = "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}"
_WINDOWS_DOWNLOADS_GUID = "{374DE290-123F-4565-9164-39C4925E467B}"


class BootstrapError(ValueError):
    """Configuration or invariant violation."""


def strip_path_quotes(raw: str | os.PathLike[str], *, resolve: bool = True) -> Path:
    if not isinstance(raw, (str, os.PathLike)):
        raise BootstrapError("Expected a directory or file path")
    cleaned = str(raw).strip()
    while len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in {'"', "'"}:
        cleaned = cleaned[1:-1].strip()
    if not cleaned or "\0" in cleaned:
        raise BootstrapError("Empty or invalid path")
    path = Path(cleaned).expanduser()
    if os.name == "nt" and any(RESERVED.match(part) or part.endswith((" ", "."))
                               or re.search(r'[<>:"|?*\x00-\x1f]', part)
                               for part in path.parts if part not in (path.anchor, "..")):
        raise BootstrapError(f"Invalid Windows path: {path}")
    if path.is_symlink() and not path.exists():
        raise BootstrapError(f"Dangling link: {path}")
    return path.resolve() if resolve else path


def _ensure_within(path: Path, root: Path) -> Path:
    resolved = path.resolve()
    if not resolved.is_relative_to(root.resolve()):
        raise BootstrapError(f"Path escapes {root}: {path}")
    return resolved


def _load_review_dispatch():
    script = TEMPLATES_DIR / "skills/vault-slide-archive/scripts/review_dispatch.py"
    scripts_dir = str(script.parent)
    spec = importlib.util.spec_from_file_location("vault_template_review_dispatch", script)
    if spec is None or spec.loader is None:
        raise BootstrapError(f"Unable to load review_dispatch from {script}")
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, scripts_dir)
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(scripts_dir)
    return module


def _norm_path(path: Path) -> Path:
    return Path(os.path.normcase(str(path.resolve())))


def _is_related(a: Path, b: Path) -> bool:
    na, nb = _norm_path(a), _norm_path(b)
    return na == nb or na.is_relative_to(nb) or nb.is_relative_to(na)


def _win_known_folder(guid_str: str) -> Path | None:
    if sys.platform != "win32":
        return None
    try:
        class _GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", ctypes.c_uint32),
                ("Data2", ctypes.c_uint16),
                ("Data3", ctypes.c_uint16),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        parsed = uuid.UUID(guid_str)
        guid = _GUID(
            parsed.time_low,
            parsed.time_mid,
            parsed.time_hi_version,
            (ctypes.c_ubyte * 8)(*parsed.bytes[8:]),
        )
        ptr = ctypes.c_wchar_p()
        hr = ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(ptr))
        if hr != 0 or not ptr.value:
            return None
        try:
            return Path(ptr.value).resolve()
        finally:
            ctypes.windll.ole32.CoTaskMemFree(ptr)
    except (AttributeError, OSError, ValueError):
        return None


def _linux_xdg_dir(kind: str) -> Path | None:
    if not sys.platform.startswith("linux"):
        return None
    exe = shutil.which("xdg-user-dir")
    if not exe:
        return None
    proc = subprocess.run([exe, kind], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    raw = proc.stdout.strip()
    if proc.returncode != 0 or not raw:
        return None
    resolved = Path(raw).expanduser().resolve()
    if resolved == Path.home().resolve():
        return None
    return resolved


def _detect_ui_locale() -> str:
    if sys.platform == "win32":
        try:
            lcid = ctypes.windll.kernel32.GetUserDefaultUILanguage()
            buf = ctypes.create_unicode_buffer(85)
            if ctypes.windll.kernel32.LCIDToLocaleName(lcid, buf, len(buf), 0) and buf.value:
                return buf.value
        except (AttributeError, OSError):
            pass
    for key in ("LC_ALL", "LANG"):
        val = os.environ.get(key, "").strip()
        if val:
            return val.split(".", 1)[0]
    loc = locale.getlocale()[0]
    return loc or ""


def _default_documents_dir() -> Path:
    return (
        _win_known_folder(_WINDOWS_DOCUMENTS_GUID)
        or _linux_xdg_dir("DOCUMENTS")
        or (Path.home() / "Documents").resolve()
    )


def _default_downloads_dir() -> Path:
    return (
        _win_known_folder(_WINDOWS_DOWNLOADS_GUID)
        or _linux_xdg_dir("DOWNLOAD")
        or (Path.home() / "Downloads").resolve()
    )


def _require_directory(path: Path, label: str) -> None:
    for parent in (path, *path.parents):
        if parent.exists():
            if not parent.is_dir():
                raise BootstrapError(f"{label} is not a directory: {parent}")
            break
        if parent.is_symlink():
            raise BootstrapError(f"{label} contains a dangling link: {parent}")


def _is_protected_root(path: Path) -> bool:
    norm = _norm_path(path)
    if norm == norm.parent:
        return True
    protected = {
        _norm_path(Path.home()),
        _norm_path(_default_documents_dir()),
        _norm_path(_default_downloads_dir()),
    }
    return norm in protected


def _validate_target_dir(target: Path, *, overwrite: bool = False) -> os.stat_result | None:
    try:
        target_stat = target.lstat()
    except (FileNotFoundError, NotADirectoryError):
        target_stat = None
    if target_stat is not None and (
        stat.S_ISLNK(target_stat.st_mode)
        or getattr(target_stat, "st_reparse_tag", None) == stat.IO_REPARSE_TAG_MOUNT_POINT
    ):
        raise BootstrapError(f"target_dir cannot be a symlink or junction: {target}")
    if _is_related(target, REPO_ROOT):
        raise BootstrapError(f"target_dir cannot overlap the installer repository: {target}")
    if _is_protected_root(target):
        raise BootstrapError(f"target_dir cannot be a drive root or system user directory: {target}")
    _require_directory(target, "target_dir")
    if target_stat is not None and not overwrite:
        raise BootstrapError(f"target_dir already exists (pass overwrite_target=true to replace): {target}")
    return target_stat


def _list_dir_entries(path: Path, limit: int = 30) -> tuple[list[str], int]:
    children = sorted(path.iterdir(), key=lambda p: (not p.is_dir(), p.name.casefold()))
    names = [f"{child.name}/" if child.is_dir() else child.name for child in children[:limit]]
    return names, len(children)


def _pick_available_vault_path(
    parent: Path,
    preferred_names: tuple[str, ...] = ("Obsidian Vault", "Agent-Vault", "My-Agent-Vault"),
    *,
    exclude: set[Path] | None = None,
) -> Path | None:
    for name in (*preferred_names, *(f"Agent-Vault-{i}" for i in range(2, 100))):
        candidate = parent / name
        try:
            _validate_target_dir(candidate)
            if _norm_path(candidate) not in (exclude or set()):
                return candidate.resolve()
        except (OSError, BootstrapError):
            continue
    return None


def _validate_external(path: Path, key: str, target: Path | None = None) -> None:
    _require_directory(path, key)
    if target is not None and _is_related(path, target):
        raise BootstrapError(f"{key} must be strictly outside target_dir: {path}")
    inside = _norm_path(path).is_relative_to(_norm_path(REPO_ROOT))
    if inside or (key != "downloads_dir" and _norm_path(REPO_ROOT).is_relative_to(_norm_path(path))):
        raise BootstrapError(f"{key} conflicts with the installer repository: {path}")


def _resolve_external_paths(config: dict[str, Any], downloads: Path, target: Path | None) -> dict[str, Path]:
    _validate_external(downloads, "downloads_dir", target)
    cache = strip_path_quotes(config["cache_dir"]) if "cache_dir" in config else _default_cache(downloads)
    _validate_external(cache, "cache_dir", target)
    paths = {"downloads_dir": downloads, "cache_dir": cache}
    for key, folder in (("yanhekit_workspace", "YanheKit"), ("autoslides_dir", "AutoSlides"),
                        ("slide_review_dir", "Slide-Review"), ("backups_dir", "Backups")):
        path = strip_path_quotes(config[key]) if key in config else (cache / folder).resolve()
        _validate_external(path, key, target)
        paths[key] = path
    return paths


def probe_os_paths(target_dir: str | None = None, downloads_dir: str | None = None) -> dict[str, Any]:
    """Read-only suggestions and validation for target_dir and downloads_dir."""
    home = Path.home().resolve()
    docs, downloads = _default_documents_dir(), _default_downloads_dir()
    result: dict[str, Any] = {
        "os": platform.system(), "ui_locale": _detect_ui_locale(),
        "home_dir": home.as_posix(), "documents_dir": docs.as_posix(),
        "downloads_dir": downloads.as_posix(),
    }
    target = None
    if target_dir is not None:
        try:
            target = strip_path_quotes(target_dir, resolve=False)
            _validate_target_dir(target, overwrite=True)
            target = target.resolve()
            exists = target.exists()
            entries, total = _list_dir_entries(target) if exists else ([], 0)
            result.update(
                target_dir=target.as_posix(),
                target_valid=True,
                target_exists=exists,
                target_empty=(total == 0),
                target_entries=entries,
                target_total_entries=total,
                target_error=None,
            )
        except (OSError, ValueError) as exc:
            result.update(
                target_dir=target_dir,
                target_valid=False,
                target_exists=False,
                target_empty=True,
                target_entries=[],
                target_total_entries=0,
                target_error=str(exc),
            )
            target = None
    if downloads_dir is not None:
        try:
            dl = strip_path_quotes(downloads_dir)
            paths = _resolve_external_paths({}, dl, target)
            dl_exists = dl.exists()
            result.update(
                downloads_dir_input=dl.as_posix(),
                downloads_valid=True,
                downloads_exists=dl_exists,
                downloads_will_create=(not dl_exists),
                downloads_error=None,
                cache_dir=paths["cache_dir"].as_posix(),
                backups_dir=paths["backups_dir"].as_posix(),
            )
        except (OSError, ValueError) as exc:
            result.update(
                downloads_dir_input=downloads_dir,
                downloads_valid=False,
                downloads_exists=False,
                downloads_will_create=False,
                downloads_error=str(exc),
            )
    targets, sources = [], []
    for parent in dict.fromkeys((docs, home / "Documents", home)):
        candidate = _pick_available_vault_path(parent, exclude={_norm_path(p) for p in targets})
        if candidate:
            targets.append(candidate)
        if len(targets) == 2:
            break
    for candidate in dict.fromkeys((downloads, home / "Downloads", home / "Agent-Vault-Downloads")):
        try:
            _resolve_external_paths({}, candidate, target)
            sources.append(candidate.as_posix())
        except (OSError, BootstrapError):
            continue
    result.update(target_dir_candidates=[p.as_posix() for p in targets], downloads_dir_candidates=sources[:2])
    return result


def _default_cache(downloads: Path) -> Path:
    default = (downloads / "Agent-Vault").resolve()
    if not _is_related(default, REPO_ROOT):
        return default
    for i in range(1, 102):
        suffix = "" if i == 1 else f"-{i}"
        candidate = downloads / f"Agent-Vault-Cache{suffix}"
        if not candidate.exists() and not candidate.is_symlink() and not _is_related(candidate, REPO_ROOT):
            return candidate.resolve()
    raise BootstrapError("No available cache directory. Specify cache_dir.")


def _resolve_paths(config: dict[str, Any], *, overwrite_target: bool = False) -> dict[str, Path]:
    if not config.get("target_dir"):
        raise BootstrapError("Missing required config field: target_dir")
    target = strip_path_quotes(config["target_dir"], resolve=False)
    _validate_target_dir(target, overwrite=overwrite_target)
    target = target.resolve()
    downloads = strip_path_quotes(config["downloads_dir"]) if "downloads_dir" in config else _default_downloads_dir()
    return {"target_dir": target, **_resolve_external_paths(config, downloads, target)}


def _load_preset(preset_id: str) -> dict[str, Any]:
    if not isinstance(preset_id, str) or not SEGMENT.fullmatch(preset_id) or RESERVED.match(preset_id):
        raise BootstrapError(f"Invalid preset: {preset_id!r}")
    path = _ensure_within(PRESETS_DIR / preset_id / "preset.json", PRESETS_DIR)
    if not path.is_file():
        raise BootstrapError(f"Unknown preset: {preset_id!r}")
    preset = json.loads(path.read_text(encoding="utf-8-sig"))
    if (preset["id"] != preset_id or not re.fullmatch(r"[0-9a-f]{40}", preset["yanhekit_commit"])
            or not preset["yanhekit_repo"].startswith("https://")):
        raise BootstrapError("Invalid preset metadata")
    return preset


def _validate_date(raw: str) -> str:
    if not isinstance(raw, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw.strip()):
        raise BootstrapError(f"Date must be YYYY-MM-DD: {raw!r}")
    try:
        return date.fromisoformat(raw.strip()).isoformat()
    except ValueError as exc:
        raise BootstrapError(f"Invalid date: {raw}") from exc


def _validate_week1_monday(raw: str) -> str:
    parsed = date.fromisoformat(_validate_date(raw))
    if parsed.weekday() != 0:
        raise BootstrapError(f"week1_monday must be a Monday (got {parsed.isoformat()}, weekday={parsed.weekday()})")
    return parsed.isoformat()


def _resolve_visual_model(config: dict[str, Any]) -> str | None:
    value = config.get("visual_reviewer_model")
    if value is None:
        return None
    if not _load_review_dispatch().valid_model_id(value):
        raise BootstrapError("visual_reviewer_model must be a full model name")
    return value.strip()


def _render_template(template_path: Path, replacements: dict[str, str]) -> str:
    text = template_path.read_text(encoding="utf-8-sig")
    return re.sub(r"{{([A-Za-z0-9_]+)}}", lambda m: replacements.get(m[1], m[0]), text)


def _ascii_slug(value: str, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "-", value).strip("-") or fallback
    if RESERVED.match(value.strip()) or RESERVED.match(cleaned):
        cleaned = cleaned[:59] + "-safe"
    return cleaned[:64]


def _cell(value: Any) -> str:
    return " ".join(str(value).splitlines()).replace("|", r"\|")


def _normalize_courses(config: dict[str, Any]) -> list[dict[str, Any]]:
    source_list = config.get("courses", [])
    if not isinstance(source_list, list):
        raise BootstrapError("courses must be an array")
    normalized: list[dict[str, Any]] = []
    used_rel: set[str] = set()
    for idx, item in enumerate(source_list, 1):
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"].strip():
            raise BootstrapError(f"courses[{idx-1}] requires a name")
        for key in ("name", "domain", "slug", "code", "teacher", "schedule_summary"):
            if key in item and not isinstance(item[key], str):
                raise BootstrapError(f"Expected string for {key}")
        for key in ("teachers", "slots"):
            if key in item and (not isinstance(item[key], list) or not all(isinstance(v, str) for v in item[key])):
                raise BootstrapError(f"Expected string array for {key}")
        name = " ".join(item["name"].strip().splitlines())
        domain = _ascii_slug(str(item.get("domain", "General-Education")), "General-Education")
        slug = _ascii_slug(str(item.get("slug", f"Course-{idx:02d}")), f"Course-{idx:02d}")
        rel = f"Academic/{domain}/{slug}"
        suffix = 2
        while rel.casefold() in used_rel:
            ending = f"-{suffix}"
            slug_try = slug[:64-len(ending)] + ending
            rel = f"Academic/{domain}/{slug_try}"
            suffix += 1
        slug = rel.split("/")[-1]
        used_rel.add(rel.casefold())
        teachers = item.get("teachers")
        if teachers:
            teacher_str = "、".join(str(t).strip() for t in teachers if str(t).strip()) or "待补充"
        else:
            teacher_str = str(item.get("teacher", "")).strip() or "待补充"
        slots = item.get("slots")
        if isinstance(slots, list) and slots:
            schedule_summary = "；".join(str(s).strip() for s in slots if str(s).strip())
        else:
            schedule_summary = str(item.get("schedule_summary", "")).strip() or "待补充"
        normalized.append({
            "name": name,
            "code": str(item.get("code", "")).strip() or "待补充",
            "teacher": teacher_str,
            "domain": domain,
            "slug": slug,
            "rel_dir": rel,
            "schedule_summary": schedule_summary,
        })
    return normalized


def _format_timetable_sections(data: dict[str, Any]) -> tuple[str, str, str, str]:
    if not isinstance(data, dict):
        raise BootstrapError("timetable must be an object")
    for key in ("schedule", "undetermined_courses", "adjustments"):
        if not isinstance(data.get(key, []), list):
            raise BootstrapError(f"timetable.{key} must be an array")
    rows = ["| 星期 | 节次 | 课程 | 教师 | 周次 | 教室 |", "|:---|:---|:---|:---|:---|:---|"]
    for row in data.get("schedule", []):
        if not isinstance(row, dict) or not isinstance(row.get("course_name"), str) or not row["course_name"].strip():
            raise BootstrapError("schedule rows require course_name")
        for field in ("weekday_label", "periods", "teacher", "weeks", "classroom"):
            if row.get(field) is not None and not isinstance(row[field], str):
                raise BootstrapError(f"schedule.{field} must be text")
        if type(row.get("adjusted", False)) is not bool:
            raise BootstrapError("adjusted must be boolean")
        values = [row.get(key) or "—" for key in ("weekday_label", "periods", "course_name", "teacher", "weeks", "classroom")]
        if row.get("adjusted"):
            values[2] += "（调课）"
        rows.append("| " + " | ".join(map(_cell, values)) + " |")
    if len(rows) == 2:
        rows.append("| — | — | 尚未登记排课 | — | — | — |")

    pending = []
    for row in data.get("undetermined_courses", []):
        if not isinstance(row, dict) or not isinstance(row.get("name"), str) or not row["name"].strip():
            raise BootstrapError("undetermined_courses rows require name")
        line = "- **" + _cell(row["name"]) + "**"
        for key, label in (("code", "课程号"), ("weeks", "周次"), ("teacher", "教师")):
            if row.get(key) is not None and not isinstance(row[key], str):
                raise BootstrapError(f"undetermined_courses.{key} must be text")
            if row.get(key):
                line += f"　{label} {_cell(row[key])}"
        pending.append(line)
    adjustments = data.get("adjustments", [])
    notes = data.get("notes", [])
    if isinstance(notes, str):
        notes = [notes]
    if not isinstance(notes, list) or not all(isinstance(v, str) for v in [*adjustments, *notes, data.get("source_note", "")]):
        raise BootstrapError("Expected text in timetable notes and adjustments")
    details = [data.get("source_note", ""), *notes]
    return ("\n".join(rows), "\n".join(pending) or "　　暂无时间未定课程。",
            "\n".join("- " + _cell(x) for x in adjustments if x.strip()) or "　　暂无已登记的调停课记录。",
            "".join("\n\n　　" + _cell(x) for x in details if x.strip()))


def _redact(text: str) -> str:
    return re.sub(r"://[^/\s]+@", "://***@", text)


def _run(cmd: list[str], *, cwd: Path | None = None, check: bool = True,
         timeout: float | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", PYTHONDONTWRITEBYTECODE="1",
               PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        env.pop(key, None)
    try:
        proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", env=env, timeout=timeout, check=False)
    except OSError as exc:
        raise BootstrapError(_redact(str(exc))) from None
    except subprocess.TimeoutExpired:
        raise BootstrapError(f"Timed out after {timeout}s: {_redact(' '.join(cmd))}") from None
    proc.args = [_redact(arg) for arg in cmd]
    proc.stderr = _redact(proc.stderr)
    proc.stdout = _redact(proc.stdout)
    if check:
        proc.check_returncode()
    return proc


def _git_identity_args(repo: Path) -> list[str]:
    name = _run(["git", "-C", str(repo), "config", "--get", "user.name"], check=False).stdout.strip()
    email = _run(["git", "-C", str(repo), "config", "--get", "user.email"], check=False).stdout.strip()
    args: list[str] = []
    if not name:
        args.extend(["-c", "user.name=Agent Vault User"])
    if not email:
        args.extend(["-c", "user.email=vault@local.invalid"])
    args.extend(["-c", "commit.gpgsign=false"])
    return args


def _init_git_and_submodule(target: Path, preset: dict, init_yanhekit: bool, local: Path | None) -> str:
    _ensure_within(target / ".git", target)
    _run(["git", "-C", str(target), "init", "-b", "main"])
    if init_yanhekit:
        rel = ".agents/vendor/yanhekit"
        sub_dir = _ensure_within(target / rel, target)
        url = preset["yanhekit_repo"]
        cmd = ["git", "-C", str(target)]
        if local:
            cmd.extend(["-c", "protocol.file.allow=always", "-c", f"url.{local.as_uri()}.insteadOf={url}"])
        _run([*cmd, "submodule", "add", url, rel], timeout=120)
        _run(["git", "-C", str(sub_dir), "checkout", "--detach", preset["yanhekit_commit"]], timeout=120)
        # The only skill link whose destination is materialized after the staging audit.
        if not _ensure_within(target / VENDOR_NOTE, target).is_file():
            raise BootstrapError(f"Missing pinned vendor documentation: {VENDOR_NOTE}")
    _run(["git", "-C", str(target), "add", "-A"])
    _run(["git", "-C", str(target), *_git_identity_args(target), "commit", "-m", "chore: bootstrap agent vault"])
    return _run(["git", "-C", str(target), "rev-parse", "HEAD"]).stdout.strip()


def _write(root: Path, path: Path, content: str) -> None:
    destination = _ensure_within(path, root)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(content, encoding="utf-8")


def _copy_files(root: Path, source: Path, destination: Path, *, mirror=False, slide_enabled=True, vendor_enabled=False) -> None:
    for src in source.rglob("*"):
        if not src.is_file() or "__pycache__" in src.parts or src.suffix in {".pyc", ".pyo"}:
            continue
        if mirror and src.name in {"settings.yaml", "course-map.json"}:
            continue
        dst = _ensure_within(destination / src.relative_to(source), root)
        if not mirror and src.suffix == ".md" and source.name in OPTIONAL_SKILLS:
            content = src.read_text(encoding="utf-8")
            if not slide_enabled:
                content = re.sub(r"\[([^\]]+)\]\((?:\.\./)+vault-slide-archive/[^)]+\)", r"\1", content)
            if not vendor_enabled:
                content = content.replace(f"[上游 SKILL.md](../../../{VENDOR_NOTE})", f"`../../../{VENDOR_NOTE}`")
            _write(root, dst, content)
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)


def _check_skill_links(root: Path, *, pending_vendor=False) -> None:
    # Reuse the audit parser so code samples and URL escapes are handled consistently.
    spec = importlib.util.spec_from_file_location("vault_audit", TEMPLATES_DIR / "scripts/vault_audit.py")
    audit = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(audit)
    headings = {}
    for folder in (".agents/skills", ".claude/skills"):
        for note in (root / folder).rglob("*.md"):
            body = audit.active_text(note.relative_to(root), note.read_text(encoding="utf-8-sig"))
            for raw, kind in audit.links(body):
                path, fragment = audit.split_fragment(raw)
                if kind != "markdown" or re.match(r"^[a-zA-Z][\w+.-]*:", path):
                    continue
                dest = _ensure_within(note.parent / path, root) if path else note
                if pending_vendor and dest == root.resolve() / VENDOR_NOTE and not fragment:
                    continue  # checked immediately after checkout, before git add/commit
                if not dest.exists():
                    raise BootstrapError(f"Broken skill link in {note.relative_to(root)}: {path}")
                if fragment and dest.suffix.lower() == ".md":
                    if dest not in headings:
                        headings[dest] = audit.heading_inventory(dest.read_text(encoding="utf-8-sig"))
                    if audit.heading_slug(fragment) not in headings[dest]:
                        raise BootstrapError(f"Broken skill anchor in {note.relative_to(root)}: {raw}")


def _remove_readonly(func, path, exc_info):
    if not isinstance(exc_info[1], PermissionError):
        raise exc_info[1]
    os.chmod(path, stat.S_IWRITE)
    func(path)


def bootstrap_vault(config: dict[str, Any]) -> dict[str, Any]:
    """Validate before staging. Publish only a verified, committed tree."""
    if not shutil.which("git"):
        raise BootstrapError("Git is required")
    preset_id = config.get("preset", "bit")
    preset = _load_preset(preset_id)
    optional = config.get("optional_skills", preset["default_optional_skills"])
    if not isinstance(optional, list) or any(skill not in OPTIONAL_SKILLS for skill in optional):
        raise BootstrapError("Invalid optional_skills")
    enabled = sorted(set(preset["core_skills"]) | set(optional))
    for skill in enabled:
        if not SEGMENT.fullmatch(skill) or not (TEMPLATES_DIR / "skills" / skill / "SKILL.md").is_file():
            raise BootstrapError(f"Unknown skill: {skill}")
    mirror = config.get("claude_skills_mirror", True)
    init = config.get("init_yanhekit_submodule", "vault-lecture-review" in enabled)
    overwrite_target = config.get("overwrite_target", False)
    if type(mirror) is not bool or type(init) is not bool or type(overwrite_target) is not bool:
        raise BootstrapError("Expected boolean for mirror, submodule, and overwrite_target options")
    semester = config.get("semester")
    if not isinstance(semester, str) or not SEGMENT.fullmatch(semester) or RESERVED.match(semester):
        raise BootstrapError("semester must be a safe 1–32 character ASCII segment")
    week1 = _validate_week1_monday(config.get("week1_monday", ""))
    today = _validate_date(config.get("today", date.today().isoformat()))
    visual_model = _resolve_visual_model(config)
    courses = _normalize_courses(config)
    sections = _format_timetable_sections(config.get("timetable", {}))
    paths = _resolve_paths(config, overwrite_target=overwrite_target)
    final = paths["target_dir"]
    original_target = _validate_target_dir(final, overwrite=overwrite_target)
    local = None
    if init:
        source = strip_path_quotes(config["yanhekit_source"]) if "yanhekit_source" in config else REPO_ROOT / "vendor/yanhekit"
        if (source / ".git").exists():
            local = source.resolve()
            if _run(["git", "-C", str(local), "cat-file", "-e", preset["yanhekit_commit"] + "^{commit}"],
                    check=False, timeout=120).returncode:
                raise BootstrapError("Local YanheKit source lacks the pinned commit")
        elif "yanhekit_source" in config:
            raise BootstrapError("yanhekit_source must be a Git checkout")

    shared = {
        "schema_version": 1, "preset": preset_id, "semester": semester, "week1_monday": week1,
        "enabled_skills": enabled, "claude_skills_mirror": mirror, "preferences": {"source_cleanup": None},
    }
    machine = {
        "paths": {("vault_root" if k == "target_dir" else k): v.as_posix() for k, v in paths.items()},
        "models": {"visual_reviewer": visual_model, "known_models_snapshot": []},
    }
    final.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=f".{final.name}.staging-", dir=final.parent))
    cleanup_warning = None
    try:
        _ensure_within(stage, final.parent)
        _render_vault(stage, shared, machine, preset, courses, sections, today, init)
        issues = _verify(stage, today, pending_vendor=init)
        for key, path in paths.items():
            if key != "target_dir":
                _validate_external(path, key, final)
                path.mkdir(parents=True, exist_ok=True)
        git_commit = _init_git_and_submodule(stage, preset, init, local)
        current_target = _validate_target_dir(final, overwrite=overwrite_target)
        replaced_backup: Path | None = None
        if current_target is not None:
            if original_target is None or not os.path.samestat(original_target, current_target):
                raise BootstrapError(f"target_dir changed during installation: {final}")
            replaced_backup = final.parent / f".{final.name}.replacing-{uuid.uuid4().hex[:8]}"
            final.rename(replaced_backup)
        try:
            stage.rename(final)
        except BaseException:
            if replaced_backup is not None and replaced_backup.exists() and not final.exists():
                replaced_backup.rename(final)
            raise
        if replaced_backup is not None:
            try:
                shutil.rmtree(replaced_backup, onerror=_remove_readonly)
            except OSError as exc:
                cleanup_warning = f"Vault installed; could not fully remove the previous directory at {replaced_backup}: {exc}"
    except BaseException:
        if stage.exists():
            shutil.rmtree(stage, onerror=_remove_readonly)
        raise
    return {
        "status": "ok", "preset": preset_id, "target_dir": final.as_posix(),
        "overwrote_target": replaced_backup is not None,
        **({"cleanup_warning": cleanup_warning} if cleanup_warning else {}),
        "semester": semester, "week1_monday": week1, "course_count": len(courses),
        "installed_skills": enabled, "claude_skills_mirror": mirror, "visual_reviewer_model": visual_model,
        "yanhekit_submodule_initialized": init, "git_commit": git_commit, "todo_ddl_check": "ok",
        "vault_audit_issues": sum(issues.values()), "vault_audit_summary": issues,
    }


def _render_vault(target: Path, shared: dict, machine: dict, preset: dict, courses: list,
                  sections: tuple[str, ...], today: str, vendor_enabled: bool) -> None:
    semester, week1_monday = shared["semester"], shared["week1_monday"]
    enabled_skills = shared["enabled_skills"]
    lecture_enabled = "vault-lecture-review" in enabled_skills
    slide_enabled = "vault-slide-archive" in enabled_skills
    for folder in STANDARD_EMPTY_DIRS:
        _write(target, target / folder / ".gitkeep", "")

    # Prepare dynamic template fragments
    if courses:
        course_table = "\n".join(
            f"| {_cell(c['name'])} | [[{c['rel_dir']}/AGENTS.md\\|当前状态与课程指令]] |" for c in courses
        )
        home_course_links = "\n".join(
            f"- [[{c['rel_dir']}/Course Index 课程索引|{_cell(c['name'])}]]（[[{c['rel_dir']}/AGENTS.md|学习状态]]）"
            for c in courses
        )
        course_overview_table = "\n".join([
            "| 课程 | 代码 | 教师 | 常规时段 | 课程入口 |",
            "|:---|:---|:---|:---|:---|",
            *(
                f"| {_cell(c['name'])} | {_cell(c['code'])} | {_cell(c['teacher'])} | {_cell(c['schedule_summary'])} | [[{c['rel_dir']}/Course Index 课程索引\\|索引]] |"
                for c in courses
            ),
        ])
        progress_table = "\n".join(
            f"| {_cell(c['name'])} | 待核查 | 尚未开始 | 待核算 | [[{c['rel_dir']}/AGENTS.md\\|课程状态]] |"
            for c in courses
        )
        course_names = {c["name"].casefold() for c in courses}
        task_headings = {"vault 初始化"}
        task_sections = []
        for course in courses:
            heading = course["name"]
            if heading.casefold() in task_headings:
                base = f"{heading} ({course['domain']}/{course['slug']})"
                heading = base
                suffix = 2
                while heading.casefold() in course_names or heading.casefold() in task_headings:
                    heading = f"{base}-{suffix}"
                    suffix += 1
            task_headings.add(heading.casefold())
            task_sections.append(f">\n> ### {heading}\n>\n> 　　暂未登记结构化作业任务。\n")
        course_task_sections = "".join(task_sections)
    else:
        course_table = "| （尚未建档课程） | 在 `Academic/<学科>/<课程>/` 新建课程目录后补入本表 |"
        home_course_links = "　　暂未建档具体课程，可随时在 `Academic/` 下按学科新建课程目录。"
        course_overview_table = (
            "| 课程 | 代码 | 教师 | 常规时段 | 课程入口 |\n"
            "|:---|:---|:---|:---|:---|\n"
            "| （尚未建档课程） | — | — | — | — |"
        )
        progress_table = "| （尚未建档课程） | — | — | — | — |"
        course_task_sections = ""

    optional_rows: list[str] = []
    if lecture_enabled:
        optional_rows.append(
            "| 查课堂作业/通知、搜字幕或用 YanheKit | [vault-lecture-review](.agents/skills/vault-lecture-review/SKILL.md)；只查时按所问作答。 |\n"
        )
    if slide_enabled:
        optional_rows.append(
            "| 查找、提取或归档课件 | [vault-slide-archive](.agents/skills/vault-slide-archive/SKILL.md)；只找不转换，视觉审核走独立子代理。 |\n"
        )

    slide_archive_ref = (
        "获取与提取见[课件技能](../../../.agents/skills/vault-slide-archive/SKILL.md)"
        if slide_enabled
        else "启用 `vault-slide-archive` 技能后可走自动精简流水线"
    )
    slide_delivery_ref = (
        "；批量范围与缺项/考勤提醒见[课堂材料归档交付](../../../.agents/skills/vault-slide-archive/references/delivery.md)"
        if slide_enabled
        else ""
    )

    schedule_md, undetermined_md, adjustments_md, notes_md = sections

    replacements = {
        "SEMESTER": semester,
        "WEEK1_MONDAY": week1_monday,
        "PRESET_NAME": preset["name"],
        "TODAY": today,
        "COURSE_TABLE": course_table,
        "HOME_COURSE_LINKS": home_course_links,
        "COURSE_OVERVIEW_TABLE": course_overview_table,
        "PROGRESS_TABLE": progress_table,
        "COURSE_TASK_SECTIONS": course_task_sections,
        "OPTIONAL_TASK_ROWS": "".join(optional_rows),
        "SLIDE_ARCHIVE_REF": slide_archive_ref,
        "SLIDE_DELIVERY_REF": slide_delivery_ref,
        "TIMETABLE_NOTES": notes_md,
        "SCHEDULE_TABLE": schedule_md,
        "UNDETERMINED_SECTION": undetermined_md,
        "ADJUSTMENTS_SECTION": adjustments_md,
    }

    # Copy base static files & .obsidian settings
    base_dir = TEMPLATES_DIR / "base"
    for name in (".gitignore", "CLAUDE.md"):
        shutil.copyfile(base_dir / name, _ensure_within(target / name, target))
    _copy_files(target, base_dir / ".obsidian", target / ".obsidian")

    # Render base templates
    rendered_targets = [
        (base_dir / "AGENTS.md.tmpl", target / "AGENTS.md"),
        (base_dir / "Home.md.tmpl", target / "Home.md"),
        (base_dir / "To-Do-List.md.tmpl", target / "To-Do-List.md"),
        (base_dir / "Academic/AGENTS.md.tmpl", target / "Academic/AGENTS.md"),
        (
            base_dir / "Academic/Course-Planning/Semester Timetable.md.tmpl",
            target / f"Academic/Course-Planning/{semester}/Semester Timetable {semester} 本学期主课表.md",
        ),
        (
            base_dir / "Engineering/Tools/Topic Index 主题索引.md.tmpl",
            target / "Engineering/Tools/Topic Index 主题索引.md",
        ),
        (
            base_dir / "Engineering/Tools/Vault-Management/Vault Maintenance 知识库维护.md.tmpl",
            target / "Engineering/Tools/Vault-Management/Vault Maintenance 知识库维护.md",
        ),
        (
            base_dir / "Engineering/Tools/Vault-Management/Resource Archiving 资源归档规范.md.tmpl",
            target / "Engineering/Tools/Vault-Management/Resource Archiving 资源归档规范.md",
        ),
    ]
    for src, dst in rendered_targets:
        _write(target, dst, _render_template(src, replacements))

    handoff_dst = target / "Engineering/Tools/Vault-Management/Learning Handoff 学习交接规范.md"
    shutil.copyfile(base_dir / handoff_dst.relative_to(target), _ensure_within(handoff_dst, target))

    # Scaffold selected courses
    course_tmpl_dir = TEMPLATES_DIR / "course"
    for course in courses:
        cdir = target / course["rel_dir"]
        for sub in ("Slides", "Homework"):
            _write(target, cdir / sub / ".gitkeep", "")
        c_repl = {
            **replacements,
            "COURSE_NAME": _cell(course["name"]),
            "COURSE_CODE": _cell(course["code"]),
            "TEACHER": _cell(course["teacher"]),
            "SCHEDULE_SUMMARY": _cell(course["schedule_summary"]),
            "COURSE_REL_DIR": course["rel_dir"],
        }
        for name in ("Course Index 课程索引.md", "AGENTS.md"):
            _write(target, cdir / name, _render_template(course_tmpl_dir / (name + ".tmpl"), c_repl))

    _copy_files(target, TEMPLATES_DIR / "scripts", target / ".agents/scripts")
    for name in enabled_skills:
        dst = target / ".agents/skills" / name
        _copy_files(target, TEMPLATES_DIR / "skills" / name, dst, slide_enabled=slide_enabled, vendor_enabled=vendor_enabled)
        if shared["claude_skills_mirror"]:
            _copy_files(target, dst, target / ".claude/skills" / name, mirror=True)
    for name, data in (("vault-config", shared), ("vault-local", machine)):
        _write(target, target / f".agents/{name}.json", json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def _verify(target: Path, today: str, *, pending_vendor: bool) -> dict[str, int]:
    todo_script = target / ".agents/scripts/todo_ddl.py"
    _ensure_within(target / "To-Do-List.md", target)
    for action in ("--write", "--check"):
        _run([sys.executable, "-B", str(todo_script), action, "--as-of", today], cwd=target)
    audit_script = target / ".agents/scripts/vault_audit.py"
    audit_proc = _run([sys.executable, "-B", str(audit_script)])
    audit_report = json.loads(audit_proc.stdout.lstrip("\ufeff"))

    actionable_nav = audit_report.get("navigation", {}).get("actionable", {})
    actionable_nav_count = sum(len(v) for v in actionable_nav.values() if isinstance(v, list))
    issues = {
        "missing_local_links": len(audit_report.get("missing_local_links", [])),
        "ambiguous_local_links": len(audit_report.get("ambiguous_local_links", [])),
        "non_ascii_directories": len(audit_report.get("non_ascii_directories", [])),
        "empty_files": len(audit_report.get("empty_files", [])),
        "heading_anchors_missing": len(audit_report.get("heading_anchors", {}).get("missing", [])),
        "heading_anchors_ambiguous": len(audit_report.get("heading_anchors", {}).get("ambiguous", [])),
        "heading_anchors_incomplete": len(audit_report.get("heading_anchors", {}).get("incomplete", [])),
        "folder_declaration_errors": len(audit_report.get("navigation", {}).get("folder_declaration_errors", [])),
        "actionable_navigation_gaps": actionable_nav_count,
    }
    total_issues = sum(issues.values())
    if total_issues > 0:
        raise BootstrapError(f"vault_audit.py reported non-zero issues after bootstrap: {json.dumps(issues, ensure_ascii=False)}")

    _check_skill_links(target, pending_vendor=pending_vendor)
    return issues


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", help="Path to bootstrap JSON configuration file")
    parser.add_argument("--probe-paths", action="store_true", help="Probe concrete OS paths (read-only) and print JSON")
    parser.add_argument("--target-dir", help="Validate a proposed target with --probe-paths")
    parser.add_argument("--downloads-dir", help="Validate a proposed downloads directory with --probe-paths")
    args = parser.parse_args(argv)
    try:
        if args.probe_paths:
            print(json.dumps(probe_os_paths(target_dir=args.target_dir, downloads_dir=args.downloads_dir),
                             ensure_ascii=False, indent=2))
            return 0
        if not args.config:
            raise BootstrapError("Missing required argument: --config")
        config_path = strip_path_quotes(args.config)
        config = json.loads(config_path.read_text(encoding="utf-8-sig"))
        if not isinstance(config, dict):
            raise BootstrapError("Config JSON root must be an object")
        result = bootstrap_vault(config)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (BootstrapError, OSError, ValueError, subprocess.CalledProcessError) as exc:
        detail = str(exc)
        if isinstance(exc, subprocess.CalledProcessError):
            detail = f"{exc}\nstdout: {exc.stdout}\nstderr: {exc.stderr}"
        print(json.dumps({"status": "error", "message": _redact(detail)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
