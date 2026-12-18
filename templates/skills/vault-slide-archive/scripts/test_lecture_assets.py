# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Contract and failure tests; all fixtures remain in system temporary directories."""
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import lecture_assets as app


class AssetsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="lecture-assets-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.source = self.root / "中文 materials"
        self.source.mkdir()
        self.output = self.root / "review output"

    def image(self, name):
        path = self.source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fixture image " + name.encode())

    def timeline(self):
        self.image("frame.png")
        app.write_json(self.source / "timeline.json", {
            "version": 1,
            "events": [{"id": str(i), "changeAt": i * 10, "confirmedAt": i * 10 + 1,
                        "initialFile": f"capture{i}.png"} for i in (2, 0, 1)],
            "resolutions": {"0": {"state": "canonical", "file": "frame.png"},
                            "1": {"state": "gap", "gapReason": "missing stable frame"},
                            "2": {"state": "duplicate", "duplicateOf": "frame.png"}}})

    def workspace(self):
        for name in ("1.png", "2.png", "10.png"):
            self.image(name)
        return Path(app.prepare(self.source, self.output)["workspace"])

    def review(self):
        return {"kept": ["00002.png", "00003.png"],
                "removed": [{"file": "00001.png", "kind": "covered", "covered_by": "00002.png", "reason": "Full formula preserved"}],
                "uncertain": [], "main_review": {"status": "complete", "source_coverage": {"status": "checked", "evidence": ["fixture source"], "unresolved": []}, "checks": [
                    {"kind": kind, "evidence": ["fixture"], "result": "checked"}
                    for kind in ("merges", "boundaries", "formulas")]}}

    def validate(self, workspace, review):
        file = self.root / "review.json"
        app.write_json(file, review)
        return app.validate_review(workspace, file)

    def test_output_precedence_and_external_boundary(self):
        vault = self.root / "vault"
        (vault / ".agents").mkdir(parents=True)
        config = vault / ".agents/vault-local.json"
        with patch.object(app, "VAULT", vault), patch.dict(app.os.environ, {}, clear=True):
            for key in ("autoslides_dir", "slide_review_dir", "yanhekit_workspace"):
                app.write_json(config, {"paths": {key: str(self.output)}})
                self.assertEqual(app.external_dir(key), self.output)
                with patch.dict(app.os.environ, {key.upper(): str(self.root / "env")}):
                    self.assertEqual(app.external_dir(key), self.root / "env")
                    self.assertEqual(app.external_dir(key, self.source), self.source)
                    with self.assertRaises(ValueError):
                        app.external_dir(key, vault / "unsafe")
                for bad in (vault, vault.parent, vault / "inside", "relative"):
                    app.write_json(config, {"paths": {key: str(bad)}})
                    with self.assertRaises(ValueError):
                        app.external_dir(key)
            config.write_text("{", encoding="utf-8")
            with self.assertRaises(ValueError):
                app.external_dir("slide_review_dir")

    def test_extractor_portable_and_installed_fallbacks(self):
        installed = self.root / "Program Files (x86)" / "AutoSlides Extractor" / "AutoSlidesExtractor.exe"
        portable = self.root / "VaultTools/AutoSlidesExtractor/2.0.0/a/AutoSlidesExtractor.exe"
        installed.parent.mkdir(parents=True)
        installed.touch()
        env = {"LOCALAPPDATA": str(self.root), "ProgramFiles(x86)": str(installed.parent.parent)}
        with patch.dict(app.os.environ, env, clear=True), patch.object(app.shutil, "which", return_value=None):
            self.assertEqual(app.find_extractor(), installed.resolve())
            portable.parent.mkdir(parents=True)
            portable.touch()
            self.assertEqual(app.find_extractor(), portable.resolve())
            other = portable.parent.parent / "b" / portable.name
            other.parent.mkdir()
            other.touch()
            with self.assertRaisesRegex(ValueError, "Set --extractor"):
                app.find_extractor()

    def test_timeline_preserves_gap_revisit_raw_and_order(self):
        self.timeline()
        for source in ("autoslides", "extractor"):
            result = app.prepare(self.source, self.output, source)
            workspace = Path(result["workspace"])
            mapping = app.read_json(workspace / "source-map.json")
            self.assertEqual([e["state"] for e in mapping["events"]], ["canonical", "gap", "duplicate"])
            self.assertEqual([e["end_s"] for e in mapping["events"]], [10, 20, None])
            self.assertIsNone(mapping["events"][1]["asset_id"])
            self.assertEqual(mapping["events"][0]["asset_id"], mapping["events"][2]["asset_id"])
            self.assertEqual(app.digest(self.source / "timeline.json"), app.digest(workspace / "source/timeline.json"))

    def test_yanhekit_index_and_repeated_image(self):
        self.image("slides/原图 1.jpg")
        app.write_json(self.source / "slides/index.json", [{"file": "原图 1.jpg", "time_s": t} for t in (20, 0)])
        result = app.prepare(self.source, self.output, "yanhekit")
        mapping = app.read_json(Path(result["workspace"]) / "source-map.json")
        self.assertEqual(mapping["source_type"], "yanhekit-platform")
        self.assertEqual(len(mapping["assets"]), 1)
        self.assertEqual([e["time_s"] for e in mapping["events"]], [0, 20])

    def test_yanhekit_video_source_is_distinct_from_platform_images(self):
        self.image("slides/001.jpg")
        (self.source / "录播-屏幕.mp4").write_bytes(b"screen recording")
        (self.source / ".cache").mkdir()
        app.write_json(self.source / "slides/index.json", [{"file": "001.jpg", "time_s": 12}])
        app.write_json(self.source / ".cache/slide-source.json", {
            "source": "yanhekit-video", "view": "screen", "upstream": "c181182"
        })
        result = app.prepare(self.source, self.output, "auto")
        mapping = app.read_json(Path(result["workspace"]) / "source-map.json")
        self.assertEqual(mapping["source_type"], "yanhekit-video")
        self.assertEqual(mapping["events"][0]["id"], "video-1")
        self.assertTrue((Path(result["workspace"]) / "source/slide-source.json").is_file())

    def test_no_timestamp_does_not_fabricate_index(self):
        workspace = self.workspace()
        mapping = app.read_json(workspace / "source-map.json")
        self.assertFalse(mapping["timed"])
        self.assertFalse((workspace / "slides/index.json").exists())
        self.assertEqual([a["source_file"] for a in mapping["assets"]], ["1.png", "2.png", "10.png"])

    def test_partial_platform_times_preserve_order_and_only_real_times(self):
        for name in ('z.png', 'a.png'):
            self.image('slides/'+name)
        app.write_json(self.source/'slides/index.json', [
            {'file':'z.png'}, {'file':'a.png', 'time_s':9}, {'file':'z.png', 'time_s':14}])
        w = Path(app.prepare(self.source, self.output, 'yanhekit-platform')['workspace'])
        mapping = app.read_json(w/'source-map.json')
        self.assertFalse(mapping['timed'])
        self.assertFalse((w/'slides/index.json').exists())
        self.assertEqual([e['time_s'] for e in mapping['events']], [None,9,14])
        self.assertEqual([a['source_file'] for a in mapping['assets']], ['slides/z.png','slides/a.png'])

    def test_missing_image_fails_before_success(self):
        self.timeline()
        (self.source / "frame.png").unlink()
        with self.assertRaisesRegex(ValueError, "Missing source"):
            app.prepare(self.source, self.output)
        self.assertFalse(self.output.exists())

    def test_reuse_changed_input_and_tampered_output(self):
        workspace = self.workspace()
        self.assertTrue(app.prepare(self.source, self.output)["reused"])
        (workspace / "slides/00001.png").write_bytes(b"changed")
        second = app.prepare(self.source, self.output)
        self.assertFalse(second["reused"])
        self.assertNotEqual(str(workspace), second["workspace"])
        (self.source / "1.png").write_bytes(b"new source")
        third = app.prepare(self.source, self.output)
        self.assertNotEqual(second["workspace"], third["workspace"])

    def test_reject_vault_and_nested_output(self):
        for target in (app.VAULT, app.VAULT / ".agents/vendor/yanhekit/output", app.VAULT.parent):
            with self.assertRaises(ValueError):
                app.external(target)
        with self.assertRaises(ValueError):
            app.prepare(self.source, self.source / "output")

    def test_escape_source_and_invalid_times(self):
        (self.root / "outside.png").write_bytes(b"x")
        with self.assertRaises(ValueError):
            app.source_file(self.source, "../outside.png")
        for value in (-1, float("inf"), float("nan"), True, "10"):
            with self.assertRaises(ValueError):
                app.seconds(value)

    def test_review_coverage_reasons_and_direct_targets(self):
        workspace = self.workspace()
        self.assertTrue(self.validate(workspace, self.review())["ready"])
        for mutate in (
            lambda r: r["kept"].pop(),
            lambda r: r["kept"].append("00002.png"),
            lambda r: r["removed"][0].update(covered_by="00001.png"),
            lambda r: r["removed"][0].update(reason=""),
            lambda r: r.pop("main_review"),
            lambda r: r["main_review"]["source_coverage"].update(unresolved=["missing animated demonstration"]),
        ):
            review = self.review()
            mutate(review)
            self.assertFalse(self.validate(workspace, review)["ready"])

    def test_uncertainty_needs_evidence_recheck_and_retention(self):
        workspace = self.workspace()
        review = self.review()
        review["uncertain"] = [{"file": "00002.png", "reason": "small formula"}]
        self.assertFalse(self.validate(workspace, review)["valid"])
        review["uncertain"][0]["evidence"] = ["00002.png original"]
        self.assertFalse(self.validate(workspace, review)["ready"])
        review["uncertain"][0].update(resolution="retained_after_recheck", recheck="Original checked; retain conservative state")
        self.assertTrue(self.validate(workspace, review)["ready"])
        review["uncertain"][0]["file"] = "00001.png"
        self.assertFalse(self.validate(workspace, review)["ready"])

    def test_delegated_review_ready_without_duplicate_main_review(self):
        workspace = self.workspace()
        review = self.review()
        review["visual_review"] = review.pop("main_review")
        review["visual_review"]["reviewer"] = "fixture-vision"
        self.assertTrue(self.validate(workspace, review)["ready"])
        review["visual_review"]["source_coverage"]["unresolved"] = ["missing formula"]
        self.assertFalse(self.validate(workspace, review)["ready"])

    def test_incomplete_visual_review_cannot_fall_back_to_legacy(self):
        workspace = self.workspace()
        review = self.review()
        review["visual_review"] = {}
        self.assertFalse(self.validate(workspace, review)["ready"])
        review["visual_review"] = dict(review["main_review"])
        self.assertFalse(self.validate(workspace, review)["ready"])

    def test_changed_or_missing_staged_image(self):
        workspace = self.workspace()
        (workspace / "slides/00002.png").unlink()
        self.assertFalse(self.validate(workspace, self.review())["ready"])

    def test_missing_tool_and_bad_cli(self):
        with self.assertRaisesRegex(ValueError, "Extractor not found"):
            app.find_extractor(self.root / "absent.exe")
        result = subprocess.run([__import__("sys").executable, "-B", app.__file__, "extract", "--unknown"], capture_output=True)
        self.assertNotEqual(result.returncode, 0)

    def test_extract_failure_cancel_and_retry(self):
        video = self.root / "input.mp4"
        video.write_bytes(b"video")
        binary = self.root / "extractor.exe"
        binary.write_bytes(b"exe")
        for failure, state in ((RuntimeError("tool failed"), "failed"), (KeyboardInterrupt(), "cancelled")):
            child = Mock()
            child.wait.side_effect = [failure, 0]
            child.poll.return_value = None
            with patch.object(app.subprocess, "run", return_value=Mock(stdout="Extractor test")), patch.object(app.subprocess, "Popen", return_value=child):
                with self.assertRaises(type(failure)):
                    app.extract(video, self.output, binary)
            records = sorted(self.output.glob("*/run.json"), key=lambda p: p.stat().st_mtime_ns)
            self.assertEqual(app.read_json(records[-1])["status"], state)
            self.assertTrue((records[-1].parent / "stderr.log").exists())
            child.terminate.assert_called_once()
        self.assertEqual(len(list(self.output.glob("*/run.json"))), 2)

    def test_prepare_interruption_keeps_incomplete_state(self):
        self.image("1.png")
        with patch.object(app.shutil, "copyfile", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                app.prepare(self.source, self.output)
        record = app.read_json(next(self.output.glob("*/run.json")))
        self.assertEqual(record["status"], "cancelled")
        self.assertFalse(app.prepare(self.source, self.output)["reused"])

    def test_parameter_change_creates_new_run(self):
        first, _, _ = app.new_run(self.output, "extract", {"video": "same", "options": ["a"]})
        second, _, _ = app.new_run(self.output, "extract", {"video": "same", "options": ["b"]})
        self.assertNotEqual(first, second)

    def test_exit_zero_without_timeline_is_failure(self):
        video, binary = self.root / "input.mp4", self.root / "tool.exe"
        video.write_bytes(b"v")
        binary.write_bytes(b"e")
        child = Mock()
        child.wait.return_value = 0
        child.poll.return_value = 0
        with patch.object(app.subprocess, "run", return_value=Mock(stdout="test version")), patch.object(app.subprocess, "Popen", return_value=child):
            with self.assertRaisesRegex(ValueError, "timeline"):
                app.extract(video, self.output, binary)
        self.assertEqual(app.read_json(next(self.output.glob("*/run.json")))["status"], "failed")


if __name__ == "__main__":
    unittest.main()
