# /// script
# requires-python = ">=3.11"
# dependencies = ["Pillow>=11"]
# ///
"""YanheKit visual-review manifest, routing and report contracts.

This module is deliberately independent of the YanheKit vendor submodule.  It
creates a small file contract for a Harness reviewer; the Harness adapter is
responsible for actually creating the child task.  A missing eligible child or
an effective-model mismatch is a hard routing failure and never falls back to
the parent model.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Callable, Iterable, Mapping
from uuid import uuid4

try:
    from lecture_assets import VAULT, external, local_config, read_json, write_json
except ImportError:  # pragma: no cover - supports direct package-style imports
    from .lecture_assets import VAULT, external, local_config, read_json, write_json


MANIFEST_SCHEMA = "yanhekit-slide-review-manifest/v1"
COMPACT_POLICY = "compact-builds/v1"
REPORT_SCHEMA = "yanhekit-slide-review-report/v1"
DISPATCH_SCHEMA = "yanhekit-slide-review-dispatch/v1"
CAPABILITIES = ("vision", "workspace-write")
SELECTION_POLICY = {
    "capabilities": list(CAPABILITIES),
    "strategy": "lowest-cost",  # Candidate ordering only. Selection requires user consent.
    "fallback": "fail-closed",
}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
FORBIDDEN_INPUT_SUFFIXES = {".mp4", ".mkv", ".avi", ".mov", ".log", ".jsonl"}
VAULT_CONFIG_REL = Path(".agents/vault-local.json")
BARE_MODEL_ALIASES = frozenset({
    "flash", "flash-lite", "flash_lite", "mini", "lite", "pro", "auto", "default", "inherit",
    "parent", "fast", "light", "small", "medium", "large", "nano", "standard", "latest",
})
SKILL = Path(__file__).resolve().parents[1]
TRUSTED_FILES = {"artifact_helper": SKILL / "scripts/review_artifacts.py",
                 "review_instructions": SKILL / "references/review.md"}


def valid_model_id(value: Any) -> bool:
    return (isinstance(value, str) and bool(value.strip()) and not re.search(r"\s", value.strip())
            and value.strip().casefold() not in BARE_MODEL_ALIASES)


class RoutingMismatch(RuntimeError):
    """The requested routing contract cannot be satisfied."""


def _stamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def _absolute(path: str | os.PathLike[str]) -> Path:
    return Path(path).expanduser().resolve()


def _require_file(path: Path, label: str) -> Path:
    if not path.is_file():
        raise ValueError(f"Missing {label}: {path}")
    return path


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _discover_contact_sheets(workspace: Path) -> list[Path]:
    cache = workspace / ".cache"
    if not cache.is_dir():
        return []
    paths = [
        path
        for path in cache.iterdir()
        if path.is_file()
        and path.suffix.lower() in IMAGE_SUFFIXES
        and (path.stem.casefold().startswith("sheet") or "contact" in path.stem.casefold())
    ]
    return sorted(paths, key=lambda path: path.name.casefold())


def _discover_similar_groups(workspace: Path) -> Path | None:
    candidates = (
        workspace / ".cache/similar.json",
        workspace / ".cache/similar.txt",
        workspace / ".cache/similar-groups.txt",
        workspace / ".cache/similar-groups.json",
        workspace / "similar.json",
        workspace / "similar.txt",
    )
    return next((path for path in candidates if path.is_file()), None)


def _resolve_optional_path(value: str | os.PathLike[str] | None, workspace: Path, label: str) -> Path | None:
    if value is None:
        return None
    path = _absolute(value)
    if not _inside(path, workspace):
        raise ValueError(f"{label} must be inside the review workspace: {path}")
    return _require_file(path, label)


def source_candidates(source: Mapping[str, Any]) -> list[str]:
    """Staged filenames in the immutable source-map order, timed or not."""
    rows = source.get("assets")
    if not isinstance(rows, list) or not rows:
        raise ValueError("source-map assets must be a nonempty ordered array")
    names = [row.get("file") if isinstance(row, dict) else None for row in rows]
    if any(not isinstance(name, str) or not name for name in names) or len(set(names)) != len(names):
        raise ValueError("source-map assets must list distinct image filenames")
    return names


def ordered_contact_sheets(workspace: Path, slides: Path, names: list[str]) -> list[str]:
    """Navigation aid when there is no timed sheet: label every cell with its staged filename."""
    from PIL import Image, ImageDraw

    cache = (workspace / ".cache").resolve()
    if not _inside(cache, workspace):
        raise ValueError("Contact-sheet output must stay inside the prepared workspace")
    cache.mkdir(exist_ok=True)
    paths = []
    for start in range(0, len(names), 4):
        batch = names[start:start+4]
        w, h, label = 720, 405, 32
        sheet = Image.new("RGB", (2*w, ((len(batch)+1)//2)*(h+label)), "#eeeeee")
        draw = ImageDraw.Draw(sheet)
        for j, name in enumerate(batch):
            x, y = (j % 2)*w, (j // 2)*(h+label)
            with Image.open(slides / name) as im:
                im.thumbnail((w, h), Image.Resampling.LANCZOS)
                sheet.paste(im.convert("RGB"), (x+(w-im.width)//2, y+label))
            draw.text((x+8, y+2), name, fill="black", font_size=23)
        path = cache / f"ordered-contact-{start+1:05}-{start+len(batch):05}.jpg"
        sheet.save(path, quality=93)
        paths.append(str(path))
    return paths


def build_manifest(
    workspace: str | os.PathLike[str],
    *,
    lecture: str | None = None,
    course: str | None = None,
    output_pdf: str | os.PathLike[str] | None = None,
    contact_sheets: Iterable[str | os.PathLike[str]] | None = None,
    similar_groups: str | os.PathLike[str] | None = None,
    manifest_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Build and write a compact manifest for one prepared lecture."""
    workspace = external(workspace)
    if not workspace.is_dir():
        raise ValueError(f"Review workspace is not a directory: {workspace}")

    slides_dir = workspace / "slides"
    slides_index = slides_dir / "index.json"
    source_map = _require_file(workspace / "source-map.json", "source-map.json")
    source = read_json(source_map)
    image_names = source_candidates(source)
    timeline = workspace / "source/timeline.json"

    sheets = [
        _resolve_optional_path(path, workspace, "contact sheet")
        for path in (contact_sheets if contact_sheets is not None else _discover_contact_sheets(workspace))
    ]
    sheets = [path for path in sheets if path is not None]
    similar = _resolve_optional_path(
        similar_groups if similar_groups is not None else _discover_similar_groups(workspace),
        workspace,
        "similar groups",
    )

    inferred_lecture = None
    if isinstance(source, dict):
        source_directory = source.get("source_directory")
        if isinstance(source_directory, str) and source_directory:
            inferred_lecture = Path(source_directory).name
    lecture = lecture or inferred_lecture or workspace.name
    if not isinstance(lecture, str) or not lecture.strip():
        raise ValueError("lecture must be a nonempty string")

    output = _absolute(output_pdf) if output_pdf else workspace / "output/课件.pdf"
    if not _inside(output, workspace):
        raise ValueError(f"output_pdf must be inside the review workspace: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    review_json = output.parent / "review.json"
    report = output.parent / "review-report.v1.json"
    manifest = _absolute(manifest_path) if manifest_path else workspace / "review-manifest.v1.json"
    if not _inside(manifest, workspace):
        raise ValueError(f"manifest_path must be inside the review workspace: {manifest}")

    result: dict[str, Any] = {
        "schema": MANIFEST_SCHEMA,
        "lecture": lecture,
        "workspace": str(workspace),
        "slides_dir": str(slides_dir),
        "slides_index": str(slides_index) if slides_index.is_file() else None,
        "contact_sheets": [str(path) for path in sheets],
        "similar_groups": str(similar) if similar else None,
        "source_map": str(source_map),
        "timeline": str(timeline) if timeline.is_file() else None,
        "page_selection": COMPACT_POLICY,
        "output_pdf": str(output),
        "review_json": str(review_json),
        "report": str(report),
        **{key: str(file) for key, file in TRUSTED_FILES.items()},
        "write_scope": [str(output), str(review_json), str(report)],
        "candidate_image_count": len(image_names),
        "selection_policy": dict(SELECTION_POLICY),
        "created_at": _stamp(),
    }
    if course is not None:
        if not isinstance(course, str) or not course.strip():
            raise ValueError("course must be a nonempty string when provided")
        result["course"] = course
    validate_manifest(dict(result, manifest=str(manifest)), require_inputs=True)
    if manifest.exists():
        existing = read_json(manifest)
        # An identical retry is fine. Never change the policy or paths of an old review in place.
        result["created_at"] = existing.get("created_at")
        if result != existing:
            raise ValueError("Existing manifest differs; use a fresh manifest and output directory")
    else:
        if any(Path(result[k]).exists() for k in ("review_json", "report", "output_pdf")):
            raise ValueError("Review outputs already exist; choose a fresh output directory")
        if not result["contact_sheets"] and contact_sheets is None:
            result["contact_sheets"] = ordered_contact_sheets(workspace, slides_dir, image_names)
        write_json(manifest, result)
    result["manifest"] = str(manifest)
    return result


def validate_manifest(manifest: Mapping[str, Any], *, require_inputs: bool = True) -> dict[str, Any]:
    """Validate the v1 manifest without reading image bytes into the parent."""
    required = {
        "schema", "lecture", "workspace", "slides_dir", "slides_index", "contact_sheets",
        "similar_groups", "source_map", "timeline", "output_pdf", "write_scope", "selection_policy",
    }
    missing = sorted(required - set(manifest))
    if missing:
        raise ValueError(f"Manifest missing fields: {', '.join(missing)}")
    if manifest["schema"] != MANIFEST_SCHEMA:
        raise ValueError(f"Unsupported manifest schema: {manifest['schema']!r}")
    if not isinstance(manifest["lecture"], str) or not manifest["lecture"].strip():
        raise ValueError("Manifest lecture must be a nonempty string")
    workspace = _absolute(manifest["workspace"])
    if not workspace.is_dir():
        raise ValueError(f"Manifest workspace is not a directory: {workspace}")
    if not isinstance(manifest["contact_sheets"], list):
        raise ValueError("Manifest contact_sheets must be an array")
    if not isinstance(manifest["write_scope"], list) or not manifest["write_scope"]:
        raise ValueError("Manifest write_scope must be a nonempty array")
    policy = manifest["selection_policy"]
    if policy != SELECTION_POLICY:
        raise ValueError(f"Manifest selection_policy must be {SELECTION_POLICY!r}")

    if manifest.get("page_selection") == COMPACT_POLICY:
        external(workspace)
        for key, expected in TRUSTED_FILES.items():
            if not manifest.get(key) or _absolute(manifest[key]) != expected or not expected.is_file():
                raise ValueError(f"Untrusted manifest {key}")
        fields = ("output_pdf", "review_json", "report")
        if not all(manifest.get(key) for key in fields):
            raise ValueError("Missing compact output paths")
        outputs = {_absolute(manifest[key]) for key in fields}
        scope = [_absolute(value) for value in manifest["write_scope"]]
        if len(outputs) != 3 or len(scope) != 3 or outputs != set(scope):
            raise ValueError("Compact write_scope must contain exactly the three distinct outputs")
        inputs = {_absolute(manifest[k]) for k in ("manifest", "source_map", "slides_index", "timeline",
                                                    "similar_groups", "slides_dir") if manifest.get(k)}
        inputs.update(_absolute(item) for item in manifest["contact_sheets"])
        if outputs & inputs or any(p.name.casefold() in {"source-map.json", "manifest.json", "page-map.json"}
                                   for p in outputs):
            raise ValueError("Compact outputs conflict with protected inputs")
        for key, suffix in zip(fields, (".pdf", ".json", ".json")):
            output = _absolute(manifest[key])
            if output.suffix.lower() != suffix or output.parent != _absolute(manifest["output_pdf"]).parent:
                raise ValueError(f"Invalid compact output location: {key}")
    if manifest.get("page_selection") not in (None, COMPACT_POLICY):
        raise ValueError("Unknown page_selection policy")
    path_fields = ("slides_dir", "slides_index", "source_map", "timeline", "output_pdf")
    for field in path_fields:
        if field in {"slides_index", "timeline"} and manifest[field] is None:
            continue
        path = _absolute(manifest[field])
        if not _inside(path, workspace):
            raise ValueError(f"Manifest {field} must be inside workspace: {path}")
        if require_inputs and field in {"slides_dir", "slides_index", "source_map", "timeline"}:
            if field == "slides_dir":
                if not path.is_dir():
                    raise ValueError(f"Manifest slides_dir is not a directory: {path}")
            else:
                _require_file(path, field)
    if manifest.get("similar_groups") is not None:
        path = _absolute(manifest["similar_groups"])
        if not _inside(path, workspace):
            raise ValueError(f"Manifest similar_groups must be inside workspace: {path}")
        if require_inputs:
            _require_file(path, "similar groups")
    for value in manifest["contact_sheets"]:
        path = _absolute(value)
        if not _inside(path, workspace) or (require_inputs and not path.is_file()):
            raise ValueError(f"Invalid contact sheet path: {path}")
    for value in manifest["write_scope"]:
        path = _absolute(value)
        if not _inside(path, workspace):
            raise ValueError(f"Manifest write_scope escapes workspace: {path}")
        if path.suffix.lower() in FORBIDDEN_INPUT_SUFFIXES:
            raise ValueError(f"Manifest write_scope contains forbidden media/log path: {path}")

    if require_inputs:
        source = read_json(manifest["source_map"])
        names = source_candidates(source)
        slides = _absolute(manifest["slides_dir"])
        for name in names:
            image = (slides / name).resolve()
            if not _inside(image, slides) or image.suffix.lower() not in IMAGE_SUFFIXES:
                raise ValueError(f"Invalid image in source-map: {name}")
            _require_file(image, f"slide image {name}")
        if manifest["slides_index"] is not None:
            if source.get("timed") is False and manifest.get("page_selection") == COMPACT_POLICY:
                raise ValueError("Ordered-only source cannot advertise a timed slides index")
            index = read_json(manifest["slides_index"])
            if not isinstance(index, list) or [r.get("file") if isinstance(r, dict) else None for r in index] != names:
                raise ValueError("Timed slides index differs from source-map order")
        if source.get("timed") and source.get("source_type") in {"autoslides", "extractor"} and not manifest["timeline"]:
            raise ValueError("Missing declared native timeline")
        if type(manifest.get("candidate_image_count")) is not int or manifest["candidate_image_count"] != len(names):
            raise ValueError("Manifest candidate count differs from source-map")
    return {"valid": True, "schema": MANIFEST_SCHEMA}


def _model_settings(vault: Path) -> tuple[str | None, list[str]]:
    models = local_config(vault).get("models", {})
    saved = models.get("visual_reviewer")
    snapshot = models.get("known_models_snapshot", [])
    if saved is not None and not isinstance(saved, str):
        raise ValueError("Invalid models.visual_reviewer")
    if not isinstance(snapshot, list) or any(not isinstance(v, str) or not v.strip() for v in snapshot):
        raise ValueError("Invalid models.known_models_snapshot")
    return (saved.strip() if saved else None), sorted({v.strip() for v in snapshot})


def load_configured_reviewer_model(vault_root: Path = VAULT) -> str | None:
    return _model_settings(vault_root)[0]


def _cost(candidate: Mapping[str, Any]) -> tuple[float, str]:
    value = candidate.get("cost_rank", candidate.get("cost"))
    if isinstance(value, bool):
        value = None
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        numeric = float("inf")
    return numeric, str(candidate.get("model", ""))


def select_reviewer(
    catalog: Iterable[Mapping[str, Any]] | None = None,
    *,
    configured_model: str | None = None,
    vault_root: Path | None = None,
) -> dict[str, Any]:
    """Only a one-run choice or a still-current user default may route a review."""
    saved, previous = _model_settings(vault_root or VAULT)
    explicit = configured_model.strip() if configured_model else None
    chosen = explicit or saved
    eligible, rejected, available = [], [], set()
    for entry in catalog or ():
        if not isinstance(entry, Mapping):
            raise ValueError("Catalog entries must be objects")
        raw = entry.get("model")
        model = raw.strip() if isinstance(raw, str) else ""
        if not valid_model_id(model):
            reason = "bare_alias" if model else "missing_model"
        elif entry.get("available", True) is not True:
            reason = "unavailable"
        else:
            available.add(model)
            if entry.get("role") == "parent":
                reason = "parent_model_excluded"
            elif not set(CAPABILITIES).issubset(entry.get("capabilities", [])):
                reason = "missing_required_capability"
            else:
                eligible.append(dict(entry, model=model))
                continue
        rejected.append({"model": model, "reason": reason})

    eligible.sort(key=_cost)
    candidates = list(dict.fromkeys(e["model"] for e in eligible))
    result = {
        "candidate_models": candidates, "candidate_count": len(candidates), "saved_model": saved,
        "known_models_snapshot": previous, "available_models": sorted(available),
        "snapshot_diff": {"added": sorted(available - set(previous)), "removed": sorted(set(previous) - available)},
        "capabilities": list(CAPABILITIES), "rejected": rejected, "requested_model": None, "effective_model": None,
    }

    def pause(status, reason):
        return dict(result, status=status, paused=True, reason=reason)

    if chosen and not valid_model_id(chosen):
        return pause("routing_mismatch", "Choose a full model ID, never a bare alias")
    if not explicit:
        if not saved:
            return pause("needs_model_selection", "Choose a visual reviewer with vision and workspace-write")
        if previous != sorted(available) or saved not in candidates:
            return pause("model_list_changed", "Refresh the catalog and confirm the visual reviewer")
    if catalog is not None and chosen not in candidates:
        return pause("routing_mismatch", "Requested model unavailable or missing required capabilities")
    backend = next((e.get("backend", "agent") for e in eligible if e["model"] == chosen), "agent")
    return dict(result, status="selected", mode="configured", requested_model=chosen, backend=backend)


def save_model(model: str, catalog, vault_root: Path = VAULT) -> dict:
    if not model or not model.strip() or catalog is None:
        raise ValueError("A full model ID and current catalog are required")
    result = select_reviewer(catalog, configured_model=model, vault_root=vault_root)
    if result["status"] != "selected":
        return result
    config = local_config(vault_root)
    config.setdefault("models", {}).update(visual_reviewer=result["requested_model"],
                                            known_models_snapshot=result["available_models"])
    path = vault_root / VAULT_CONFIG_REL
    if not path.resolve().is_relative_to(vault_root.resolve()):
        raise ValueError("Local configuration escapes the vault")
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, config)
    return {"status": "saved", **config["models"]}


