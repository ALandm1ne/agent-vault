# /// script
# requires-python = ">=3.11"
# dependencies = ["pypdf>=5", "PyMuPDF>=1.24", "Pillow>=11"]
# ///
"""Initialize reviewer-owned drafts and validate one complete review package."""
import argparse
import json
from pathlib import Path
import sys

from lecture_assets import read_json, write_json, validate_review
from review_dispatch import COMPACT_POLICY, REPORT_SCHEMA, valid_model_id, validate_manifest, validate_report


def load_manifest(path):
    m = read_json(path)
    validate_manifest(dict(m, manifest=str(Path(path).resolve())))
    output = Path(m["output_pdf"]).resolve().parent
    if Path(m["output_pdf"]).suffix.lower() != ".pdf":
        raise ValueError("Output must be a PDF file")
    for key in ("output_pdf", "review_json", "report"):
        target = Path(m[key]).resolve()
        if target.parent != output or str(target) not in {str(Path(p).resolve()) for p in m["write_scope"]}:
            raise ValueError(f"{key} is outside the declared output scope")
    if len({Path(m[k]).resolve() for k in ("output_pdf", "review_json", "report")}) != 3:
        raise ValueError("Output artifacts must have distinct paths")
    return m


def initialize(manifest_path: Path, requested_model: str, dispatch_id: str | None = None) -> dict:
    if not valid_model_id(requested_model):
        raise ValueError("Reviewer must be a full model ID")
    manifest = load_manifest(manifest_path)
    paths = [Path(manifest[k]) for k in ("review_json", "report")]
    if any(p.exists() for p in paths):
        raise ValueError("Draft outputs already exist; refusing to overwrite reviewer work")
    review = {"kept": [], "removed": [], "uncertain": [], "visual_review": {
        "reviewer": "", "status": "pending", "checks": [
            {"kind": k, "evidence": [], "result": ""} for k in ("merges", "boundaries", "formulas")],
        "source_coverage": {"status": "pending", "evidence": [], "unresolved": []}}}
    if manifest.get("page_selection") == COMPACT_POLICY:
        review["question_pages"] = None  # reviewer must explicitly mark the observed clean prompts, or []
    report = {"schema": REPORT_SCHEMA, "status": "blocked", "requested_model": requested_model,
        "effective_model": None, "candidate_count": manifest["candidate_image_count"],
        "kept_count": 0, "removed_count": 0, "pdf_pages": 0, "uncertain_pages": [],
        "blocking_findings": ["Review not yet performed"],
        "artifacts": {"pdf": manifest["output_pdf"], "review": manifest["review_json"]}}
    if dispatch_id:
        report.update(dispatch_id=dispatch_id, manifest=str(manifest_path.resolve()))
    for p, data in zip(paths, (review, report)):
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("x", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
    return {"status": "draft", "review": str(paths[0]), "report": str(paths[1])}


def compose(manifest_path: Path) -> dict:
    m = load_manifest(manifest_path)
    if m.get("page_selection") != COMPACT_POLICY:
        raise ValueError("compose requires a new compact review manifest")
    check = validate_review(m["workspace"], m["review_json"], compact=True)
    if not check["ready"]:
        raise ValueError(f"Review is not ready: {check}")
    sources = [Path(m["slides_dir"]) / n for n in read_json(m["review_json"])["kept"]]
    from compact_pdf import compose_pdf
    compose_pdf(Path(m["output_pdf"]), sources)
    return {"pdf": m["output_pdf"], "pages": len(sources)}


def compact_evidence(pages, review, assets):
    owners = {r["file"]: r["covered_by"] for r in review["removed"] if r["kind"] == "covered"}
    groups = {p["file"]: [] for p in pages}
    for name in assets:  # source order, not the reviewer's order of writing removal decisions
        owner = owners.get(name, name)
        if owner in groups:
            groups[owner].append(name)
    for p in pages:
        p["represented_files"] = groups[p["file"]]
    largest = max(pages, key=lambda p: len(p["represented_files"]))
    questions = set(review["question_pages"])
    return {"largest_merge_page": largest["pdf_page"] if len(largest["represented_files"]) > 1 else None,
            "clean_question_page": next((p["pdf_page"] for p in pages if p["file"] in questions), None)}


def check_dispatch(report, manifest_path, dispatch_request, receipt):
    if receipt and not dispatch_request:
        raise ValueError("--receipt requires --dispatch-request")
    if not dispatch_request:
        return
    request = read_json(dispatch_request)
    if not isinstance(request, dict):
        raise ValueError("Dispatch request must be an object")
    identity = request.get("dispatch_id")
    if not isinstance(identity, str) or not identity.strip() or request.get("paused") or request.get("status", "ready") != "ready":
        raise ValueError("Invalid or paused dispatch request")
    if not valid_model_id(request.get("requested_model")) or request["requested_model"] != report["requested_model"]:
        raise ValueError("Dispatch requested_model mismatch")
    if not request.get("manifest") or Path(request["manifest"]).resolve() != manifest_path.resolve():
        raise ValueError("Dispatch manifest mismatch")
    for record in [report] + ([read_json(receipt)] if receipt else []):
        if not isinstance(record, dict) or record.get("dispatch_id") != identity:
            raise ValueError("Report or receipt dispatch_id mismatch")
        if record.get("requested_model", request["requested_model"]) != request["requested_model"]:
            raise ValueError("Receipt requested_model mismatch")
        if Path(record.get("manifest", request["manifest"])).resolve() != manifest_path.resolve():
            raise ValueError("Receipt or report manifest mismatch")
        if record.get("effective_model", report["effective_model"]) != report["effective_model"]:
            raise ValueError("Receipt effective_model mismatch")
        if record.get("paused") or record.get("status") in {"error", "routing_mismatch", "blocked"}:
            raise ValueError("Review routing failed")


def size_warnings(size):
    return ["PDF is at least 50 MB. Consider splitting it into volumes."] if size >= 50_000_000 else []


def validate_package(manifest_path: Path, page_map: Path | None = None, archive_name: str | None = None,
                     dispatch_request: Path | None = None, receipt: Path | None = None) -> dict:
    m = load_manifest(manifest_path)
    report = read_json(m["report"])
    validate_report(report)
    check_dispatch(report, manifest_path, dispatch_request, receipt)
    if report["status"] != "pass":
        raise ValueError("Review report has not passed")
    for key, field in (("pdf", "output_pdf"), ("review", "review_json")):
        if Path(report["artifacts"][key]).resolve() != Path(m[field]).resolve():
            raise ValueError(f"Report {key} does not belong to this manifest")
    compact = m.get("page_selection") == COMPACT_POLICY
    check = validate_review(m["workspace"], m["review_json"], compact=compact)
    if not check["ready"]:
        raise ValueError(f"Review is not ready: {check}")
    pdf = Path(m["output_pdf"])
    name = archive_name or pdf.name
    if Path(name).name != name or '/' in name or '\\' in name or Path(name).suffix.lower() != '.pdf':
        raise ValueError("archive-name must be a PDF filename without directories")
    from pypdf import PdfReader
    count = len(PdfReader(pdf).pages)
    if not (count == check["kept"] == report["kept_count"] == report["pdf_pages"]):
        raise ValueError("PDF/kept/report page counts differ")
    if check["candidate_count"] != m["candidate_image_count"] or check["candidate_count"] != report["candidate_count"] or check["removed"] != report["removed_count"]:
        raise ValueError("Manifest/source/review disposition counts differ")
    assets = {a["file"]: a for a in read_json(m["source_map"])["assets"]}
    review = read_json(m["review_json"])
    kept = review["kept"]
    mapping = {"schema_version": 1, "pdf": name, "source_workspace": m["workspace"],
               "pages": [{**assets[image], "pdf_page": i, "pdf_file": name}
                         for i, image in enumerate(kept, 1)]}
    spot_checks = {}
    if compact:
        from compact_pdf import verify_pages
        verify_pages(pdf, [Path(m["slides_dir"]) / n for n in kept])
        spot_checks = compact_evidence(mapping["pages"], review, assets)
    if page_map is not None:
        target = page_map.resolve()
        reserved = [Path(m[k]).resolve() for k in ("output_pdf", "review_json", "report", "source_map", "timeline", "slides_index") if m.get(k) is not None]
        reserved.extend(p.resolve() for p in (dispatch_request, receipt) if p)
        if target.parent != pdf.resolve().parent or target in reserved or target == manifest_path.resolve():
            raise ValueError("Page map must be a separate JSON file alongside the output PDF")
        if target.suffix.lower() != ".json":
            raise ValueError("Page map must be JSON")
        if target.exists() and read_json(target) != mapping:
            raise ValueError("Existing page map differs; inspect it before replacing")
        if not target.exists():
            write_json(target, mapping)
    return {"ready": True, "candidates": check["candidate_count"], "pdf_pages": count, "spot_checks": spot_checks, "pdf_bytes": pdf.stat().st_size,
            "warnings": size_warnings(pdf.stat().st_size),
            "page_map": str(page_map.resolve()) if page_map else None,
            "note": "Structural package check; rendered readability and content findings require separate evidence"}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init")
    init.add_argument("--manifest", type=Path, required=True)
    init.add_argument("--requested-model", required=True)
    init.add_argument("--dispatch-id")
    make = sub.add_parser("compose", help="Build a PDF from the validated kept originals in order")
    make.add_argument("--manifest", type=Path, required=True)
    check = sub.add_parser("validate")
    check.add_argument("--manifest", type=Path, required=True)
    check.add_argument("--dispatch-request", type=Path)
    check.add_argument("--receipt", type=Path)
    check.add_argument("--page-map", type=Path)
    check.add_argument("--archive-name", help="Final PDF filename for all mapping references")
    a = p.parse_args()
    try:
        if a.command == "init":
            result = initialize(a.manifest, a.requested_model, a.dispatch_id)
        elif a.command == "compose":
            result = compose(a.manifest)
        else:
            result = validate_package(a.manifest, a.page_map, a.archive_name, a.dispatch_request, a.receipt)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({"status": "error", "message": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())
