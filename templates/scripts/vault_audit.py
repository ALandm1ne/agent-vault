"""Read-only vault inventory. Run from any directory; writes JSON only to stdout.

Historical session bodies and archived drafts are counted but not link-repaired.
External URLs, code examples and frontmatter author links are not local links.
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import html
import json
import os
from pathlib import Path
import sys
import re
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[2]
EXCLUDED = {".git", ".obsidian", ".claude", ".claudian", ".agents", "Extracted",
            "node_modules", "__pycache__"}
IMAGES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}
RESOURCES = IMAGES | {".pdf", ".ppt", ".pptx", ".doc", ".docx", ".xls", ".xlsx", ".csv", ".zip", ".html", ".htm"}
AUDIT_SCHEMA_VERSION = 2


def inventory(root):
    files, directories = [], []
    for current, children, names in os.walk(root):
        children[:] = sorted(x for x in children if x not in EXCLUDED and not x.startswith(".tmp"))
        directories.append(Path(current))
        files.extend(Path(current) / x for x in sorted(names) if x not in {"desktop.ini", ".gitkeep"})
    return files, directories


def active_text(path, text, *, preserve_markup=False):
    """Exclude historical/examples text; keep source markup only for declarations."""
    if path.name.startswith("(Session)"):
        # Exported history is immutable; only the appended navigation is current.
        text = text.split("\n## 关联\n", 1)[1] if "\n## 关联\n" in text else ""
    if any(x in path.parts for x in ("Archive", "_archive", "_drafts")):
        return ""
    text = re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.S)
    lines, fence, length = [], None, 0
    for line in text.splitlines():
        match = re.match(r"^\s{0,3}(`{3,}|~{3,})", line)
        if match:
            marker = match[1]
            if fence is None:
                fence, length = marker[0], len(marker)
            elif marker[0] == fence and len(marker) >= length:
                fence = None
            continue
        if fence is None:
            lines.append(line if preserve_markup else re.sub(r"(`+).*?\1", "", line))
        else:
            lines.append("")
    body = "\n".join(lines)
    # HTML comments do not create visible navigation links. Declaration parsing
    # needs their original source, including any adjacent inline-code text.
    return body if preserve_markup else re.sub(r"<!--.*?(?:-->|\Z)", "", body, flags=re.S)


def links(text):
    for match in re.finditer(r"!?\[\[([^\]\n]+)\]\]", text):
        yield match[1].split("|")[0].rstrip("\\"), "wiki"
    # Balanced parentheses permit filenames with parentheses and angle destinations.
    for match in re.finditer(r"(?<!!)\[[^\[\]\n]*\]\(|!\[[^\[\]\n]*\]\(", text):
        start = match.end()
        if text[start:start + 1] == "<":
            end = text.find(">", start)
            if end != -1:
                yield text[start + 1:end], "markdown"
            continue
        depth, end = 1, start
        while end < len(text) and text[end] != "\n":
            if text[end] == "(" and (end == 0 or text[end - 1] != "\\"):
                depth += 1
            elif text[end] == ")" and (end == 0 or text[end - 1] != "\\"):
                depth -= 1
                if not depth:
                    yield re.split(r'\s+[\"\']', text[start:end], maxsplit=1)[0], "markdown"
                    break
            end += 1


def split_fragment(target):
    """Return a decoded local target and its optional fragment."""
    target = unquote(target).replace("\\", "/").strip()
    if "#" not in target:
        return target, None
    path, fragment = target.split("#", 1)
    return path.strip(), fragment.strip()


def resolve_candidates(root, source, target, kind, by_name):
    """Resolve a local link target using the same rules as the main audit."""
    candidates = set()
    for base in ([source.parent, root] if kind == "wiki" else [source.parent]):
        for extension in (["", ".md"] if kind == "wiki" else [""]):
            candidate = (base / (target + extension)).resolve()
            if candidate.is_relative_to(root) and candidate.exists():
                candidates.add(candidate)
    if not candidates and kind == "wiki":
        candidates = by_name.get(target.casefold(), set())
    return candidates


def heading_slug(value):
    """Approximate Obsidian's stable heading slug for ordinary Markdown headings."""
    value = html.unescape(unquote(value)).strip().lower()
    value = re.sub(r"\[\[([^]|]+)(?:\|([^]]+))?\]\]", lambda m: m[2] or m[1], value)
    value = re.sub(r"\[([^]]+)\]\([^)]*\)", r"\1", value)
    value = re.sub(r"<[^>]+>", "", value)
    value = re.sub(r"[`*_~]", "", value)
    value = re.sub(r"\s+", "-", value)
    return re.sub(r"[^\w\-\u3400-\u9fff]", "", value, flags=re.UNICODE)