def reviewer_prompt(manifest_path: str | os.PathLike[str]) -> str:
    manifest_path = str(_absolute(manifest_path))
    return f"""You are the designated YanheKit visual reviewer.

Routing contract:
- The dispatcher selected the user-selected non-parent reviewer with capabilities vision and workspace-write.
- Verify the effective model from Harness runtime metadata (or ask the dispatcher for that evidence). A ready request has no effective_model yet; a generic assistant name is not a model ID. On a verified mismatch, stop and report routing_mismatch; do not attest an unknown identity.
- Never ask the parent agent to perform the full visual review and never silently use the parent model.

Input boundary:
- Read only the JSON manifest at {manifest_path}.
- Read its review_instructions for the output contract and use its artifact_helper for draft creation and package validation.
- Read only the contact sheets, similarity groups, selected slide images, source-map and timeline named by that manifest.
- Do not read unrelated lectures, the full parent conversation, videos, raw extractor logs, or the entire image directory outside the manifest contract.

Tasks:
1. Initialize missing drafts with artifact_helper init; never overwrite existing reviewer work. Inspect consecutive candidates in source-map order, including across contact-sheet boundaries. Similarity hits/footer numbers are hints, not deletion rules. Compare original images before merging. Use exact staged filenames, not grid positions. At each proposed group boundary reopen the representative, the trailing candidate and the next original by filename; check footers and small added text before declaring them covered. When there is no timed index/timeline, use source-map assets in order, without invented timestamps.
2. Within one uninterrupted build-up keep the clearest complete frame (usually the last, unless obscured/blurred). Record each omission as covered_by a direct kept frame, with the actual content covered. Keep a genuinely answerable, clean question page BEFORE the complete solution; list its kept filename in question_pages. Do not manufacture a question from a solution heading. Retain disappearing annotations, corrections, changes of arrows/circuit states, and brief assignment, attendance or quiz notices. Do not merge separate teaching segments/revisits. When unsure, retain; there is no target count.
3. Fill review.json with actual evidence, then use artifact_helper compose --manifest to generate the PDF in kept order. Fill review-report.v1.json; do not declare pass until the review and PDF exist.
4. Run artifact_helper validate --manifest on the finished package, fix reported errors within scope, and return its compact result with the report path and blocking findings. Do not return full tool logs or image contents to the parent.

The report must use schema {REPORT_SCHEMA}, record requested_model and effective_model, and set status to routing_mismatch whenever those identifiers differ.
"""


