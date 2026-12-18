# /// script
# requires-python = ">=3.11"
# dependencies = ["Pillow>=11"]
# ///
from pathlib import Path
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

try:
    from PIL import Image
except ModuleNotFoundError:
    Image = None

import lecture_assets
import review_dispatch as app


class ReviewDispatchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="yanhekit-review-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.vault = self.root / "vault"
        skill = self.vault / ".agents/skills/vault-slide-archive"
        for rel in ("scripts/review_dispatch.py", "scripts/lecture_assets.py", "scripts/review_artifacts.py",
                    "references/review.md"):
            (skill / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(Path(app.__file__).resolve().parents[1] / rel, skill / rel)
        self.script = str(skill / "scripts/review_dispatch.py")
        self.enterContext(patch.object(app, "VAULT", self.vault))
        self.enterContext(patch.object(lecture_assets, "VAULT", self.vault))
        self.enterContext(patch.object(app, "TRUSTED_FILES", {
            "artifact_helper": skill / "scripts/review_artifacts.py",
            "review_instructions": skill / "references/review.md",
        }))
        self.workspace = self.root / "prepared"
        (self.workspace / "slides").mkdir(parents=True)
        (self.workspace / "source").mkdir()
        for name in ("00001.jpg", "00002.jpg", "00003.jpg"):
            image = self.workspace / "slides" / name
            if Image:
                Image.new("RGB", (30, 20), "white").save(image)
            else:
                image.write_bytes(b"synthetic candidate")
        if not Image:
            # Non-rendering tests consume only paths and source-map order.
            (self.workspace / ".cache").mkdir()
            (self.workspace / ".cache/sheet.jpg").write_bytes(b"synthetic sheet")
        lecture_assets.write_json(self.workspace / "slides/index.json", [
            {"file": "00001.jpg", "time_s": 0},
            {"file": "00002.jpg", "time_s": 10},
            {"file": "00003.jpg", "time_s": 20},
        ])
        lecture_assets.write_json(self.workspace / "source-map.json", {
            "schema_version": 1,
            "source_directory": str(self.root / "source/Example/2026-10-19"),
            "timed": True,
            "source_type": "extractor",
            "assets": [{"file": f"{i:05}.jpg"} for i in (1, 2, 3)],
            "events": [],
        })
        lecture_assets.write_json(self.workspace / "source/timeline.json", {
            "version": 1, "events": [], "resolutions": {},
        })

    def test_manifest_discovers_index_and_keeps_parent_input_small(self):
        result = app.build_manifest(self.workspace)
        self.assertEqual(result["schema"], app.MANIFEST_SCHEMA)
        self.assertEqual(result["lecture"], "2026-10-19")
        self.assertEqual(result["candidate_image_count"], 3)
        self.assertEqual(result["slides_index"], str((self.workspace / "slides/index.json").resolve()))
        self.assertEqual(result["source_map"], str((self.workspace / "source-map.json").resolve()))
        self.assertEqual(result["timeline"], str((self.workspace / "source/timeline.json").resolve()))
        serialized = (self.workspace / "review-manifest.v1.json").read_text(encoding="utf-8")
        self.assertNotIn("00001.jpg", serialized)
        self.assertNotIn("录播-屏幕.mp4", serialized)
        self.assertNotIn("stdout.jsonl", serialized)

    def test_trusted_helpers_and_exact_write_scope(self):
        manifest = app.build_manifest(self.workspace)
        for field in ("artifact_helper", "review_instructions"):
            expected = Path(manifest[field])
            self.assertTrue(expected.is_relative_to(Path(self.script).parents[1]))
            for path in ("", manifest["source_map"]):
                with self.assertRaisesRegex(ValueError, "Untrusted"):
                    app.validate_manifest({**manifest, field: path})
        scope = manifest["write_scope"]
        for changed in (scope[:-1], scope + [manifest["source_map"]], scope + scope[:1]):
            with self.assertRaisesRegex(ValueError, "write_scope"):
                app.validate_manifest(dict(manifest, write_scope=changed))
        with self.assertRaisesRegex(ValueError, "conflict"):
            app.validate_manifest(dict(manifest, report=manifest["source_map"],
                                       write_scope=scope[:-1] + [manifest["source_map"]]))

    def test_manifest_rejects_missing_timeline(self):
        (self.workspace / "source/timeline.json").unlink()
        with self.assertRaisesRegex(ValueError, "timeline"):
            app.build_manifest(self.workspace)

    def test_platform_manifest_uses_source_order_without_native_timeline(self):
        source_map = self.workspace / "source-map.json"
        data = lecture_assets.read_json(source_map)
        data.update(source_type="yanhekit-platform", timed=False)
        lecture_assets.write_json(source_map, data)
        (self.workspace / "source/timeline.json").unlink()
        (self.workspace / "slides/index.json").unlink()
        manifest = app.build_manifest(self.workspace)
        self.assertIsNone(manifest["slides_index"])
        self.assertIsNone(manifest["timeline"])
        self.assertEqual(manifest["candidate_image_count"], 3)
        self.assertTrue(app.validate_manifest(manifest)["valid"])
        self.assertFalse((self.workspace / "slides/index.json").exists())

    def test_source_map_and_timed_index_must_agree(self):
        index = self.workspace / "slides/index.json"
        lecture_assets.write_json(index, lecture_assets.read_json(index)[::-1])
        with self.assertRaisesRegex(ValueError, "source-map order"):
            app.build_manifest(self.workspace)

    @unittest.skipUnless(Image, "Pillow required for contact-sheet generation")
    def test_compact_manifest_and_labelled_sheets_reuse_without_overwriting_legacy(self):
        m = app.build_manifest(self.workspace)
        self.assertTrue(m["contact_sheets"])
        self.assertTrue(all(Path(f).is_file() for f in m["contact_sheets"]))
        self.assertEqual(m, app.build_manifest(self.workspace))
        old = lecture_assets.read_json(m["manifest"])
        old.pop("page_selection")
        lecture_assets.write_json(m["manifest"], old)
        before = Path(m["manifest"]).read_bytes()
        with self.assertRaisesRegex(ValueError, "Existing manifest differs"):
            app.build_manifest(self.workspace)
        self.assertEqual(Path(m["manifest"]).read_bytes(), before)

    def test_cli_save_model_and_changed_catalog(self):
        catalog = self.root / "models.json"
        models = [{"model": "review-one", "capabilities": list(app.CAPABILITIES)}]
        lecture_assets.write_json(catalog, models)
        command = [sys.executable, "-B", self.script]
        args = ["--catalog", str(catalog)]
        saved = subprocess.check_output(command + ["save-model", "--model", "review-one", *args], cwd=self.root)
        self.assertEqual(json.loads(saved)["known_models_snapshot"], ["review-one"])
        self.assertEqual(json.loads(subprocess.check_output(command + ["route", *args]))["status"], "selected")
        lecture_assets.write_json(catalog, models + [{"model": "new-text"}])
        changed = subprocess.run(command + ["route", *args], capture_output=True)
        self.assertEqual(changed.returncode, 2)
        self.assertEqual(json.loads(changed.stdout)["status"], "model_list_changed")

    def test_catalog_changes_require_confirmation_and_explicit_persistence(self):
        vault = self.vault
        path = vault / app.VAULT_CONFIG_REL
        lecture_assets.write_json(path, {"paths": {"vault_root": str(vault)}})
        catalog = [{"model": name, "cost_rank": rank, "capabilities": list(app.CAPABILITIES)}
                   for name, rank in (("flash", 0), ("fixture-heavy", 5), ("fixture-light", 1), ("MINI", 0))]
        route = app.select_reviewer(catalog, vault_root=vault)
        self.assertEqual(route["status"], "needs_model_selection")
        self.assertTrue(route["paused"])
        self.assertEqual(route["candidate_models"], ["fixture-light", "fixture-heavy"])
        self.assertIsNone(route["saved_model"])
        for name in ("flash", "PRO", "mini", "lite", "auto", "default", "inherit", "flash_lite"):
            for result in (app.select_reviewer(catalog, configured_model=name, vault_root=vault),
                           app.save_model(name, catalog, vault)):
                self.assertEqual(result["status"], "routing_mismatch")
                self.assertTrue(result["paused"])
        self.assertNotIn("models", lecture_assets.read_json(path))
        self.assertEqual(app.save_model("fixture-heavy", catalog, vault)["status"], "saved")
        data = lecture_assets.read_json(path)
        self.assertEqual(data["paths"]["vault_root"], str(vault))
        self.assertEqual(data["models"]["known_models_snapshot"], ["fixture-heavy", "fixture-light"])
        route = app.select_reviewer([*reversed(catalog), catalog[1]], vault_root=vault)
        self.assertEqual(route["requested_model"], "fixture-heavy")
        changed = app.select_reviewer([catalog[2], {"model": "new-text"}], vault_root=vault)
        self.assertEqual(changed["status"], "model_list_changed")
        self.assertTrue(changed["paused"])
        self.assertEqual(changed["saved_model"], "fixture-heavy")
        self.assertEqual(changed["snapshot_diff"], {"removed": ["fixture-heavy"], "added": ["new-text"]})
        catalog[1]["role"] = "parent"
        self.assertEqual(app.select_reviewer(catalog, vault_root=vault)["status"], "model_list_changed")
        self.assertEqual(lecture_assets.read_json(path), data)

    def test_malformed_config_never_falls_back(self):
        file = self.root / app.VAULT_CONFIG_REL
        file.parent.mkdir()
        for invalid in ("{", "[]", '{"models":[]}', '{"models":{"known_models_snapshot":1}}'):
            file.write_text(invalid, encoding="utf-8")
            with self.assertRaises(ValueError):
                app.select_reviewer([], vault_root=self.root)
            with self.assertRaises(ValueError):
                app.save_model("vision-fixture", [], self.root)
            self.assertEqual(file.read_text(encoding="utf-8"), invalid)

    def test_configured_model_is_honored_with_or_without_catalog(self):
        direct = app.select_reviewer(None, configured_model="example-heavy")
        self.assertEqual(direct["status"], "selected")
        self.assertEqual(direct["mode"], "configured")
        self.assertEqual(direct["requested_model"], "example-heavy")

        checked = app.select_reviewer([
            {"model": "example-light", "cost_rank": 2, "capabilities": list(app.CAPABILITIES)},
            {"model": "fixture-vision", "cost_rank": 1, "capabilities": list(app.CAPABILITIES)},
        ], configured_model="example-light")
        self.assertEqual(checked["status"], "selected")
        self.assertEqual(checked["requested_model"], "example-light")

    def test_parent_only_and_missing_capabilities_pause_fail_closed(self):
        route = app.select_reviewer([
            {"model": "parent-pro", "cost_rank": 0, "capabilities": list(app.CAPABILITIES), "role": "parent"},
            {"model": "text-only-fast", "cost_rank": 1, "capabilities": ["workspace-write"]},
            {"model": "vision-readonly", "cost_rank": 1, "capabilities": ["vision"]},
        ], configured_model="parent-pro")
        self.assertEqual(route["status"], "routing_mismatch")
        self.assertTrue(route["paused"])

    def test_effective_model_mismatch_is_recorded(self):
        manifest = app.build_manifest(self.workspace)
        request = app.create_dispatch_request(manifest, [
            {"model": "fixture-vision", "cost_rank": 1, "capabilities": list(app.CAPABILITIES)},
        ], configured_model="fixture-vision", parent_thread_id="parent-1", dispatch_id="dispatch-1")
        result = app.dispatch_reviewer(request, lambda _: {
            "reviewer_thread_id": "reviewer-1",
            "effective_model": "parent-pro",
            "fresh_input_tokens": 10,
            "cached_input_tokens": 20,
            "output_tokens": 30,
        })
        self.assertEqual(result["status"], "routing_mismatch")
        self.assertTrue(result["paused"])
        self.assertEqual(result["requested_model"], "fixture-vision")
        self.assertEqual(result["effective_model"], "parent-pro")
        record = app.append_dispatch_log(self.root / "dispatch.jsonl", result)
        self.assertEqual(record["effective_model"], "parent-pro")
        self.assertEqual(record["status"], "routing_mismatch")

    def test_dispatch_cli_saves_full_request_but_prints_summary(self):
        manifest = app.build_manifest(self.workspace)
        catalog = self.root / "catalog.json"
        output = self.workspace / "request.json"
        lecture_assets.write_json(catalog, [
            {"model": "fixture-vision", "cost_rank": 1, "capabilities": list(app.CAPABILITIES)},
        ])
        command = [sys.executable, "-B", self.script, "dispatch-request",
                   "--manifest", manifest["manifest"], "--catalog", str(catalog), "--model", "fixture-vision", "--output", str(output)]
        summary = json.loads(subprocess.check_output(command, encoding="utf-8"))
        request = lecture_assets.read_json(output)
        self.assertEqual(summary["status"], "ready")
        self.assertEqual(summary["request"], str(output.resolve()))
        self.assertNotIn("prompt", summary)
        self.assertTrue(request["prompt"])
        received = []

        def invoke(payload):
            received.append(payload)
            return {"reviewer_thread_id": "reviewer-1", "effective_model": payload["requested_model"]}

        result = app.dispatch_reviewer(request, invoke)
        self.assertEqual(received[0]["fork_turns"], "none")
        self.assertEqual(app.dispatch_log_record(result)["fork_turns"], "none")
        full = json.loads(subprocess.check_output(command + ["--full-output"], encoding="utf-8"))
        self.assertEqual(full, lecture_assets.read_json(output))

    def test_dispatch_cli_summary_preserves_routing_failure_and_pause(self):
        manifest = app.build_manifest(self.workspace)
        catalog = self.root / "catalog.json"
        lecture_assets.write_json(catalog, [])
        result = subprocess.run(
            [sys.executable, "-B", self.script, "dispatch-request",
             "--manifest", manifest["manifest"], "--catalog", str(catalog), "--model", "",
             "--output", str(self.workspace / "request.json")],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(result.returncode, 2)
        summary = json.loads(result.stdout)
        self.assertEqual(summary["status"], "needs_model_selection")
        self.assertFalse((self.workspace / "request.json").exists())
        self.assertTrue(summary["paused"])
        self.assertTrue(summary["reason"])

    def test_cli_output_guard_overwrite_and_pause(self):
        manifest = app.build_manifest(self.workspace)
        command = [sys.executable, "-B", self.script, "dispatch-request", "--manifest", manifest["manifest"]]
        output = self.workspace / "request.json"
        for value in ("../outside.json", "request.txt", "Manifest.json", "review.json",
                      "page-map.json", "report.md", "source-map.json", "source/timeline.json",
                      "slides/index.json", manifest["manifest"], manifest["report"], manifest["review_json"]):
            destination = self.workspace / value
            before = destination.read_bytes() if destination.is_file() else None
            proc = subprocess.run(command + ["--model", "example-model", "--output", str(destination), "--overwrite"],
                                  cwd=self.root, capture_output=True)
            self.assertEqual(proc.returncode, 2, value)
            self.assertEqual(destination.read_bytes() if destination.is_file() else None, before)
        command.extend(["--output", str(output)])
        output.write_bytes(b"{}")
        for args in (["--model", "example-model"], ["--model", "flash", "--overwrite"], ["--overwrite"]):
            proc = subprocess.run(command + args, capture_output=True, cwd=self.root)
            self.assertEqual(proc.returncode, 2)
            self.assertEqual(output.read_bytes(), b"{}")
        good = command + ["--model", "example-model"]
        subprocess.check_output(good + ["--overwrite"], cwd=self.root)
        original = output.read_bytes()
        subprocess.check_output(good, cwd=self.root)
        self.assertEqual(output.read_bytes(), original)

    def test_report_validation_rejects_mismatched_effective_model(self):
        report = {
            "schema": app.REPORT_SCHEMA,
            "status": "pass",
            "requested_model": "fixture-vision",
            "effective_model": "parent-pro",
            "candidate_count": 3,
            "kept_count": 3,
            "removed_count": 0,
            "pdf_pages": 3,
            "uncertain_pages": [],
            "blocking_findings": [],
            "artifacts": {"pdf": str(self.root / "out.pdf"), "review": str(self.root / "review.json")},
        }
        with self.assertRaisesRegex(ValueError, "routing mismatch"):
            app.validate_report(report, require_artifacts=False)

    def test_report_validation_accepts_pass_with_artifacts(self):
        pdf = self.root / "out.pdf"
        review = self.root / "review.json"
        pdf.write_bytes(b"pdf")
        review.write_text("{}", encoding="utf-8")
        report = {
            "schema": app.REPORT_SCHEMA,
            "status": "pass",
            "requested_model": "example-light",
            "effective_model": "example-light",
            "candidate_count": 3,
            "kept_count": 3,
            "removed_count": 0,
            "pdf_pages": 3,
            "uncertain_pages": [],
            "blocking_findings": [],
            "artifacts": {"pdf": str(pdf), "review": str(review)},
        }
        self.assertEqual(app.validate_report(report)["status"], "pass")

    def test_report_validation_accepts_fail_closed_without_a_model(self):
        report = {
            "schema": app.REPORT_SCHEMA,
            "status": "routing_mismatch",
            "requested_model": None,
            "effective_model": None,
            "candidate_count": 3,
            "kept_count": 0,
            "removed_count": 0,
            "pdf_pages": 0,
            "uncertain_pages": [],
            "blocking_findings": ["No eligible reviewer"],
            "artifacts": {"pdf": str(self.root / "missing.pdf"), "review": str(self.root / "missing.json")},
        }
        result = app.validate_report(report, require_artifacts=False)
        self.assertEqual(result["status"], "routing_mismatch")
        self.assertEqual(result["blocking_finding_count"], 1)
        self.assertEqual(result["uncertain_page_count"], 0)


if __name__ == "__main__":
    unittest.main()