def heading_inventory(text):
    """Return heading slugs and their source text, ignoring code/frontmatter."""
    text = re.sub(r"\A---\n.*?\n---(?:\n|$)", lambda m: "\n" * m[0].count("\n"), text, flags=re.S)
    text = re.sub(r"<!--.*?-->", lambda m: "\n" * m[0].count("\n"), text, flags=re.S)
    lines, fence, length = [], None, 0
    for line in text.splitlines():
        line = re.sub(r"^(?: {0,3}> ?)+", "", line)
        match = re.match(r"^\s{0,3}(`{3,}|~{3,})", line)
        if match:
            marker = match[1]
            if fence is None:
                fence, length = marker[0], len(marker)
            elif marker[0] == fence and len(marker) >= length:
                fence = None
            lines.append("")
        else:
            lines.append(line if fence is None else "")
    result = collections.defaultdict(list)
    for index, line in enumerate(lines):
        match = re.match(r"^ {0,3}#{1,6}\s+(.+?)(?:\s+#+)?\s*$", line)
        if match:
            result[heading_slug(match[1])].append({"line": index + 1, "text": match[1].strip()})
        elif index + 1 < len(lines) and line.strip() and re.match(r"^ {0,3}(?:=+|-+)\s*$", lines[index + 1]):
            result[heading_slug(line)].append({"line": index + 1, "text": line.strip()})
    return result


def heading_anchor_checks(root, texts, by_name):
    headings = {path: heading_inventory(text) for path, text in texts.items()}
    missing, ambiguous, incomplete = [], [], []
    checked = 0
    for source, text in texts.items():
        for raw_target, kind in links(active_text(source.relative_to(root), text)):
            target, fragment = split_fragment(raw_target)
            if not fragment or re.match(r"[a-zA-Z][\w+.-]*:", target):
                continue
            candidates = [source] if not target else sorted(resolve_candidates(root, source, target, kind, by_name))
            if len(candidates) != 1 or candidates[0].suffix.lower() != ".md":
                continue
            entry = {"source": source.relative_to(root).as_posix(),
                     "target": target or candidates[0].relative_to(root).as_posix(),
                     "heading": fragment}
            if fragment.startswith("^") or "#" in fragment or candidates[0] not in headings:
                incomplete.append({**entry, "reason": "unsupported_anchor_syntax" if fragment.startswith("^") or "#" in fragment else "target_outside_active_inventory"})
                continue
            checked += 1
            matches = headings[candidates[0]].get(heading_slug(fragment), [])
            if not matches:
                missing.append(entry)
            elif len(matches) > 1:
                entry["lines"] = [item["line"] for item in matches]
                ambiguous.append(entry)
    return {"checked": checked, "missing": missing, "ambiguous": ambiguous, "incomplete": incomplete,
            "status": "complete" if not incomplete else "incomplete",
            "scope": "Markdown links with local heading fragments; Obsidian heading slugs are approximated for ordinary Markdown headings."}


def pdf_page_number(fragment):
    if fragment is None:
        return None
    matches = re.findall(r"(?:^|&)page=([^&]*)", fragment, flags=re.IGNORECASE)
    if not matches:
        return None
    return int(matches[0]) if len(matches) == 1 and re.fullmatch(r"\d+", matches[0]) else "invalid"


def is_index(text):
    """Opt-in navigation marker; no YAML package needed for this scalar."""
    frontmatter = re.match(r"\A---\n(.*?)\n---(?:\n|$)", text, re.S)
    return bool(frontmatter and re.search(r"^vault_index:\s*true\s*(?:#.*)?$", frontmatter[1], re.M))


def reachable(start, graph, scope=None):
    seen, pending = set(), [start]
    while pending:
        current = pending.pop()
        if current in seen or (scope is not None and not current.is_relative_to(scope)):
            continue
        seen.add(current)
        pending.extend(graph.get(current, set()) - seen)
    return seen


def folder_declarations(root, texts):
    """Read explicit material-group declarations, never infer coverage from links."""
    declarations, errors = [], []
    for source, text in sorted(texts.items()):
        in_comment = False
        for line in active_text(source.relative_to(root), text, preserve_markup=True).splitlines():
            comment_text = re.sub(r"(`+).*?\1", "", line)
            if in_comment:
                if "-->" in comment_text:
                    in_comment = False
                continue
            match = re.fullmatch(r"<!-- nav:folder (.*?) -->[ \t]*", line)
            if not match:
                if line.startswith("<!-- nav:folder"):
                    errors.append({"source": source.relative_to(root).as_posix(),
                                   "target": line, "reason": "invalid_declaration_syntax"})
                elif "<!--" in comment_text and "-->" not in comment_text.split("<!--", 1)[1]:
                    in_comment = True
                continue
            target = match[1]
            parts = target.rstrip("/").split("/")
            reason = None
            if (not target or target.startswith("/") or any(x in target for x in "\\:*?[]<>")
                    or any(x in {"", ".", ".."} for x in parts)):
                reason = "invalid_directory_path"
            elif any(x in EXCLUDED | {"Archive", "_archive", "_drafts"} for x in parts):
                reason = "excluded_directory"
            else:
                try:
                    folder = (source.parent / target).resolve()
                    if (folder == source.parent.resolve() or not folder.is_relative_to(source.parent.resolve())
                            or not folder.is_relative_to(root.resolve())):
                        reason = "directory_outside_scope"
                    elif any(x in EXCLUDED | {"Archive", "_archive", "_drafts"}
                             for x in folder.relative_to(root.resolve()).parts):
                        reason = "excluded_directory"
                    elif not folder.is_dir():
                        reason = "directory_missing"
                except (OSError, RuntimeError, ValueError):
                    reason = "directory_unresolvable"
            if reason:
                errors.append({"source": source.relative_to(root).as_posix(),
                               "target": target, "reason": reason})
            else:
                declarations.append((source, folder))
    return sorted(set(declarations)), errors