def create_dispatch_request(
    manifest: Mapping[str, Any],
    catalog: Iterable[Mapping[str, Any]] | None = None,
    *,
    configured_model: str | None = None,
    parent_thread_id: str | None = None,
    dispatch_id: str | None = None,
) -> dict[str, Any]:
    validate_manifest(manifest, require_inputs=True)
    if manifest.get("page_selection") != COMPACT_POLICY:
        raise ValueError("New dispatch requires a compact manifest; leave legacy outputs intact")
    manifest_reference = manifest.get("manifest")
    if not isinstance(manifest_reference, str) or not manifest_reference.strip():
        raise ValueError("Dispatch requests require the manifest JSON path")
    if not _absolute(manifest_reference).is_relative_to(_absolute(manifest["workspace"])):
        raise ValueError("Manifest must be inside the review workspace")
    route = select_reviewer(catalog, configured_model=configured_model)
    dispatch_id = dispatch_id or uuid4().hex
    request: dict[str, Any] = {
        "schema": DISPATCH_SCHEMA,
        "dispatch_id": dispatch_id,
        "parent_thread_id": parent_thread_id,
        "reviewer_thread_id": None,
        "requested_model": route.get("requested_model"),
        "effective_model": None,
        "capabilities": list(CAPABILITIES),
        "fork_turns": "none",
        "selection": dict(SELECTION_POLICY),
        "manifest": manifest_reference,
        "write_scope": list(manifest["write_scope"]),
        "prompt": reviewer_prompt(manifest_reference) + f"Use init --dispatch-id {dispatch_id} and retain this ID in the report.\n",
        "candidate_image_count": manifest["candidate_image_count"],
        "status": route["status"] if route["status"] != "selected" else "ready",
        "routing": route,
    }
    if route.get("paused"):
        request["reason"] = route["reason"]
        request["paused"] = True
    return request


