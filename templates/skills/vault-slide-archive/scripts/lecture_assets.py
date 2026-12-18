# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""External-only lecture extraction, source normalization and review validation."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import tempfile

VAULT = Path(__file__).resolve().parents[4]
IMAGES = {".png", ".jpg", ".jpeg", ".webp"}
YANHEKIT_PLATFORM = "yanhekit-platform"
YANHEKIT_VIDEO = "yanhekit-video"
YANHEKIT_SOURCE_ALIASES = {"yanhekit": YANHEKIT_PLATFORM}
EXTRACT_OPTIONS = ["--write-timeline", "--json",
                   "--phash-redundant", "--phash-exclusion", "--ml-classify",
                   "--ml-autocrop-maybe", "--ml-postcrop-dedup",
                   "--ssim-threshold", "0.9985", "--enable-downsampling", "true",
                   "--downsample-width", "480", "--downsample-height", "270",
                   "--chunk-size", "100", "--jpeg-quality", "95"]


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write_json(path, value):
    path = Path(path)
    stream = tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def local_config(vault=None):
    path = (vault or VAULT) / ".agents/vault-local.json"
    data = read_json(path) if path.exists() or path.is_symlink() else {}
    if not isinstance(data, dict) or not isinstance(data.get("paths", {}), dict) or not isinstance(data.get("models", {}), dict):
        raise ValueError(f"Malformed local config: {path}")
    return data


def external_dir(key, explicit=None):
    """Resolve a CLI override, environment variable or machine-local default."""
    value = explicit or os.environ.get(key.upper()) or os.environ.get("AGENT_VAULT_" + key.upper())
    if not value:
        value = local_config().get("paths", {}).get(key)
        if value and not Path(value).is_absolute():
            raise ValueError(f"Local path must be absolute: {key}")
    if not value:
        raise ValueError(f"Specify a path or set {key} in .agents/vault-local.json")
    path = external(value)
    if path.exists() and not path.is_dir():
        raise ValueError(f"{key} must be a directory")
    return path


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def natural(value):
    return [int(s) if s.isdigit() else s.casefold() for s in re.split(r"(\d+)", str(value))]


def external(path):
    path = Path(path).expanduser().resolve()
    if path == VAULT or path.is_relative_to(VAULT) or VAULT.is_relative_to(path):
        raise ValueError("Output must be outside the vault and cannot be its ancestor")
    return path


def source_file(root, value):
    if not isinstance(value, str) or not value:
        raise ValueError("Source filename must be a nonempty relative path")
    relative = Path(value)
    path = (root / relative).resolve()
    if relative.is_absolute() or not path.is_relative_to(root.resolve()):
        raise ValueError(f"Source path escapes its directory: {value}")
    if not path.is_file():
        raise ValueError(f"Missing source file: {value}")
    return path