def navigation_checks(root, texts, graph, resources=()):
    indexes = sorted(p for p, text in texts.items() if is_index(text))
    home = root / "Home.md"
    connected = reachable(home, graph) if home in texts else set()
    eligible = [p for p, text in texts.items()
                if p.name not in {"Home.md", "AGENTS.md", "CLAUDE.md"}
                and not p.name.startswith("(Session)") and active_text(p.relative_to(root), text).strip()]
    coverage = {p: reachable(p, graph, p.parent) for p in indexes if p != home}
    gaps = []
    for note in sorted(eligible):
        ancestors = [p for p in coverage if note.is_relative_to(p.parent) and p != note]
        if not ancestors:
            continue  # Small areas may be linked directly from Home.
        owner = max(ancestors, key=lambda p: len(p.parent.parts))
        if note not in coverage[owner]:
            gaps.append({"note": note.relative_to(root).as_posix(),
                         "index": owner.relative_to(root).as_posix()})
    # Historical material is inventoried, but is not part of current navigation.
    resources = sorted(p for p in resources if p.suffix.lower() in RESOURCES
                       and not any(x in p.relative_to(root).parts for x in ("Archive", "_archive", "_drafts")))
    resource_gaps = []
    for resource in resources:
        ancestors = [p for p in coverage if resource.is_relative_to(p.parent)]
        if not ancestors:
            continue
        owner = max(ancestors, key=lambda p: len(p.parent.parts))
        if resource not in coverage[owner]:
            resource_gaps.append({"resource": resource.relative_to(root).as_posix(),
                                  "index": owner.relative_to(root).as_posix()})
    result = {
        "index_count": len(indexes),
        "home_present": home in texts,
        "indexes_unreachable_from_home": [p.relative_to(root).as_posix() for p in indexes if p not in connected],
        "notes_unreachable_from_home": [p.relative_to(root).as_posix() for p in sorted(eligible) if p not in connected],
        "index_coverage_gaps": gaps,
        "resource_count": len(resources),
        "resources_unreachable_from_home": [p.relative_to(root).as_posix() for p in resources if p not in connected],
        "resource_index_coverage_gaps": resource_gaps,
        "scope": "Raw navigation fields follow actual unambiguous links. Explicit nav:folder declarations supplement actionable coverage only; they never add graph edges, cover an index itself or cross a nested index boundary. A declarer must be reachable from Home and, for local coverage, from the nearest index within its directory. Resources exclude Archive, _archive and _drafts. Raw incoming-link and image statistics are not requirements to link or delete every file.",
    }
    declarations, errors = folder_declarations(root, texts)
    usable = []
    for source, folder in declarations:
        if source not in connected:
            errors.append({"source": source.relative_to(root).as_posix(),
                           "target": folder.relative_to(root).as_posix(),
                           "reason": "declarer_unreachable_from_home"})
        else:
            usable.append((source, folder))

    def covers(folder, path):
        if path in indexes or not path.is_relative_to(folder):
            return False
        return not any(index.parent.is_relative_to(folder) and path.is_relative_to(index.parent)
                       for index in indexes)

    covered_notes, covered_resources, details = set(), set(), []
    for source, folder in usable:
        notes = {p for p in eligible if covers(folder, p)}
        assets = {p for p in resources if covers(folder, p)}
        covered_notes.update(notes)
        covered_resources.update(assets)
        details.append({"source": source.relative_to(root).as_posix(),
                        "folder": folder.relative_to(root).as_posix(),
                        "notes": [p.relative_to(root).as_posix() for p in sorted(notes)],
                        "resources": [p.relative_to(root).as_posix() for p in sorted(assets)]})

    def locally_covered(item, key):
        path, owner = root / item[key], root / item["index"]
        return any(source in coverage[owner] and covers(folder, path) for source, folder in usable)

    result["folder_coverage"] = details
    result["folder_declaration_errors"] = sorted(errors, key=lambda item: (item["source"], item["target"], item["reason"]))
    result["actionable"] = {
        "indexes_unreachable_from_home": result["indexes_unreachable_from_home"],
        "notes_unreachable_from_home": [p for p in result["notes_unreachable_from_home"] if root / p not in covered_notes],
        "resources_unreachable_from_home": [p for p in result["resources_unreachable_from_home"] if root / p not in covered_resources],
        "index_coverage_gaps": [item for item in gaps if not locally_covered(item, "note")],
        "resource_index_coverage_gaps": [item for item in resource_gaps if not locally_covered(item, "resource")],
    }
    return result