def _token_value(response: Mapping[str, Any], key: str) -> int | None:
    value = response.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{key} must be a nonnegative integer or null")
    return value


def dispatch_reviewer(
    request: Mapping[str, Any],
    invoke: Callable[[Mapping[str, Any]], Mapping[str, Any]],
    *,
    log_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Invoke an injected Harness adapter and enforce effective-model identity."""
    if request.get("status") != "ready" or request.get("paused") or not valid_model_id(request.get("requested_model")):
        result = dict(request, status="routing_mismatch", effective_model=None, paused=True)
        if log_path is not None:
            append_dispatch_log(log_path, result)
        return result
    response = dict(invoke(request))
    requested = request.get("requested_model")
    effective = response.get("effective_model")
    status = response.get("status", "submitted")
    if effective != requested:
        status = "routing_mismatch"
    result = dict(request)
    result.update(
        {
            "reviewer_thread_id": response.get("reviewer_thread_id"),
            "effective_model": effective,
            "fresh_input_tokens": _token_value(response, "fresh_input_tokens"),
            "cached_input_tokens": _token_value(response, "cached_input_tokens"),
            "output_tokens": _token_value(response, "output_tokens"),
            "status": status,
        }
    )
    if status == "routing_mismatch":
        result["paused"] = True
        result["reason"] = "effective_model does not satisfy requested reviewer route"
    if log_path is not None:
        append_dispatch_log(log_path, result)
    return result


def dispatch_log_record(request: Mapping[str, Any]) -> dict[str, Any]:
    fields = (
        "dispatch_id", "manifest", "parent_thread_id", "reviewer_thread_id", "requested_model",
        "effective_model", "candidate_image_count", "fresh_input_tokens",
        "cached_input_tokens", "output_tokens", "fork_turns", "status",
    )
    return {"schema": DISPATCH_SCHEMA, "recorded_at": _stamp(), **{key: request.get(key) for key in fields}}


def append_dispatch_log(path: str | os.PathLike[str], request: Mapping[str, Any]) -> dict[str, Any]:
    path = external(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = dispatch_log_record(request)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def validate_report(report: Mapping[str, Any], *, require_artifacts: bool = True) -> dict[str, Any]:
    required = {
        "schema", "status", "requested_model", "effective_model", "candidate_count",
        "kept_count", "removed_count", "pdf_pages", "uncertain_pages", "blocking_findings", "artifacts",
    }
    missing = sorted(required - set(report))
    if missing:
        raise ValueError(f"Report missing fields: {', '.join(missing)}")
    if report["schema"] != REPORT_SCHEMA:
        raise ValueError(f"Unsupported report schema: {report['schema']!r}")
    allowed = {"pass", "blocked", "routing_mismatch", "error"}
    if report["status"] not in allowed:
        raise ValueError(f"Unsupported report status: {report['status']!r}")
    for key in ("requested_model", "effective_model"):
        value = report[key]
        if report["status"] == "routing_mismatch" and value is None:
            continue
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Report {key} must be a nonempty string or null for routing_mismatch")
    for key in ("candidate_count", "kept_count", "removed_count", "pdf_pages"):
        value = report[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"Report {key} must be a nonnegative integer")
    if report["status"] != "routing_mismatch" and report["kept_count"] + report["removed_count"] != report["candidate_count"]:
        raise ValueError("Report disposition counts do not cover candidate_count")
    if not isinstance(report["uncertain_pages"], list) or not isinstance(report["blocking_findings"], list):
        raise ValueError("Report uncertain_pages and blocking_findings must be arrays")
    artifacts = report["artifacts"]
    if not isinstance(artifacts, Mapping) or not isinstance(artifacts.get("pdf"), str) or not isinstance(artifacts.get("review"), str):
        raise ValueError("Report artifacts must contain pdf and review paths")
    if report["status"] == "pass":
        if not valid_model_id(report["requested_model"]):
            raise ValueError("A passing report requires a full model ID")
        if report["requested_model"] != report["effective_model"]:
            raise ValueError("A passing report cannot contain a routing mismatch")
        if report["blocking_findings"]:
            raise ValueError("A passing report cannot contain blocking_findings")
        if require_artifacts:
            for key in ("pdf", "review"):
                _require_file(_absolute(artifacts[key]), f"report artifact {key}")
    if (
        report["status"] == "routing_mismatch"
        and report["requested_model"] == report["effective_model"]
        and report["requested_model"] is not None
    ):
        raise ValueError("routing_mismatch requires different requested/effective models")
    return {
        "valid": True,
        "schema": REPORT_SCHEMA,
        "status": report["status"],
        "requested_model": report["requested_model"],
        "effective_model": report["effective_model"],
        **{key: report[key] for key in ("candidate_count", "kept_count", "removed_count", "pdf_pages")},
        "uncertain_page_count": len(report["uncertain_pages"]),
        "blocking_finding_count": len(report["blocking_findings"]),
    }


def save_request(path: Path, request: dict, manifest: Mapping, *, overwrite=False) -> None:
    if request.get("status") != "ready" or request.get("paused"):
        raise ValueError("Cannot save a paused or failed request")
    workspace = external(manifest["workspace"])
    target = _absolute(path)
    if (not target.is_relative_to(workspace) or target.suffix.casefold() != ".json"
            or path.suffix.casefold() != ".json" or path.is_symlink() or ":" in target.name):
        raise ValueError("Request output must be a JSON file inside the workspace")
    protected = {"manifest.json", "source-map.json", "review.json", "report.md", "page-map.json"}
    reserved = {_absolute(manifest[k]) for k in ("manifest", "slides_dir", "slides_index", "similar_groups",
                                                 "source_map", "timeline", "output_pdf", "review_json", "report",
                                                 "artifact_helper", "review_instructions") if manifest.get(k)}
    reserved.update(_absolute(x) for x in manifest["contact_sheets"] + manifest["write_scope"])
    if target.name.casefold() in protected or target in reserved:
        raise ValueError("Request output conflicts with a protected path")
    if target.exists() and not overwrite:
        existing = read_json(target)
        if existing == request:
            return
        # Reuse a prior CLI-generated UUID only for an otherwise identical retry.
        prior = existing.get("dispatch_id") if isinstance(existing, dict) else None
        if isinstance(prior, str) and re.fullmatch("[a-f0-9]{32}", prior):
            prompt = request["prompt"].replace(request["dispatch_id"], prior)
            if existing == dict(request, dispatch_id=prior, prompt=prompt):
                request.update(existing)
                return
        raise ValueError("Existing request differs. Use --overwrite to replace it")
    target.parent.mkdir(parents=True, exist_ok=True)
    if overwrite:
        write_json(target, request)
    else:
        with target.open("x", encoding="utf-8") as stream:
            json.dump(request, stream, indent=2, ensure_ascii=False)
            stream.write("\n")


def _load_catalog(path: Path) -> list[dict[str, Any]]:
    value = read_json(path)
    if not isinstance(value, list):
        raise ValueError("Catalog must be an array")
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    manifest_parser = commands.add_parser("manifest")
    manifest_parser.add_argument("--workspace", required=True, type=Path)
    manifest_parser.add_argument("--lecture")
    manifest_parser.add_argument("--course")
    manifest_parser.add_argument("--output-pdf", type=Path)
    manifest_parser.add_argument("--contact-sheet", action="append", type=Path, default=None)
    manifest_parser.add_argument("--similar-groups", type=Path)
    manifest_parser.add_argument("--manifest", type=Path)

    route_parser = commands.add_parser("route")
    route_parser.add_argument("--catalog", type=Path, default=None)
    route_parser.add_argument("--model", default=None)

    save = commands.add_parser("save-model")
    save.add_argument("--catalog", required=True, type=Path)
    save.add_argument("--model", required=True)

    request_parser = commands.add_parser("dispatch-request")
    request_parser.add_argument("--manifest", required=True, type=Path)
    request_parser.add_argument("--catalog", type=Path, default=None)
    request_parser.add_argument("--model", default=None)
    request_parser.add_argument("--parent-thread-id")
    request_parser.add_argument("--output", required=True, type=Path)
    request_parser.add_argument("--overwrite", action="store_true")
    request_parser.add_argument("--full-output", action="store_true", help="Also print the full request; only ready requests are saved")

    report_parser = commands.add_parser("validate-report")
    report_parser.add_argument("--report", required=True, type=Path)
    report_parser.add_argument("--no-artifact-check", action="store_true")

    args = parser.parse_args()
    try:
        if args.command == "manifest":
            result = build_manifest(
                args.workspace,
                lecture=args.lecture,
                course=args.course,
                output_pdf=args.output_pdf,
                contact_sheets=args.contact_sheet,
                similar_groups=args.similar_groups,
                manifest_path=args.manifest,
            )
        elif args.command == "save-model":
            result = save_model(args.model, _load_catalog(args.catalog))
        elif args.command == "route":
            catalog_data = _load_catalog(args.catalog) if args.catalog else None
            result = select_reviewer(catalog_data, configured_model=args.model)
        elif args.command == "dispatch-request":
            manifest = read_json(args.manifest)
            if not isinstance(manifest, dict):
                raise ValueError("Manifest must be an object")
            manifest["manifest"] = str(_absolute(args.manifest))
            catalog_data = _load_catalog(args.catalog) if args.catalog else None
            result = create_dispatch_request(
                manifest,
                catalog_data,
                configured_model=args.model,
                parent_thread_id=args.parent_thread_id,
            )
            if result["status"] == "ready":
                if args.catalog and _absolute(args.catalog) == _absolute(args.output):
                    raise ValueError("Cannot overwrite the model catalog")
                save_request(args.output, result, manifest, overwrite=args.overwrite)
            if result.get("paused"):
                result = result["routing"]
            elif not args.full_output:
                result = {
                    "request": str(_absolute(args.output)),
                    **{key: result[key] for key in (
                        "status", "dispatch_id", "requested_model", "fork_turns", "manifest", "candidate_image_count",
                    )},
                    **({"reason": result["reason"]} if "reason" in result else {}),
                    **({"paused": result["paused"]} if "paused" in result else {}),
                }
        else:
            result = validate_report(read_json(args.report), require_artifacts=not args.no_artifact_check)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 2 if result.get("paused") or result.get("status") in {"routing_mismatch", "error"} else 0
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
        print(json.dumps({"status": "error", "message": str(error)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 2


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())
