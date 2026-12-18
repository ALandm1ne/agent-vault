"""Behavioral checks using disposable vaults, never the user's course materials."""
import hashlib
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import vault_audit as audit


class VaultAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def index(self, name, text):
        return self.write(name, "---\nvault_index: true\n---\n\n" + text)

    def pdf(self, name, pages):
        try:
            from pypdf import PdfWriter
        except ImportError:
            self.skipTest("Optional pypdf unavailable")
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        writer = PdfWriter()
        for _ in range(pages):
            writer.add_blank_page(width=100, height=100)
        writer.write(path)
        return path

    def test_archive_ancestors_and_chinese_root_do_not_hide_issues(self):
        self.root /= "Archive/_archive/_drafts/笔记"
        self.index("Home.md", "[missing](missing.md)\n[escape](../outside.md#h)\n[unknown](%2E%2E/unknown.md)")
        self.write("../outside.md", "# h")
        self.write("Archive/Old.md", "[ignored](other.md)")
        self.write("Inbox/.gitkeep", "")
        self.write("内部/empty.md", "")
        result = audit.audit(self.root)
        self.assertEqual(result["non_ascii_directories"], ["内部"])
        self.assertEqual(result["empty_files"], ["内部/empty.md"])
        self.assertEqual([x.get("reason") for x in result["missing_local_links"]],
                         [None, "outside_vault", "outside_vault"])

    def test_split_pdf_file_field_precedence(self):
        self.write("Course/One.pdf", "one")
        self.write("Course/Two.pdf", "two")
        self.write("Course/Slide Page Map 页码映射.json", json.dumps({
            "pdf": "One.pdf", "pages": [
                {"pdf_page": 1}, {"pdf_file": "Two.pdf", "pdf_page": 1},
                {"pdf": "Two.pdf", "pdf_file": "Missing.pdf", "pdf_page": 2}]}))
        self.assertEqual(audit.audit(self.root)["mapping_checks"]["review_candidates"], [])

    def test_navigation_cycles_disconnected_cluster_and_local_coverage(self):
        self.index("Home.md", "[[Course/Index]] [[Course/Elsewhere]]")
        self.index("Course/Index.md", "[[Course/Entry]]")
        self.write("Course/Entry.md", "[[Course/Index]] [[Course/Detail]]")
        self.write("Course/Detail.md", "Details")
        self.write("Course/Elsewhere.md", "Linked by Home, absent from its local index")
        self.index("Other/Index.md", "[[Other/Note]]")
        self.write("Other/Note.md", "[[Other/Index]]")
        self.write("Course/_drafts/Old.md", "[[Does not exist]]")
        report = audit.audit(self.root)
        nav = report["navigation"]
        self.assertEqual(nav["indexes_unreachable_from_home"], ["Other/Index.md"])
        self.assertEqual(nav["notes_unreachable_from_home"], ["Other/Index.md", "Other/Note.md"])
        self.assertEqual(nav["index_coverage_gaps"], [{"note": "Course/Elsewhere.md", "index": "Course/Index.md"}])
        self.assertEqual(report["missing_local_links"], [])

    def test_broken_ambiguous_and_encoded_links(self):
        self.index("Home.md", "[[Same]] [[Missing]] [named](<A/Name%20(1).md>)")
        self.write("A/Same.md", "A")
        self.write("B/Same.md", "B")
        self.write("A/Name (1).md", "Found")
        report = audit.audit(self.root)
        self.assertEqual(len(report["ambiguous_local_links"]), 1)
        self.assertEqual(report["missing_local_links"], [{"source": "Home.md", "target": "Missing"}])
        self.assertEqual(report["navigation"]["notes_unreachable_from_home"], ["A/Same.md", "B/Same.md"])

    def test_resource_navigation_follows_notes_and_checks_local_index(self):
        self.index("Home.md", "[[Course/Index]] [[Course/Data.csv]]")
        self.index("Course/Index.md", "[[Course/Entry]]")
        self.write("Course/Entry.md", "[[Attachments/Book.pdf]] ![figure](Attachments/Figure.png)")
        self.write("Course/Attachments/Book.pdf", "book")
        self.write("Course/Attachments/Figure.png", "figure")
        self.write("Course/Data.csv", "a,b\n1,2\n")
        nav = audit.audit(self.root)["navigation"]
        self.assertEqual(nav["notes_unreachable_from_home"], [])
        self.assertEqual(nav["resource_count"], 3)
        self.assertEqual(nav["resources_unreachable_from_home"], [])
        self.assertEqual(nav["resource_index_coverage_gaps"], [
            {"resource": "Course/Data.csv", "index": "Course/Index.md"},
        ])

    def test_connected_notes_do_not_cover_unlinked_resources(self):
        self.index("Home.md", "[[Course/Index]]")
        self.index("Course/Index.md", "[[Course/Note]]")
        self.write("Course/Note.md", "Course overview")
        self.write("Course/Attachments/Original.docx", "retained source")
        nav = audit.audit(self.root)["navigation"]
        self.assertEqual(nav["notes_unreachable_from_home"], [])
        self.assertEqual(nav["index_coverage_gaps"], [])
        self.assertEqual(nav["resources_unreachable_from_home"], ["Course/Attachments/Original.docx"])
        self.assertEqual(nav["resource_index_coverage_gaps"], [
            {"resource": "Course/Attachments/Original.docx", "index": "Course/Index.md"},
        ])

    def test_directory_link_does_not_cover_child_resources(self):
        self.index("Home.md", "[[Course/Index]]")
        self.index("Course/Index.md", "[files](Attachments/)")
        self.write("Course/Attachments/Lecture.pdf", "lecture")
        report = audit.audit(self.root)
        self.assertEqual(report["missing_local_links"], [])
        self.assertEqual(report["navigation"]["resources_unreachable_from_home"], [
            "Course/Attachments/Lecture.pdf",
        ])
        self.assertEqual(report["navigation"]["resource_index_coverage_gaps"], [
            {"resource": "Course/Attachments/Lecture.pdf", "index": "Course/Index.md"},
        ])

    def test_ambiguous_identical_resources_need_an_unambiguous_path(self):
        self.index("Home.md", "[[Course/Index]]")
        self.index("Course/Index.md", "[[Same.pdf]] [[Course/A/Same.pdf]]")
        self.write("Course/A/Same.pdf", "identical document")
        self.write("Course/B/Same.pdf", "identical document")
        report = audit.audit(self.root, hash_duplicates=True)
        self.assertEqual(report["ambiguous_local_links"], [{
            "source": "Course/Index.md", "target": "Same.pdf",
            "candidates": ["Course/A/Same.pdf", "Course/B/Same.pdf"],
        }])
        self.assertEqual(report["exact_duplicate_groups"], [["Course/A/Same.pdf", "Course/B/Same.pdf"]])
        self.assertEqual(report["navigation"]["resources_unreachable_from_home"], ["Course/B/Same.pdf"])
        self.assertEqual(report["navigation"]["resource_index_coverage_gaps"], [
            {"resource": "Course/B/Same.pdf", "index": "Course/Index.md"},
        ])

    def test_resource_navigation_ignores_history_code_and_archived_material(self):
        self.index("Home.md", "[[Guide]] [[(Session) Conversation]]")
        self.write("Guide.md", "---\nsource: '[[Frontmatter.pdf]]'\n---\n"
                   "[[Current.pdf]]\n```markdown\n[[Code.pdf]]\n```\n`[[Inline.pdf]]`")
        self.write("(Session) Conversation.md", "Old [[History.pdf]]\n## 关联\n[[Current.pdf]]")
        for name in ("Current.pdf", "Frontmatter.pdf", "Code.pdf", "Inline.pdf", "History.pdf",
                     "Archive/Old.pdf", "_archive/Old.pdf", "_drafts/Draft.pdf", ".obsidian/Hidden.pdf"):
            self.write(name, "retained material")
        nav = audit.audit(self.root)["navigation"]
        self.assertEqual(nav["resource_count"], 5)
        self.assertEqual(nav["resources_unreachable_from_home"], [
            "Code.pdf", "Frontmatter.pdf", "History.pdf", "Inline.pdf",
        ])

    def test_folder_coverage_preserves_raw_stats_and_broken_links(self):
        self.index("Home.md", "[[Course/Index]]")
        self.index("Course/Index.md", "[[Course/Bundle/Main]]\n<!-- nav:folder Bundle/ -->")
        self.write("Course/Bundle/Main.md", "[[Missing]]")
        self.write("Course/Bundle/Log.md", "Supporting log")
        self.write("Course/Bundle/Original.docx", "source")
        self.write("Course/Bundle/Figure.png", "figure")
        baseline = audit.audit(self.root)
        nav = baseline["navigation"]
        self.assertEqual(nav["notes_unreachable_from_home"], ["Course/Bundle/Log.md"])
        self.assertEqual(len(nav["resources_unreachable_from_home"]), 2)
        self.assertEqual(nav["folder_declaration_errors"], [])
        self.assertTrue(all(not items for items in nav["actionable"].values()))
        self.assertEqual(baseline["missing_local_links"], [{"source": "Course/Bundle/Main.md", "target": "Missing"}])
        records = audit.finding_records(baseline)
        self.assertFalse(any(item["check"] == "navigation.resources_unreachable_from_home" for item in records))
        self.assertTrue(any(item.get("classification") == "informational" for item in records))
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(audit.audit(self.root), baseline)
        self.assertEqual({p: p.read_bytes() for p in before}, before)

    def test_folder_declarer_needs_real_home_and_local_connections(self):
        self.index("Home.md", "[[Course/Index]] [[Course/Outside]]")
        self.index("Course/Index.md", "Overview")
        self.write("Course/Outside.md", "<!-- nav:folder Assets/ -->")
        self.write("Course/Assets/Source.csv", "data")
        self.write("Lost/Guide.md", "<!-- nav:folder Assets/ -->")
        self.write("Lost/Assets/Source.csv", "data")
        nav = audit.audit(self.root)["navigation"]
        self.assertEqual(nav["actionable"]["resources_unreachable_from_home"], ["Lost/Assets/Source.csv"])
        self.assertEqual(nav["actionable"]["resource_index_coverage_gaps"], [
            {"resource": "Course/Assets/Source.csv", "index": "Course/Index.md"}])
        self.assertEqual(nav["folder_declaration_errors"][0]["reason"], "declarer_unreachable_from_home")

    def test_folder_coverage_does_not_cross_indexes_or_activate_covered_notes(self):
        self.index("Home.md", "[[Course/Index]]")
        self.index("Course/Index.md", "<!-- nav:folder Bundle/ -->")
        self.write("Course/Bundle/Hidden.md", "[[Outside]]\n<!-- nav:folder Data/ -->")
        self.write("Outside.md", "No real entry")
        self.write("Course/Bundle/Data/Source.csv", "data")
        self.index("Course/Bundle/Nested/Index.md", "[[Nested/Note]]")
        self.write("Course/Bundle/Nested/Note.md", "Nested note")
        self.write("Course/Bundle/Nested/Original.docx", "source")
        nav = audit.audit(self.root)["navigation"]
        self.assertEqual(nav["actionable"]["indexes_unreachable_from_home"], ["Course/Bundle/Nested/Index.md"])
        self.assertIn("Outside.md", nav["actionable"]["notes_unreachable_from_home"])
        self.assertIn("Course/Bundle/Nested/Note.md", nav["actionable"]["notes_unreachable_from_home"])
        self.assertIn("Course/Bundle/Nested/Original.docx", nav["actionable"]["resources_unreachable_from_home"])
        self.assertEqual(nav["folder_declaration_errors"][0]["source"], "Course/Bundle/Hidden.md")

    def test_folder_markers_ignore_examples_frontmatter_and_history(self):
        self.index("Home.md", "[[Guide]] [[(Session) History]] [[Archive/Guide]]")
        marker = "<!-- nav:folder Data/ -->"
        self.write("Guide.md", "---\nexample: " + marker + "\n---\n"
                   "```markdown\n" + marker + "\n```\n~~~\n" + marker + "\n~~~\n"
                   "`" + marker + "`\n    " + marker + "\n> " + marker + "\n"
                   "<!-- example\n" + marker + "\n-->\n")
        self.write("(Session) History.md", marker)
        self.write("Archive/Guide.md", marker)
        self.write("Data/Source.csv", "data")
        nav = audit.audit(self.root)["navigation"]
        self.assertEqual(nav["folder_coverage"], [])
        self.assertEqual(nav["folder_declaration_errors"], [])
        self.assertEqual(nav["actionable"]["resources_unreachable_from_home"], ["Data/Source.csv"])

    def test_folder_markers_reject_invalid_missing_and_excluded_paths(self):
        targets = ["/Data/", "C:/Data/", "../Data/", "./Data/", ".", "..", "Data/*", "Data/?",
                   "Data/[A]", "Data\\", "Data//Child/", ".obsidian/", "_archive/", "Missing/", "Note.md"]
        self.index("Home.md", "\n".join("<!-- nav:folder " + path + " -->" for path in targets)
                   + "\n<!-- nav:folder -->")
        self.write("Data/Source.csv", "data")
        self.write("Note.md", "note")
        nav = audit.audit(self.root)["navigation"]
        self.assertEqual(len(nav["folder_declaration_errors"]), len(targets) + 1)
        self.assertEqual(nav["folder_coverage"], [])
        self.assertEqual(nav["actionable"]["resources_unreachable_from_home"], ["Data/Source.csv"])

    def test_hidden_comment_links_cannot_activate_folder_declarations(self):
        self.index("Home.md", "<!-- [[Guide]] -->\n<!--\n[guide](Guide.md)\n[[Missing]]\n-->\n"
                   "[[Visible]]\n")
        self.write("Guide.md", "Material guide\n<!-- nav:folder Data/ -->\n")
        self.write("Visible.md", "Visible note")
        self.write("Data/Source.csv", "data")
        report = audit.audit(self.root)
        nav = report["navigation"]
        self.assertEqual(report["missing_local_links"], [])
        self.assertEqual(nav["folder_coverage"], [])
        self.assertEqual(nav["actionable"]["notes_unreachable_from_home"], ["Guide.md"])
        self.assertEqual(nav["actionable"]["resources_unreachable_from_home"], ["Data/Source.csv"])
        self.assertEqual(nav["folder_declaration_errors"][0]["reason"], "declarer_unreachable_from_home")
        self.index("Home.md", "[[Guide]] [[Visible]]")
        nav = audit.audit(self.root)["navigation"]
        self.assertEqual(nav["folder_declaration_errors"], [])
        self.assertEqual(nav["actionable"]["resources_unreachable_from_home"], [])

    def test_folder_marker_must_stand_alone_in_original_source(self):
        marker = "<!-- nav:folder Data/ -->"
        self.index("Home.md", "[[Guide]]")
        self.write("Data/Source.csv", "data")
        for line in ("`example`" + marker, marker + "`example`", "`" + marker + "`"):
            with self.subTest(line=line):
                self.write("Guide.md", line)
                nav = audit.audit(self.root)["navigation"]
                self.assertEqual(nav["folder_coverage"], [])
                self.assertEqual(nav["actionable"]["resources_unreachable_from_home"], ["Data/Source.csv"])
        # A comment opener shown as inline code cannot swallow a later valid declaration.
        self.write("Guide.md", "`<!--` is a comment opener\n" + marker)
        nav = audit.audit(self.root)["navigation"]
        self.assertEqual(nav["folder_declaration_errors"], [])
        self.assertEqual(nav["actionable"]["resources_unreachable_from_home"], [])

    def test_folder_markers_reject_resolved_escape(self):
        self.index("Home.md", "<!-- nav:folder Alias/ -->")
        self.write("Alias/Source.csv", "data")
        original_resolve = Path.resolve
        def redirected(path, *args, **kwargs):
            return self.root.parent if path == self.root / "Alias" else original_resolve(path, *args, **kwargs)
        with patch.object(Path, "resolve", redirected):
            nav = audit.audit(self.root)["navigation"]
        self.assertEqual(nav["folder_declaration_errors"][0]["reason"], "directory_outside_scope")

    def test_html_navigation_and_v1_baseline_are_explicit(self):
        self.index("Home.md", "[[Course/Index]]")
        self.index("Course/Index.md", "[[Course/Answer.html]]")
        self.write("Course/Answer.html", "<p>Answer</p>")
        self.write("Course/Other.htm", "<p>Other</p>")
        baseline = audit.audit(self.root)
        self.assertEqual(baseline["navigation"]["resource_count"], 2)
        self.assertEqual(baseline["navigation"]["actionable"]["resources_unreachable_from_home"], ["Course/Other.htm"])
        baseline["audit_schema_version"] = 1
        baseline["navigation"].pop("actionable")
        self.index("Course/Index.md", "[[Course/Answer.html]] [[Course/Other.htm]]")
        diff = audit.audit(self.root, baseline=baseline)["comparison"]
        self.assertEqual(diff["resolved"], [])
        self.assertTrue(diff["incomparable"])

    def test_lecture_sources_distinguish_missing_corrupt_and_complete(self):
        self.write("Course/Week-01/Lecture.pdf", "placeholder")
        self.write("Course/Week-02/Lecture.pdf", "placeholder")
        self.write("Course/Week-02/metadata.json", "{broken")
        self.write("Course/Week-02/timeline.json", "[1]")
        self.write("Course/Week-03/Lecture.pdf", "placeholder")
        self.write("Course/Week-03/metadata.json", '{"course": "test"}')
        self.write("Course/Week-03/timeline.json", "[1]")
        self.write("Course/Week-03/Slide Page Map 映射.json", '[{"page": 1}]')
        self.write("Course/Week-04/Status.md", "No PDF available")
        self.write("Course/Slides/Original.pdf", "outside lecture-bundle scope")
        result = audit.audit(self.root)["lecture_sources"]
        self.assertEqual(result["checked_directories"], 3)
        reasons = {(x["directory"], x["reason"]) for x in result["review_candidates"]}
        self.assertEqual(reasons, {
            ("Course/Week-01", "missing_machine_readable_source_record"),
            ("Course/Week-02", "invalid_source_json"),
            ("Course/Week-02", "missing_machine_readable_source_record"),
            ("Course/Week-02", "missing_page_map"),
        })

    def test_lecture_sources_exclude_homework_batches_with_lecture_names(self):
        self.write("Course/Homework/HW-Ch02/Week-04-Monday-Period-04/Solutions.pdf", "homework")
        self.write("Course/Homework/Introduction/Problems.pdf", "homework")
        self.write("Course/Week-04-Monday-Period-04/Lecture.pdf", "lecture")
        self.write("Course/Introduction/Lecture.pdf", "lecture")
        result = audit.audit(self.root)["lecture_sources"]
        self.assertEqual(result["checked_directories"], 2)
        self.assertEqual(result["review_candidates"], [
            {"directory": "Course/Introduction", "reason": "missing_machine_readable_source_record"},
            {"directory": "Course/Week-04-Monday-Period-04", "reason": "missing_machine_readable_source_record"},
        ])

    def test_inventory_readonly_optional_dependency_and_exclusions(self):
        self.index("Home.md", "[[Note]]")
        self.write("Note.md", "Current")
        self.write("Material.pdf", "not a PDF")
        self.write("Material.csv", "a,b\n1,2\n")
        self.write(".obsidian/Hidden.md", "[[Missing]]")
        self.write("Extracted/Hidden.md", "[[Missing]]")
        self.write(".tmp-cache/uv-cache/Hidden.md", "[[Missing]]")
        self.write(".tmp-cache/uv-cache/Cached.csv", "a,b\n1,2\n")
        self.write(".tmp-cache/uv-cache/Icon.png", "vendor image")
        def snapshot():
            return {p.relative_to(self.root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in self.root.rglob("*") if p.is_file()}
        before = snapshot()
        with patch.dict("sys.modules", {"pypdf": None}):
            report = audit.audit(self.root, hash_duplicates=True, pdf_pages=True)
        self.assertEqual(snapshot(), before)
        self.assertEqual(report["note_count"], 2)
        self.assertEqual(report["file_count"], 4)
        self.assertEqual(report["missing_local_links"], [])
        self.assertEqual(report["exact_duplicate_groups"], [])
        self.assertEqual(report["navigation"]["resource_count"], 2)
        self.assertEqual(report["unreferenced_image_candidates"], [])
        self.assertNotIn("resource_stats", audit.audit(self.root))
        items = {x["path"]: x for x in report["resource_stats"]["items"]}
        self.assertEqual(items["Material.csv"]["bytes"], (self.root / "Material.csv").stat().st_size)
        self.assertIsNone(items["Material.pdf"]["pages"])
        self.assertIn("unavailable", items["Material.pdf"]["page_count_error"])

    def test_pdf_counts_and_corrupt_file_do_not_abort_inventory(self):
        try:
            from pypdf import PdfWriter
        except ImportError:
            self.skipTest("Optional pypdf unavailable")
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        writer.add_blank_page(width=100, height=100)
        writer.write(self.root / "Valid.pdf")
        self.write("Broken.pdf", "not a PDF")
        stats = audit.audit(self.root, pdf_pages=True)["resource_stats"]
        items = {x["path"]: x for x in stats["items"]}
        self.assertEqual(items["Valid.pdf"]["pages"], 2)
        self.assertIsNone(items["Broken.pdf"]["pages"])
        self.assertIn("page_count_error", items["Broken.pdf"])

    def test_callout_headings_resolve_but_quoted_code_is_ignored(self):
        headings = audit.heading_inventory("> [!info]- Details\n> ### Course\n> > ### Nested\n> ```md\n> ### Code example\n> ```\n")
        self.assertIn(audit.heading_slug("Course"), headings)
        self.assertIn(audit.heading_slug("Nested"), headings)
        self.assertNotIn(audit.heading_slug("Code example"), headings)

    def test_heading_anchors_encoded_inline_code_same_note_and_missing(self):
        self.index("Home.md", "[[Course/Note#中文 API 标题]] [slug](Course/Note.md#plain-heading) "
                   "[encoded](Course/Note.md#%E4%B8%AD%E6%96%87%20API%20%E6%A0%87%E9%A2%98) "
                   "[[Course/Note#Missing One]] [[Course/Note#Missing Two]]")
        self.write("Course/Note.md", "# 中文 `API` 标题\n## Plain Heading\n"
                   "[[#Plain Heading]]\n```md\n[[#Ignored Missing]]\n# Not real\n```\n")
        report = audit.audit(self.root)
        anchors = report["heading_anchors"]
        self.assertEqual([item["heading"] for item in anchors["missing"]], ["Missing One", "Missing Two"])
        self.assertEqual(anchors["ambiguous"], [])
        missing = [item for item in audit.finding_records(report) if item["check"] == "heading_anchors.missing"]
        self.assertEqual(len(missing), 2)
        self.assertNotEqual(missing[0]["target"], missing[1]["target"])

    def test_unusual_anchor_and_excluded_target_are_incomplete(self):
        self.index("Home.md", "[[Note#^block-id]] [[Note#Parent#Child]] [[.agents/Guide#Section]]")
        self.write("Note.md", "# Parent\n## Child\nText ^block-id\n")
        self.write(".agents/Guide.md", "# Section\n")
        anchors = audit.audit(self.root)["heading_anchors"]
        self.assertEqual(anchors["missing"], [])
        self.assertEqual(anchors["status"], "incomplete")
        self.assertEqual(len(anchors["incomplete"]), 3)

    def test_pdf_fragment_bounds_preserve_multiple_pages_and_invalid_fragment(self):
        self.index("Home.md", "[[Book.pdf#page=1]] [[Book.pdf#page=2&zoom=100]] "
                   "[[Book.pdf#page=3]] [[Book.pdf#page=4]] [[Book.pdf#page=0]] "
                   "[[Book.pdf#page=no]] [[Book.pdf#page=1&page=2]]")
        self.pdf("Book.pdf", 2)
        report = audit.audit(self.root, pdf_pages=True)
        checks = report["pdf_page_bounds"]
        self.assertEqual(checks["status"], "complete")
        issues = checks["review_candidates"]
        self.assertEqual([item["page"] for item in issues[:3]], [3, 4, 0])
        records = [item for item in audit.finding_records(report) if item["check"].startswith("pdf_page_bounds.")]
        self.assertEqual(len([item for item in records if "out_of_bounds" in item["check"]]), 3)

    def test_pdf_unavailable_or_corrupt_is_incomplete_not_resolved(self):
        self.index("Home.md", "[[Book.pdf#page=3]]")
        book = self.pdf("Book.pdf", 2)
        baseline = audit.audit(self.root, pdf_pages=True)
        for unavailable in (True, False):
            if not unavailable:
                book.write_text("broken", encoding="utf-8")
            with patch.dict("sys.modules", {"pypdf": None}) if unavailable else patch.dict("sys.modules", {}):
                report = audit.audit(self.root, pdf_pages=True, baseline=baseline)
            self.assertEqual(report["pdf_page_bounds"]["status"], "incomplete")
            self.assertFalse(any(item["check"].startswith("pdf_page_bounds") for item in report["comparison"]["resolved"]))
            self.assertTrue(any(item["check"].startswith("pdf_page_bounds") for item in report["comparison"]["incomparable"]))

    def test_mapping_targets_subtitle_assets_and_external_provenance(self):
        self.write("Course/Transcript.txt", "source")
        self.write("Course/Lecture Source Map 示例.json", json.dumps({
            "assets": [{"vault_path": "Course/Transcript.txt", "source_file": "external/missing.tsv"},
                       {"vault_path": "Course/Missing.srt"}],
            "source_directory": "Z:/unavailable/external",
        }))
        report = audit.audit(self.root)
        checks = report["mapping_checks"]
        self.assertEqual(checks["page_bounds"], "not_requested")
        self.assertEqual(checks["review_candidates"], [{
            "path": "Course/Lecture Source Map 示例.json", "reason": "missing_mapping_target",
            "target": "Course/Missing.srt",
        }])

    def test_mapping_split_outputs_gaps_duplicate_pages_and_bounds(self):
        self.pdf("Course/One.pdf", 2)
        self.pdf("Course/Two.pdf", 2)
        self.pdf("Course/Three.pdf", 1)
        self.write("Course/Slide Page Map 示例.json", json.dumps({
            "outputs": [{"file": "One.pdf", "pages": 2}, {"file": "Two.pdf", "pages": 2},
                        {"file": "Three.pdf", "pages": 1}],
            "pages": [{"pdf": "One.pdf", "page": 1}, {"pdf": "One.pdf", "page": 2},
                      {"pdf": "Two.pdf", "pdf_page": 1}, {"pdf": "Two.pdf", "page": 1},
                      {"pdf": "Two.pdf", "page": 4}],
        }))
        issues = audit.audit(self.root, pdf_pages=True)["mapping_checks"]["review_candidates"]
        self.assertFalse(any(item["reason"] == "missing_mapping_target" for item in issues))
        self.assertEqual([(item["target"], item["page"]) for item in issues if item["reason"] == "duplicate_mapping_page"], [("Two.pdf", 1)])
        gaps = {item["target"]: item["pages"] for item in issues if item["reason"] == "missing_mapping_pages"}
        self.assertEqual(gaps, {"Two.pdf": [2], "Three.pdf": [1]})
        self.assertTrue(any(item["reason"] == "mapping_page_out_of_bounds" and item["page"] == 4 for item in issues))

    def test_mapping_unknown_schema_and_corrupt_pdf_are_incomplete(self):
        self.write("Course/Slide Page Map Legacy.json", '[{"page": 1}]')
        self.write("Course/Slide Page Map Broken.json", json.dumps({"pdf": "Broken.pdf", "pages": [{"page": 1}]}))
        self.write("Course/Broken.pdf", "broken")
        report = audit.audit(self.root, pdf_pages=True)
        checks = report["mapping_checks"]
        self.assertEqual(checks["status"], "incomplete")
        self.assertEqual({item["reason"] for item in checks["incomplete"]},
                         {"unsupported_mapping_schema", "mapping_page_bounds_unchecked"})

    def test_external_pdf_link_is_explicitly_unchecked(self):
        self.write("Outside.pdf", "not a PDF")
        self.index("Vault/Home.md", "[external](../Outside.pdf#page=1)")
        checks = audit.audit(self.root / "Vault", pdf_pages=True)["pdf_page_bounds"]
        self.assertEqual(checks["status"], "incomplete")
        self.assertEqual(checks["incomplete"], [{
            "path": "Home.md", "target": "../Outside.pdf", "reason": "pdf_target_outside_vault",
        }])

    def test_malformed_mapping_fields_are_reported(self):
        self.write("Course/Lecture Source Map malformed.json", json.dumps({
            "formal_pdf": ["Book.pdf"], "assets": [], "events": {"asset_id": "a"},
        }))
        checks = audit.audit(self.root)["mapping_checks"]
        reasons = {item["reason"] for item in checks["review_candidates"]}
        self.assertEqual(reasons, {"invalid_mapping_target", "events_not_list"})

    def test_mapping_references_assets_and_checks_formal_page_bounds(self):
        self.pdf("Course/Book.pdf", 1)
        self.write("Course/Lecture Source Map 示例.json", json.dumps({
            "formal_pdf": "Book.pdf", "assets": [{"id": "a"}],
            "formal_page_by_asset": {"a": 2, "missing": 0},
            "events": [{"asset_id": "unknown"}, {"asset_id": None, "state": "gap"}],
        }))
        reasons = {item["reason"] for item in audit.audit(self.root, pdf_pages=True)["mapping_checks"]["review_candidates"]}
        self.assertEqual(reasons, {"mapping_page_out_of_bounds", "mapping_asset_target_missing", "invalid_mapping_page", "mapping_event_asset_missing"})

    def test_baseline_added_resolved_changed_and_nested_navigation(self):
        self.index("Home.md", "[[Missing]]")
        self.write("Orphan.md", "orphan")
        baseline = audit.audit(self.root)
        baseline["large_pdfs"] = [{"path": "Large.pdf", "bytes": 50_000_000}]
        self.index("Home.md", "[[Orphan]] [[New Missing]]")
        current = audit.audit(self.root)
        current["large_pdfs"] = [{"path": "Large.pdf", "bytes": 51_000_000}]
        diff = audit.compare_baseline(current, baseline)
        self.assertTrue(any(item["target"] == "New Missing" for item in diff["added"]))
        self.assertTrue(any(item["target"] == "Missing" for item in diff["resolved"]))
        self.assertTrue(any(item["check"] == "navigation.notes_unreachable_from_home" for item in diff["resolved"]))
        self.assertTrue(any(item["check"] == "large_pdfs" for item in diff["changed"]))
        self.assertEqual(diff["incomparable"], [])

    def test_baseline_scope_version_checks_and_incomplete_do_not_resolve(self):
        self.index("Home.md", "[[Missing]]")
        baseline = audit.audit(self.root)
        self.index("Home.md", "content")
        current = audit.audit(self.root)
        for key, value in (("vault_root", "another vault"), ("audit_schema_version", 999)):
            changed_scope = copy.deepcopy(baseline)
            changed_scope[key] = value
            diff = audit.compare_baseline(current, changed_scope)
            self.assertFalse(diff["compatible"])
            self.assertEqual(diff["resolved"], [])
            self.assertTrue(diff["incomparable"])
        current["audit_options"]["pdf_page_bounds"] = True
        current["pdf_page_bounds"] = {"status": "complete", "review_candidates": []}
        diff = audit.compare_baseline(current, baseline)
        self.assertIn("pdf_page_bounds", diff["incompatible"]["missing_in_baseline"])
        self.assertTrue(any(item["target"] == "Missing" for item in diff["resolved"]))

    def test_baseline_preserves_multiple_anchors_and_ignores_heading_line_changes(self):
        self.index("Home.md", "[[Note#Missing One]] [[Note#Missing Two]] [[Note#Repeat]]")
        self.write("Note.md", "# Repeat\n## Repeat\n")
        baseline = audit.audit(self.root)
        self.write("Note.md", "\n\n# Repeat\n\n## Repeat\n")
        diff = audit.audit(self.root, baseline=baseline)["comparison"]
        unchanged = [item for item in diff["unchanged"] if item["check"].startswith("heading_anchors")]
        self.assertEqual(len(unchanged), 3)
        self.assertEqual(diff["changed"], [])
        self.assertEqual(diff["added"], [])

    def test_baseline_file_is_readonly_and_invalid_report_is_rejected(self):
        self.index("Home.md", "[[Missing]]")
        baseline = audit.audit(self.root)
        with tempfile.TemporaryDirectory() as external:
            path = Path(external) / "baseline.json"
            path.write_text(json.dumps(baseline), encoding="utf-8")
            original = path.read_bytes()
            comparison = audit.audit(self.root, baseline=path)["comparison"]
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(comparison["added"], [])
            self.assertEqual(comparison["resolved"], [])
            self.assertTrue(comparison["unchanged"])
        with self.assertRaisesRegex(ValueError, "Baseline"):
            audit.audit(self.root, baseline={"unrelated": True})


if __name__ == "__main__":
    unittest.main()