def lecture_source_checks(root, files):
    """Check known lecture bundles, not the provenance of arbitrary documents."""
    bundles = sorted({p.parent for p in files if p.suffix.lower() == ".pdf"
                      and "Homework" not in p.parent.relative_to(root).parts
                      and (p.parent.name.startswith("Week-") or p.parent.name == "Introduction")})
    gaps = []
    for directory in bundles:
        records = sorted(p for p in files if p.parent == directory
                         and (p.name == "metadata.json" or p.name.startswith("Lecture Source Map")
                              or p.name.startswith("Slide Page Map") or p.name == "timeline.json")
                         and p.suffix.lower() == ".json")
        valid = []
        for record in records:
            try:
                data = json.loads(record.read_text(encoding="utf-8-sig"))
                if not isinstance(data, (dict, list)) or not data:
                    raise ValueError("Empty or non-container source record")
                valid.append(record)
            except (OSError, UnicodeError, ValueError) as exc:
                gaps.append({"directory": directory.relative_to(root).as_posix(),
                             "reason": "invalid_source_json", "file": record.name, "detail": str(exc)})
        provenance = [p for p in valid if p.name != "timeline.json"]
        if not provenance:
            gaps.append({"directory": directory.relative_to(root).as_posix(), "reason": "missing_machine_readable_source_record"})
        # A timeline or recording source map identifies an extracted bundle.
        extracted = any(p.name == "timeline.json" or p.name.startswith("Lecture Source Map") for p in records)
        if extracted and not any(p.name.startswith("Slide Page Map") for p in valid):
            gaps.append({"directory": directory.relative_to(root).as_posix(), "reason": "missing_page_map"})
    return {"checked_directories": len(bundles), "review_candidates": gaps,
            "scope": "Week-* / Introduction directories containing PDFs outside Homework only; homework batches may retain their original lecture-directory names. Checks sidecar presence and nonempty JSON structure, not source authenticity, frame coverage, external source availability or PDF readability. Original slides and other documents require manual source review."}


def pdf_page_counts(files):
    """Read PDF page counts while preserving unavailable/corrupt states."""
    try:
        from pypdf import PdfReader
    except ImportError:
        return {}, {p: "dependency_unavailable" for p in files if p.suffix.lower() == ".pdf"}
    counts, incomplete = {}, {}
    for path in files:
        if path.suffix.lower() != ".pdf":
            continue
        try:
            with path.open("rb") as stream:
                counts[path] = len(PdfReader(stream).pages)
        except Exception as exc:
            incomplete[path] = str(exc)
    return counts, incomplete


def pdf_page_checks(root, files, texts, by_name, page_results=None):
    """Check local PDF links with #page=N fragments against readable PDFs."""
    counts, incomplete = page_results if page_results is not None else pdf_page_counts(files)
    issues, unchecked, checked = [], [], 0
    for source, text in texts.items():
        for raw_target, kind in links(active_text(source.relative_to(root), text)):
            target, fragment = split_fragment(raw_target)
            page = pdf_page_number(fragment)
            if page is None or re.match(r"[a-zA-Z][\w+.-]*:", target):
                continue
            candidates = resolve_candidates(root, source, target, kind, by_name)
            if (len(candidates) != 1
                    or not next(iter(candidates)).is_relative_to(root)
                    or next(iter(candidates)).suffix.lower() != ".pdf"):
                if target.lower().endswith(".pdf"):
                    reason = "pdf_target_not_resolved"
                    if not (source.parent / target).resolve().is_relative_to(root):
                        reason = "pdf_target_outside_vault"
                    unchecked.append({"path": source.relative_to(root).as_posix(), "target": target,
                                      "reason": reason})
                continue
            pdf = next(iter(candidates))
            entry = {"source": source.relative_to(root).as_posix(),
                     "target": target or pdf.relative_to(root).as_posix(),
                     "page": page}
            if page == "invalid":
                entry["reason"] = "invalid_page_fragment"
                issues.append(entry)
                continue
            checked += 1
            if pdf not in counts:
                unchecked.append({"path": pdf.relative_to(root).as_posix(),
                                  "reason": "pdf_page_count_unavailable",
                                  "detail": incomplete.get(pdf, "page count not requested")})
            elif page < 1 or page > counts[pdf]:
                entry["page_count"] = counts[pdf]
                entry["reason"] = "page_out_of_bounds"
                issues.append(entry)
    # De-duplicate one unavailable PDF referenced by many links.
    unchecked = sorted({json.dumps(item, ensure_ascii=False, sort_keys=True): item for item in unchecked}.values(),
                       key=lambda item: item["path"])
    return {"status": "complete" if not unchecked else "incomplete",
            "checked": checked, "review_candidates": issues, "incomplete": unchecked,
            "scope": "Local PDF links carrying #page=N fragments; page counts require pypdf and are not inferred when the PDF is corrupt or the dependency is unavailable."}


def _mapping_issue(path, reason, target=None, **extra):
    item = {"path": path, "reason": reason}
    if target is not None:
        item["target"] = target
    item.update(extra)
    return item