def seconds(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError("Media time must be a finite nonnegative number")
    return float(value)


def stamp():
    return datetime.now(timezone.utc).isoformat()


def resolve_source(folder, source):
    """Resolve the requested source while keeping the legacy yanhekit name readable."""
    folder = Path(folder)
    source = YANHEKIT_SOURCE_ALIASES.get(source, source)
    if source != "auto":
        return source
    if (folder / "slides/index.json").is_file():
        marker = folder / ".cache/slide-source.json"
        if marker.is_file():
            try:
                value = read_json(marker).get("source")
                if value in {YANHEKIT_PLATFORM, YANHEKIT_VIDEO}:
                    return value
            except (OSError, ValueError, AttributeError):
                pass
        if (folder / "录播-屏幕.mp4").is_file():
            return YANHEKIT_VIDEO
        return YANHEKIT_PLATFORM
    return "autoslides"


def fingerprint(value):
    payload = dict(value, adapter_sha256=digest(__file__))
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def intact(run, record):
    if record.get("status") != "complete" or not record.get("artifacts"):
        return False
    try:
        return all(digest(source_file(run, p)) == h for p, h in record["artifacts"].items())
    except (OSError, ValueError):
        return False


def new_run(output, kind, spec):
    output = external(output)
    key = fingerprint(spec)
    base = output / f"{kind}-{key[:16]}"
    for suffix in range(10000):
        run = base if not suffix else base.with_name(base.name + f"-{suffix:03}")
        if run.exists():
            if run.is_symlink() or run.resolve().parent != output:
                raise ValueError("Run directory cannot be a link outside the output directory")
            try:
                record = read_json(run / "run.json")
                if record.get("fingerprint") == key and intact(run, record):
                    return run, record, True
            except (OSError, ValueError):
                pass
            continue
        run.mkdir(parents=True)
        record = {"schema_version": 1, "kind": kind, "fingerprint": key,
                  "status": "running", "started_at": stamp(), "spec": spec}
        write_json(run / "run.json", record)
        return run, record, False
    raise ValueError("Too many incomplete runs in output directory")


def finish(run, record, status, **details):
    record.update(status=status, finished_at=stamp(), **details)
    if status == "complete":
        record["artifacts"] = {p.relative_to(run).as_posix(): digest(p)
                               for p in sorted(run.rglob("*")) if p.is_file() and p.name != "run.json"}
    write_json(run / "run.json", record)


def find_extractor(explicit=None):
    candidate = explicit or os.environ.get("AUTOSLIDES_EXTRACTOR") or shutil.which("SlidesExtractor")
    if candidate:
        path = Path(candidate).expanduser().resolve()
        if not path.is_file():
            raise ValueError(f"Extractor not found: {path}")
        return path
    root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local/share") / "VaultTools/AutoSlidesExtractor/2.0.0"
    matches = sorted(root.rglob("AutoSlidesExtractor.exe")) if root.exists() else []
    if len(matches) == 1:
        return matches[0].resolve()
    if not matches:
        program_files = os.environ.get("ProgramFiles(x86)")
        if program_files:
            installed = Path(program_files) / "AutoSlides Extractor" / "AutoSlidesExtractor.exe"
            if installed.is_file():
                return installed.resolve()
    raise ValueError("Set --extractor or AUTOSLIDES_EXTRACTOR to the verified executable")


def extract(video, output, extractor=None):
    video = external(video)
    if not video.is_file():
        raise ValueError("--video must be a file")
    output = external(output)
    if video.is_relative_to(output):
        raise ValueError("Extraction output root must not contain its input video")
    binary = find_extractor(extractor)
    version = subprocess.run([str(binary), "--version"], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=20, check=True).stdout.strip()
    if not version:
        raise ValueError("Extractor did not report a version")
    spec = {"video": str(video), "video_sha256": digest(video), "extractor": str(binary),
            "extractor_sha256": digest(binary), "version": version, "options": EXTRACT_OPTIONS}
    run, record, reused = new_run(output, "extract", spec)
    if reused:
        return {"status": "complete", "run": str(run), "reused": True}
    command = [str(binary), "--video", str(video), "--output", str(run / "raw"), *EXTRACT_OPTIONS]
    record["command"] = command
    write_json(run / "run.json", record)
    child = None
    started = time.monotonic()
    try:
        with (run / "stdout.jsonl").open("w", encoding="utf-8") as out, (run / "stderr.log").open("w", encoding="utf-8") as err:
            child = subprocess.Popen(command, stdout=out, stderr=err)
            returncode = child.wait()
        if returncode:
            raise RuntimeError(f"Extractor exited {returncode}; inspect logs in {run}")
        timelines = list((run / "raw").rglob("timeline.json"))
        if len(timelines) != 1:
            raise ValueError("Expected exactly one extracted timeline")
        assets, events, _, _, _ = inventory(timelines[0].parent, "extractor")
        if not assets:
            raise ValueError("Extractor produced no usable images")
        finish(run, record, "complete", elapsed_s=round(time.monotonic()-started, 3),
               candidate_count=len(assets), event_count=len(events), material_directory=str(timelines[0].parent))
    except BaseException as error:
        if child is not None and child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        finish(run, record, "cancelled" if isinstance(error, KeyboardInterrupt) else "failed",
               elapsed_s=round(time.monotonic()-started, 3), error=str(error))
        raise
    return {"status": "complete", "run": str(run), "reused": False, "candidate_count": len(assets),
            "material_directory": str(timelines[0].parent)}


def inventory(folder, source):
    folder = Path(folder).resolve(strict=True)
    if not folder.is_dir():
        raise ValueError("Input must be a material directory")
    platform_index = folder / "slides/index.json"
    timeline = folder / "timeline.json"
    source = resolve_source(folder, source)
    assets, events, snapshots, warnings = {}, [], {}, []
    timed = False

    def add_asset(root, filename, when):
        file = source_file(root, filename)
        if file.suffix.lower() not in IMAGES:
            raise ValueError(f"Not an image: {filename}")
        relative = file.relative_to(folder).as_posix()
        if relative not in assets:
            assets[relative] = {"source_file": relative, "sha256": digest(file), "time_s": when}
        elif when is not None:
            previous = assets[relative]["time_s"]
            assets[relative]["time_s"] = when if previous is None else min(previous, when)
        return relative

    if source in {YANHEKIT_PLATFORM, YANHEKIT_VIDEO} and platform_index.is_file():
        raw = read_json(platform_index)
        if not isinstance(raw, list):
            raise ValueError("slides/index.json must be an array")
        snapshot_name = "platform-index.json" if source == YANHEKIT_PLATFORM else "yanhekit-video-index.json"
        snapshots[snapshot_name] = platform_index
        marker = folder / ".cache/slide-source.json"
        if marker.is_file():
            snapshots["slide-source.json"] = marker
        if not all(isinstance(row, dict) and isinstance(row.get("file"), str) for row in raw):
            raise ValueError("Platform index rows must name slide files")
        timed = all(row.get("time_s") is not None for row in raw)
        if not timed:
            warnings.append("Incomplete media times: preserve platform index order; no timed index fabricated")
        event_prefix = "platform" if source == YANHEKIT_PLATFORM else "video"
        for i, row in enumerate(raw):
            when = seconds(row["time_s"]) if row.get("time_s") is not None else None
            original = add_asset(folder / "slides", row["file"], when)
            events.append({"id": f"{event_prefix}-{i+1}", "time_s": when, "state": "canonical", "source_file": original})
    elif timeline.is_file():
        raw = read_json(timeline)
        if raw.get("version") != 1 or not isinstance(raw.get("events"), list) or not isinstance(raw.get("resolutions"), dict):
            raise ValueError("Unsupported timeline schema; expected version 1 events/resolutions")
        snapshots["timeline.json"] = timeline
        timed = True
        seen = set()
        for event in raw["events"]:
            key = event["id"]
            if key in seen:
                raise ValueError(f"Duplicate event ID: {key}")
            seen.add(key)
            when = seconds(event["changeAt"])
            seconds(event["confirmedAt"])
            resolution = raw["resolutions"].get(key)
            if not isinstance(resolution, dict) or resolution.get("state") not in {"canonical", "duplicate", "gap"}:
                raise ValueError(f"Unresolved or invalid event: {key}")
            state = resolution["state"]
            row = {"id": key, "time_s": when, "confirmed_at_s": event["confirmedAt"],
                   "state": state, "initial_file": event.get("initialFile"), "resolution": resolution}
            if state != "gap":
                name = resolution.get("file") if state == "canonical" else resolution.get("duplicateOf")
                row["source_file"] = add_asset(folder, name, when)
            else:
                row["source_file"] = None
            events.append(row)
    else:
        root = folder / "slides" if (folder / "slides").is_dir() else folder
        files = sorted((p for p in root.iterdir() if p.is_file() and p.suffix.lower() in IMAGES), key=lambda p: natural(p.name))
        if not files:
            raise ValueError("No images or usable timeline found")
        warnings.append("No media timeline: natural filename order only; no timestamp or timed yanhekit index fabricated")
        for file in files:
            add_asset(root, file.name, None)
    if (folder / "metadata.json").is_file():
        snapshots["metadata.json"] = folder / "metadata.json"
    if timed:
        events.sort(key=lambda event: event["time_s"])
        for i, event in enumerate(events):
            event["end_s"] = events[i+1]["time_s"] if i+1 < len(events) else None
        ordered = sorted(assets.values(), key=lambda row: (row["time_s"], natural(row["source_file"])))
    else:
        ordered = list(assets.values())
    return ordered, events, snapshots, warnings, timed


def prepare(folder, output, source="auto"):
    folder, output = external(folder), external(output)
    if output.is_relative_to(folder) or folder.is_relative_to(output):
        raise ValueError("Preparation input and output directories must be disjoint")
    assets, events, snapshots, warnings, timed = inventory(folder, source)
    if not assets:
        raise ValueError("Source contains no usable images")
    resolved_source = resolve_source(folder, source)
    spec = {"input": str(folder), "source": resolved_source, "requested_source": source, "assets": assets,
            "metadata": {name: digest(path) for name, path in snapshots.items()}}
    run, record, reused = new_run(output, "prepare", spec)
    if reused:
        return {"status": "complete", "workspace": str(run), "reused": True}
    try:
        (run / "slides").mkdir()
        (run / ".cache").mkdir()
        (run / "source").mkdir()
        mapping = {}
        for i, asset in enumerate(assets, 1):
            original = source_file(folder, asset["source_file"])
            asset["id"] = f"{i:05}"
            asset["file"] = f"{i:05}{original.suffix.lower()}"
            shutil.copyfile(original, run / "slides" / asset["file"])
            mapping[asset["source_file"]] = asset["id"]
        for event in events:
            event["asset_id"] = mapping.get(event.get("source_file"))
        for name, path in snapshots.items():
            shutil.copyfile(path, run / "source" / name)
        if timed:
            write_json(run / "slides/index.json", [{"file": a["file"], "time_s": a["time_s"]} for a in assets])
        write_json(run / "source-map.json", {"schema_version": 1, "source_directory": str(folder),
                   "source_type": resolved_source, "requested_source": source, "timed": timed,
                   "warnings": warnings, "assets": assets, "events": events,
                   "index_purpose": "sheet/similar only; use events for temporal lookup, preserving gaps and revisits"})
        finish(run, record, "complete", candidate_count=len(assets), event_count=len(events), warnings=warnings)
    except BaseException as error:
        finish(run, record, "cancelled" if isinstance(error, KeyboardInterrupt) else "failed", error=str(error))
        raise
    return {"status": "complete", "workspace": str(run), "reused": False, "candidate_count": len(assets), "warnings": warnings}


def validate_review(workspace, review_path, *, compact=False):
    workspace = external(workspace)
    source = read_json(workspace / "source-map.json")
    review = read_json(review_path)
    errors, unresolved = [], []
    assets = {a["file"]: a for a in source["assets"]}
    kept, removed, uncertain = review.get("kept", []), review.get("removed", []), review.get("uncertain", [])
    if not all(isinstance(v, list) for v in (kept, removed, uncertain)):
        raise ValueError("kept, removed and uncertain must be arrays")
    if not all(isinstance(v, str) for v in kept) or not all(isinstance(v, dict) for v in removed + uncertain):
        raise ValueError("kept contains filenames; removed/uncertain contain objects")
    names = kept + [r.get("file") for r in removed]
    for name, count in Counter(names).items():
        if count != 1:
            errors.append(f"Duplicate disposition: {name}")
    if set(names) != set(assets):
        errors.append(f"Coverage mismatch: missing={sorted(set(assets)-set(names))}, unknown={sorted(str(x) for x in set(names)-set(assets))}")
    kept_set = set(kept)
    if kept != [name for name in assets if name in kept_set]:
        errors.append("Kept frames must follow source-map order")
    if compact:
        if "visual_review" not in review:
            errors.append("Compact selection requires an independent visual_review")
        if not kept:
            errors.append("A compact deck must keep at least one page")
        questions = review.get("question_pages")
        if (not isinstance(questions, list) or any(not isinstance(n, str) or n not in kept_set for n in questions)
                or len(set(questions)) != len(questions)):
            errors.append("question_pages must list distinct kept clean question frames (or [])")
        owners = {r['file']: r.get('covered_by') for r in removed if r.get('kind') == 'covered' and r.get('file')}
        owners.update((n, n) for n in kept)
        # A group cannot jump over a different kept teaching state and then resume.
        seen, previous = set(), None
        for name in assets:
            owner = owners.get(name)
            if owner != previous and owner is not None:
                if owner in seen:
                    errors.append(f"Non-contiguous coverage of representative: {owner}")
                    break
                seen.add(owner)
            previous = owner
    for name, asset in assets.items():
        try:
            if digest(source_file(workspace / "slides", name)) != asset["sha256"]:
                errors.append(f"Changed staged image: {name}")
        except (ValueError, OSError) as error:
            errors.append(str(error))
    for row in removed:
        if not isinstance(row.get("reason"), str) or not row["reason"].strip():
            errors.append(f"Missing removal reason: {row.get('file')}")
        if row.get("kind") == "covered":
            if row.get("covered_by") not in kept or row.get("covered_by") == row.get("file"):
                errors.append(f"Invalid retained coverage target: {row.get('file')}")
        elif row.get("kind") != "non_slide":
            errors.append(f"Removal kind must be covered or non_slide: {row.get('file')}")
    if len({r.get("file") for r in uncertain}) != len(uncertain):
        errors.append("Duplicate uncertain entry")
    for row in uncertain:
        name = row.get("file")
        if name not in kept:
            errors.append(f"Uncertain image must remain kept: {name}")
        if not isinstance(row.get("reason"), str) or not row["reason"].strip() or not isinstance(row.get("evidence"), list) or not row["evidence"] or not all(isinstance(e, str) and e.strip() for e in row["evidence"]):
            errors.append(f"Uncertainty requires reason and inspected evidence: {name}")
        if row.get("resolution") != "retained_after_recheck" or not isinstance(row.get("recheck"), str) or not row["recheck"].strip():
            unresolved.append(name)
    # The visual reviewer owns the evidence; accept legacy records as well.
    delegated = "visual_review" in review
    main = review.get("visual_review" if delegated else "main_review", {})
    if not isinstance(main, dict):
        main = {}
    if delegated and (not isinstance(main.get("reviewer"), str) or not main["reviewer"].strip()):
        errors.append("Visual review must identify the actual reviewer")
    checks = main.get("checks", [])
    required = {"merges", "boundaries", "formulas"}
    if not isinstance(checks, list) or not required <= {c.get("kind") for c in checks if isinstance(c, dict) and c.get("evidence") and c.get("result")}:
        errors.append("Visual review must record merge, boundary and formula checks with evidence/results")
    coverage = main.get("source_coverage", {})
    if not isinstance(coverage, dict) or coverage.get("status") != "checked" or not coverage.get("evidence") or coverage.get("unresolved") != []:
        errors.append("Source coverage must be checked with evidence and no unresolved omissions")
    ready = not errors and not unresolved and main.get("status") == "complete"
    return {"valid": not errors, "ready": ready, "errors": errors, "unresolved": unresolved,
            "candidate_count": len(assets), "kept": len(kept), "removed": len(removed), "uncertain": len(uncertain),
            "note": "Structural validation only; visual correctness requires the recorded human/agent review"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    extraction = commands.add_parser("extract")
    extraction.add_argument("--video", required=True, type=Path)
    extraction.add_argument("--output", type=Path)
    extraction.add_argument("--extractor", type=Path)
    preparation = commands.add_parser("prepare")
    preparation.add_argument("--input", required=True, type=Path)
    preparation.add_argument("--output", type=Path)
    preparation.add_argument("--source", choices=["auto", "autoslides", "yanhekit", "yanhekit-platform", "yanhekit-video", "extractor"], default="auto")
    validation = commands.add_parser("validate-review")
    validation.add_argument("--workspace", required=True, type=Path)
    validation.add_argument("--review", required=True, type=Path)
    args = parser.parse_args()
    try:
        if args.command == "extract":
            result = extract(args.video, external_dir("autoslides_dir", args.output), args.extractor)
        elif args.command == "prepare":
            result = prepare(args.input, external_dir("slide_review_dir", args.output), args.source)
        else:
            result = validate_review(args.workspace, args.review)
        print(json.dumps(result, ensure_ascii=True, indent=2))
        return 0 if result.get("ready", True) else 2
    except KeyboardInterrupt:
        print(json.dumps({"status": "cancelled"}), file=sys.stderr)
        return 130
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as error:
        print(json.dumps({"status": "error", "message": str(error)}, ensure_ascii=True), file=sys.stderr)
        return 2


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())