def source_mapping_checks(root, files, pdf_page_bounds=False, page_results=None):
    """Validate local formal PDF targets and page mapping structure."""
    mapping_files = sorted(p for p in files if p.suffix.lower() == ".json"
                           and (p.name.startswith("Lecture Source Map") or p.name.startswith("Slide Page Map"))
                           and not any(part in p.relative_to(root).parts for part in ("Archive", "_archive", "_drafts")))
    page_counts, page_incomplete = (page_results if page_results is not None else pdf_page_counts(files)) if pdf_page_bounds else ({}, {})
    candidates, incomplete = [], []
    for mapping in mapping_files:
        relative = mapping.relative_to(root).as_posix()
        try:
            data = json.loads(mapping.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeError, ValueError) as exc:
            candidates.append(_mapping_issue(relative, "invalid_mapping_json", detail=str(exc)))
            continue
        if not isinstance(data, dict):
            incomplete.append(_mapping_issue(relative, "unsupported_mapping_schema"))
            continue
        recognized = "pages" in data if mapping.name.startswith("Slide Page Map") else any(k in data for k in ("formal_pdf", "assets", "outputs"))
        if not recognized:
            incomplete.append(_mapping_issue(relative, "unsupported_mapping_schema"))
            continue

        def local_target(name, base=mapping.parent):
            if not isinstance(name, str) or not name.strip():
                candidates.append(_mapping_issue(relative, "invalid_mapping_target", target=name))
                return None
            target = (base / unquote(name).replace("\\", "/")).resolve()
            if not target.is_relative_to(root):
                candidates.append(_mapping_issue(relative, "mapping_target_outside_vault", target=name))
                return None
            if not target.is_file():
                candidates.append(_mapping_issue(relative, "missing_mapping_target", target=name))
                return None
            return target

        def count_pages(name, target):
            if target is None or not pdf_page_bounds:
                return None
            if target not in page_counts:
                incomplete.append({"path": relative, "reason": "mapping_page_bounds_unchecked",
                                   "target": name, "detail": page_incomplete.get(target, "page count unavailable")})
            return page_counts.get(target)

        mapped_pages, map_targets = collections.defaultdict(set), {}
        is_page_map = mapping.name.startswith("Slide Page Map")
        if is_page_map:
            pages = data.get("pages", [])
            if not isinstance(pages, list):
                candidates.append(_mapping_issue(relative, "pages_not_list"))
                continue
            seen, targets = set(), {}
            if "pdf" in data:
                targets[data["pdf"] if isinstance(data["pdf"], str) else ""] = local_target(data["pdf"])
            for index, row in enumerate(pages):
                if not isinstance(row, dict):
                    candidates.append(_mapping_issue(relative, "page_mapping_not_object", index=index))
                    continue
                target_name = row.get("pdf") or row.get("pdf_file") or data.get("pdf")
                if not isinstance(target_name, str):
                    candidates.append(_mapping_issue(relative, "invalid_mapping_target", target=target_name, index=index))
                    continue
                if target_name not in targets:
                    targets[target_name] = local_target(target_name)
                target_count = count_pages(target_name, targets[target_name])
                page_value = row.get("page", row.get("pdf_page"))
                if not isinstance(page_value, int) or isinstance(page_value, bool) or page_value < 1:
                    candidates.append(_mapping_issue(relative, "invalid_mapping_page", target=target_name, index=index, page=page_value))
                    continue
                if (target_name, page_value) in seen:
                    candidates.append(_mapping_issue(relative, "duplicate_mapping_page", target=target_name, page=page_value))
                seen.add((target_name, page_value))
                mapped_pages[target_name].add(page_value)
                if target_count is not None and page_value > target_count:
                    candidates.append(_mapping_issue(relative, "mapping_page_out_of_bounds", target=target_name,
                                                     page=page_value, page_count=target_count))
            map_targets.update(targets)
        else:
            target_name = data.get("formal_pdf")
            if isinstance(target_name, str):
                target = local_target(target_name)
                target_count = count_pages(target_name, target)
            else:
                if "formal_pdf" in data:
                    candidates.append(_mapping_issue(relative, "invalid_mapping_target", target=target_name))
                target, target_count = None, None
            assets = data.get("assets", [])
            if not isinstance(assets, list):
                candidates.append(_mapping_issue(relative, "assets_not_list"))
                assets = []
            asset_ids = {str(item.get("id")) for item in assets if isinstance(item, dict) and item.get("id") is not None}
            pages = data.get("formal_page_by_asset", {})
            if not isinstance(pages, dict):
                candidates.append(_mapping_issue(relative, "formal_page_mapping_not_object", target=target_name))
                pages = {}
            if pages and target_name is None:
                candidates.append(_mapping_issue(relative, "formal_pdf_not_specified"))
            for asset_id, page_value in pages.items():
                if str(asset_id) not in asset_ids:
                    candidates.append(_mapping_issue(relative, "mapping_asset_target_missing", target=str(asset_id), page=page_value))
                if not isinstance(page_value, int) or isinstance(page_value, bool) or page_value < 1:
                    candidates.append(_mapping_issue(relative, "invalid_mapping_page", target=target_name,
                                                     asset=str(asset_id), page=page_value))
                elif target_count is not None and page_value > target_count:
                    candidates.append(_mapping_issue(relative, "mapping_page_out_of_bounds", target=target_name,
                                                     asset=str(asset_id), page=page_value, page_count=target_count))
            for index, event in enumerate(data.get("events", []) if isinstance(data.get("events", []), list) else []):
                if not isinstance(event, dict):
                    candidates.append(_mapping_issue(relative, "invalid_mapping_event", index=index))
                    continue
                if event.get("asset_id") in (None, ""):
                    continue
                if str(event["asset_id"]) not in asset_ids:
                    candidates.append(_mapping_issue(relative, "mapping_event_asset_missing", target=str(event["asset_id"]), index=index))
            if "events" in data and not isinstance(data.get("events"), list):
                candidates.append(_mapping_issue(relative, "events_not_list"))
            for asset in assets:
                if isinstance(asset, dict) and "vault_path" in asset:
                    local_target(asset["vault_path"], root)
        outputs = data.get("outputs", [])
        if not isinstance(outputs, list):
            candidates.append(_mapping_issue(relative, "outputs_not_list"))
            outputs = []
        for index, output in enumerate(outputs):
            if not isinstance(output, dict) or "file" not in output:
                candidates.append(_mapping_issue(relative, "invalid_output", index=index))
                continue
            target_name = output["file"]
            target = local_target(target_name)
            target_count = count_pages(target_name, target)
            if is_page_map and isinstance(target_name, str):
                map_targets[target_name] = target
            declared = output.get("pages")
            if target_count is not None and declared is not None and declared != target_count:
                candidates.append(_mapping_issue(relative, "output_page_count_mismatch", target=target_name,
                                                 declared_pages=declared, page_count=target_count))
        if is_page_map and pdf_page_bounds:
            for target_name, target in map_targets.items():
                target_count = count_pages(target_name, target)
                if target_count is not None:
                    missing_pages = sorted(set(range(1, target_count + 1)) - mapped_pages[target_name])
                    if missing_pages:
                        candidates.append(_mapping_issue(relative, "missing_mapping_pages", target=target_name,
                                                         pages=missing_pages, page_count=target_count))
    candidates = sorted({json.dumps(item, ensure_ascii=False, sort_keys=True): item for item in candidates}.values(),
                        key=lambda item: json.dumps(item, ensure_ascii=False, sort_keys=True))
    incomplete = sorted({json.dumps(item, ensure_ascii=False, sort_keys=True): item for item in incomplete}.values(),
                        key=lambda item: (item["path"], item.get("target", "")))
    return {"status": "complete" if not incomplete else "incomplete",
            "page_bounds": "requested" if pdf_page_bounds else "not_requested",
            "checked_files": len(mapping_files), "review_candidates": candidates, "incomplete": incomplete,
            "scope": "Lecture Source Map and Slide Page Map JSON files; checks local formal PDF targets, mapping page syntax and page bounds when pypdf is available. External capture/workspace paths are provenance and are not required to exist in the vault."}


def _record(check, path, target=None, **values):
    item = {"check": check, "path": path, "target": target}
    item.update(values)
    return item


def finding_records(report):
    """Flatten report candidates into stable check/path/target records."""
    records = []
    scalar_checks = (
        "non_ascii_directories", "empty_files", "large_pdfs", "unreferenced_image_candidates",
        "notes_without_incoming_links",
    )
    for check in scalar_checks:
        for value in report.get(check, []):
            if isinstance(value, dict):
                path = value.get("path")
                target = value.get("target")
                values = {k: v for k, v in value.items() if k not in {"path", "target"}}
            else:
                path, target, values = value, None, {}
            if check in {"unreferenced_image_candidates", "notes_without_incoming_links"}:
                values["classification"] = "informational"
            records.append(_record(check, path, target, **values))
    for check in ("missing_local_links", "ambiguous_local_links"):
        for value in report.get(check, []):
            records.append(_record(check, value.get("source"), value.get("target"),
                                   **{k: v for k, v in value.items() if k not in {"source", "target"}}))
    navigation = report.get("navigation", {})
    for value in navigation.get("folder_declaration_errors", []):
        records.append(_record("navigation.folder_declaration_errors", value["source"],
                               value["target"], reason=value["reason"]))
    navigation = navigation.get("actionable", navigation)
    for check, path_key, target_key in (
        ("indexes_unreachable_from_home", None, None),
        ("notes_unreachable_from_home", None, None),
        ("index_coverage_gaps", "note", "index"),
        ("resources_unreachable_from_home", None, None),
        ("resource_index_coverage_gaps", "resource", "index"),
    ):
        for value in navigation.get(check, []):
            if isinstance(value, dict):
                path, target = value.get(path_key), value.get(target_key)
                values = {k: v for k, v in value.items() if k not in {path_key, target_key}}
            else:
                path, target, values = value, None, {}
            records.append(_record(f"navigation.{check}", path, target, **values))
    for value in report.get("lecture_sources", {}).get("review_candidates", []):
        records.append(_record("lecture_sources." + value.get("reason", "review_candidate"), value.get("directory"),
                               value.get("file"),
                               **{k: v for k, v in value.items() if k not in {"directory", "file", "reason"}}))
    for value in report.get("heading_anchors", {}).get("missing", []):
        records.append(_record("heading_anchors.missing", value.get("source"),
                               str(value.get("target", "")) + "#" + str(value.get("heading", ""))))
    for value in report.get("heading_anchors", {}).get("ambiguous", []):
        records.append(_record("heading_anchors.ambiguous", value.get("source"),
                               str(value.get("target", "")) + "#" + str(value.get("heading", "")),
                               match_count=len(value.get("lines", []))))
    for group in report.get("exact_duplicate_groups", []):
        for path, target in zip(group, group[1:]):
            records.append(_record("exact_duplicate_groups", path, target))
    for section in ("pdf_page_bounds", "mapping_checks"):
        for value in report.get(section, {}).get("review_candidates", []):
            target = str(value.get("target", ""))
            locator = {k: value[k] for k in ("page", "asset", "index") if k in value}
            if locator:
                target += "#" + json.dumps(locator, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            records.append(_record(section + "." + value.get("reason", "review_candidate"),
                                   value.get("path") or value.get("source"), target,
                                   **{k: v for k, v in value.items() if k not in {"path", "source", "target", "reason", *locator}}))
    return sorted(records, key=lambda item: (item["check"], str(item.get("path", "")), str(item.get("target", "")),
                                             json.dumps(item, ensure_ascii=False, sort_keys=True)))


def _check_status(report):
    options = report.get("audit_options", {})
    statuses = {
        "missing_local_links": "complete",
        "ambiguous_local_links": "complete",
        "non_ascii_directories": "complete",
        "empty_files": "complete",
        "large_pdfs": "complete",
        "unreferenced_image_candidates": "complete",
        "notes_without_incoming_links": "complete",
        "navigation": "complete",
        "lecture_sources": "complete",
    }
    if options.get("heading_anchors"):
        statuses["heading_anchors"] = report.get("heading_anchors", {}).get("status", "incomplete")
    if options.get("pdf_page_bounds"):
        statuses["pdf_page_bounds"] = report.get("pdf_page_bounds", {}).get("status", "incomplete")
    if options.get("mapping_checks"):
        statuses["mapping_checks"] = report.get("mapping_checks", {}).get("status", "incomplete")
    if "exact_duplicate_groups" in report:
        statuses["exact_duplicate_groups"] = "complete"
    return statuses


def compare_baseline(current, baseline):
    """Compare candidate findings without treating incompatible checks as resolved."""
    current_status = _check_status(current)
    baseline_status = _check_status(baseline)
    current_checks = set(current_status)
    baseline_checks = set(baseline_status)
    incompatible = {
        "missing_in_current": sorted(baseline_checks - current_checks),
        "missing_in_baseline": sorted(current_checks - baseline_checks),
        "incomplete_current": sorted(k for k, value in current_status.items() if value != "complete"),
        "incomplete_baseline": sorted(k for k, value in baseline_status.items() if value != "complete"),
        "scope_mismatch": [],
    }
    common = ("vault_root", "audit_schema_version")
    scope_compatible = all(key in current and key in baseline and current[key] == baseline[key] for key in common)
    for option in ("excluded", "resources"):
        if current.get("audit_options", {}).get(option) != baseline.get("audit_options", {}).get(option):
            scope_compatible = False
    compatible_checks = current_checks & baseline_checks
    if current.get("audit_options", {}).get("pdf_page_bounds") != baseline.get("audit_options", {}).get("pdf_page_bounds"):
        compatible_checks.discard("mapping_checks")
        incompatible["scope_mismatch"].append("mapping_checks")
    if not scope_compatible:
        incompatible["scope_mismatch"].append("vault_or_schema_scope")
    current_records = finding_records(current)
    baseline_records = finding_records(baseline)

    def key(item):
        return (item["check"], item.get("path"), item.get("target"))

    current_by_key = {key(item): item for item in current_records}
    baseline_by_key = {key(item): item for item in baseline_records}
    added, resolved, changed, unchanged, incomparable = [], [], [], [], []
    for item_key in sorted(set(current_by_key) | set(baseline_by_key), key=lambda value: tuple(str(x) for x in value)):
        check = item_key[0]
        check_group = check.split(".", 1)[0]
        current_item, baseline_item = current_by_key.get(item_key), baseline_by_key.get(item_key)
        if (check_group not in compatible_checks or not scope_compatible
                or current_status[check_group] != "complete" or baseline_status[check_group] != "complete"):
            incomparable.append({"check": check, "path": item_key[1], "target": item_key[2],
                                 "current": current_item, "baseline": baseline_item})
        elif current_item is None:
            resolved.append(baseline_item)
        elif baseline_item is None:
            added.append(current_item)
        elif current_item == baseline_item:
            unchanged.append(current_item)
        else:
            changed.append({"check": check, "path": item_key[1], "target": item_key[2],
                            "before": baseline_item, "after": current_item})
    return {
        "schema_version": AUDIT_SCHEMA_VERSION,
        "compatible": scope_compatible and not any(incompatible.values()),
        "incompatible": incompatible,
        "added": added,
        "changed": changed,
        "resolved": resolved,
        "unchanged": unchanged,
        "incomparable": incomparable,
        "scope": "Only findings with matching check scope are compared. Incomplete page checks remain incomparable and cannot resolve baseline findings.",
    }


def resource_inventory(root, files, pdf_pages=False, page_results=None):
    dependency = "not_requested"
    if pdf_pages:
        counts, incomplete = page_results if page_results is not None else pdf_page_counts(files)
        dependency = "unavailable: install pypdf in the Python environment to count PDF pages" if "dependency_unavailable" in incomplete.values() else "available"
    items = []
    for path in files:
        if path.suffix.lower() not in RESOURCES:
            continue
        item = {"path": path.relative_to(root).as_posix(), "bytes": path.stat().st_size}
        if pdf_pages and path.suffix.lower() == ".pdf":
            item["pages"] = counts.get(path)
            if path in incomplete:
                item["page_count_error"] = incomplete[path]
        items.append(item)
    return {"pdf_page_reader": dependency, "items": items}


def audit(root=ROOT, hash_duplicates=False, resource_stats=False, pdf_pages=False, baseline=None):
    root = Path(root).resolve()
    files, directories = inventory(root)
    notes = [p for p in files if p.suffix.lower() == ".md"]
    texts = {p: p.read_text(encoding="utf-8-sig") for p in notes}
    by_name = collections.defaultdict(set)
    for p in files:
        by_name[p.name.casefold()].add(p)
        if p.suffix.lower() == ".md":
            by_name[p.stem.casefold()].add(p)
    missing, ambiguous, incoming = [], [], set()
    graph = collections.defaultdict(set)
    for source, text in texts.items():
        for target, kind in links(active_text(source.relative_to(root), text)):
            target = unquote(target).replace("\\", "/").split("#")[0].strip()
            if not target or re.match(r"[a-zA-Z][\w+.-]*:", target):
                continue
            candidates = resolve_candidates(root, source, target, kind, by_name)
            entry = {"source": source.relative_to(root).as_posix(), "target": target}
            if kind == "markdown" and not (source.parent / target).resolve().is_relative_to(root):
                entry["reason"] = "outside_vault"
                missing.append(entry)
            elif not candidates:
                missing.append(entry)
            elif len(candidates) > 1:
                entry["candidates"] = [p.relative_to(root).as_posix() for p in sorted(candidates)]
                ambiguous.append(entry)
            else:
                graph[source].update(candidates)
            incoming.update(candidates)
    full_text = unquote("\n".join(texts.values()))
    def rel(path):
        return path.relative_to(root).as_posix()
    page_results = pdf_page_counts(files) if pdf_pages else None
    report = {
        "audit_schema_version": AUDIT_SCHEMA_VERSION,
        "vault_root": str(root),
        "audit_options": {"heading_anchors": True, "pdf_page_bounds": pdf_pages,
                          "mapping_checks": True, "hash_duplicates": hash_duplicates,
                          "resource_stats": resource_stats or pdf_pages,
                          "excluded": sorted(EXCLUDED), "resources": sorted(RESOURCES)},
        "note_count": len(notes),
        "file_count": len(files),
        "missing_local_links": missing,
        "ambiguous_local_links": ambiguous,
        "non_ascii_directories": [rel(p) for p in directories if p != root and not p.name.isascii()],
        "empty_files": [rel(p) for p in files if not p.stat().st_size],
        "large_pdfs": [{"path": rel(p), "bytes": p.stat().st_size} for p in files if p.suffix.lower() == ".pdf" and p.stat().st_size >= 50_000_000],
        "unreferenced_image_candidates": [rel(p) for p in files if p.suffix.lower() in IMAGES and p.name not in full_text],
        "notes_without_incoming_links": [rel(p) for p in notes if p not in incoming and p.name not in {"Home.md", "AGENTS.md", "CLAUDE.md"} and not any(s in p.relative_to(root).parts for s in ("Archive", "_archive", "_drafts"))],
        "scope": "Vault content only; excludes plugin state, vendor code, Extracted packages and .tmp* runtime caches. Session history, archives, code examples and frontmatter are excluded from active-link checks. Heading anchors and known mapping targets are checked; --pdf-pages adds PDF page bounds. External URLs and rendered readability are not validated. Image results are candidates, not deletion instructions.",
        "navigation": navigation_checks(root, texts, graph, files),
        "lecture_sources": lecture_source_checks(root, files),
        "heading_anchors": heading_anchor_checks(root, texts, by_name),
        "mapping_checks": source_mapping_checks(root, files, pdf_page_bounds=pdf_pages, page_results=page_results),
    }
    if pdf_pages:
        report["pdf_page_bounds"] = pdf_page_checks(root, files, texts, by_name, page_results=page_results)
    if resource_stats or pdf_pages:
        report["resource_stats"] = resource_inventory(root, files, pdf_pages, page_results=page_results)
    if hash_duplicates:
        sizes = collections.defaultdict(list)
        for p in files:
            if p.stat().st_size:
                sizes[p.stat().st_size].append(p)
        groups = []
        for same_size in sizes.values():
            if len(same_size) < 2:
                continue
            hashes = collections.defaultdict(list)
            for p in same_size:
                hashes[hashlib.sha256(p.read_bytes()).hexdigest()].append(rel(p))
            groups.extend(x for x in hashes.values() if len(x) > 1)
        report["exact_duplicate_groups"] = groups
    if baseline is not None:
        if not isinstance(baseline, dict):
            baseline = json.loads(Path(baseline).read_text(encoding="utf-8-sig"))
        if not isinstance(baseline, dict) or "file_count" not in baseline or "navigation" not in baseline:
            raise ValueError("Baseline must be a vault_audit JSON report")
        report = {"comparison": compare_baseline(report, baseline), **report}
    return report


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hash-duplicates", action="store_true", help="Also read file contents to find exact duplicates")
    parser.add_argument("--resource-stats", action="store_true", help="Include live byte sizes of material files; does not write an index")
    parser.add_argument("--pdf-pages", action="store_true", help="Include resource stats and PDF page counts using optional pypdf; errors stay explicit")
    parser.add_argument("--baseline", type=Path, help="Compare findings with a previous JSON report; never overwrite the baseline")
    args = parser.parse_args()
    try:
        result = audit(hash_duplicates=args.hash_duplicates, resource_stats=args.resource_stats,
                       pdf_pages=args.pdf_pages, baseline=args.baseline)
    except (OSError, UnicodeError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))
