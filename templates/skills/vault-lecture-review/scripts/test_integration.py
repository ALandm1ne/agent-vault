# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Regression checks using disposable repositories and lecture files, using the current interpreter or an explicit uv environment."""

from __future__ import annotations

import json
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import check_updates

COMPAT_ENTRY = Path(__file__).with_name("yanhekit_compat.py")
sys.path.insert(0, str(COMPAT_ENTRY.parent))
import yanhekit_compat

VAULT = Path(__file__).resolve().parents[4]
VENDOR = "vendor/yanhekit" if (VAULT / "installer/bootstrap.py").is_file() else check_updates.SUBMODULE
ENTRY = Path(os.environ.get(
    "YANHEKIT_ENTRY",
    str(VAULT / VENDOR / "skills/yanhekit/scripts/yanhekit.py"),
)).resolve()
UV = shutil.which("uv")
USE_UV = UV and os.getenv("YANHEKIT_TEST_UV") == "1"
HAS_UPSTREAM = ENTRY.is_file() and (USE_UV or all(importlib.util.find_spec(mod) for mod in (
    "bs4", "flask", "imageio_ffmpeg", "img2pdf", "keyring", "m3u8", "numpy", "pikepdf",
    "PIL", "Crypto", "requests", "tenacity")))
UPSTREAM = unittest.skipUnless(HAS_UPSTREAM, "Install YanheKit dependencies or set YANHEKIT_TEST_UV=1")
PYTHON = [sys.executable, "-B"]


def command_for(script):
    if USE_UV:
        return [UV, "run", "--python", sys.executable, str(script)]
    return [*PYTHON, str(script)]



ENV = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", PYTHONDONTWRITEBYTECODE="1")


def git(folder, *args):
    return subprocess.check_output(
        ["git", "-C", str(folder), *args], encoding="utf-8", stderr=subprocess.PIPE, env=ENV,
    ).strip()


def commit(folder, message):
    git(folder, "-c", "user.name=Integration Test", "-c", "user.email=test@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-m", message)


class UpdateChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sandbox = tempfile.TemporaryDirectory(prefix="yanhekit-git-test-")
        base = Path(cls.sandbox.name)
        cls.source, cls.vault = base / "upstream", base / "vault"
        cls.source.mkdir()
        cls.vault.mkdir()
        git(cls.source, "init", "-b", "main")
        entry = cls.source / "skills/yanhekit/scripts/yanhekit.py"
        entry.parent.mkdir(parents=True)
        entry.write_text("# test upstream entry\n", encoding="utf-8")
        git(cls.source, "add", ".")
        commit(cls.source, "first")
        cls.locked = git(cls.source, "rev-parse", "HEAD")
        entry.write_text("# updated test upstream entry\n", encoding="utf-8")
        git(cls.source, "add", ".")
        commit(cls.source, "second")
        cls.latest = git(cls.source, "rev-parse", "HEAD")
        git(cls.vault, "init")
        commit(cls.vault, "parent")
        git(cls.vault, "-c", "protocol.file.allow=always", "submodule", "add",
            str(cls.source), check_updates.SUBMODULE)
        cls.child = cls.vault / check_updates.SUBMODULE
        git(cls.child, "checkout", "--detach", cls.locked)
        git(cls.vault, "add", ".gitmodules", check_updates.SUBMODULE)
        commit(cls.vault, "pin submodule")

    @classmethod
    def tearDownClass(cls):
        cls.sandbox.cleanup()

    def state(self):
        return (
            git(self.vault, "rev-parse", "HEAD"),
            (self.vault / ".git/index").read_bytes(),
            git(self.vault, "status", "--porcelain"),
            git(self.child, "rev-parse", "HEAD"),
            git(self.child, "status", "--porcelain"),
        )

    def inspect_without_mutation(self, remote=None, failure=None):
        before = self.state()
        with patch.object(check_updates, "remote_main", return_value=remote, side_effect=failure):
            report = check_updates.inspect(self.vault)
        self.assertEqual(before, self.state())
        return report

    def test_current(self):
        report = self.inspect_without_mutation(remote=self.locked)
        self.assertEqual(report["status"], "current")
        self.assertEqual(report["committed_sha"], self.locked)
        self.assertTrue(report["usable"])

    def test_available_update(self):
        report = self.inspect_without_mutation(remote=self.latest)
        self.assertEqual(report["status"], "update_available")
        self.assertEqual(report["checkout_sha"], self.locked)
        self.assertTrue(report["compare_url"].endswith(f"{self.locked}...{self.latest}"))

    def test_network_failure(self):
        report = self.inspect_without_mutation(failure=subprocess.TimeoutExpired("git", 1))
        self.assertEqual(report["status"], "upstream_unconfirmed")
        self.assertTrue(report["usable"])

    def test_checkout_deviation(self):
        git(self.child, "checkout", "--detach", self.latest)
        try:
            report = self.inspect_without_mutation(remote=self.latest)
            self.assertFalse(report["usable"])
            self.assertEqual(report["locked_sha"], self.locked)
            self.assertEqual(report["checkout_sha"], self.latest)
            self.assertTrue(report["warnings"])
        finally:
            git(self.child, "checkout", "--detach", self.locked)

    def test_dirty_checkout(self):
        entry = self.child / "skills/yanhekit/scripts/yanhekit.py"
        original = entry.read_bytes()
        entry.write_bytes(original + b"# user change\n")
        try:
            report = self.inspect_without_mutation(remote=self.locked)
            self.assertTrue(report["dirty"])
            self.assertFalse(report["usable"])
            self.assertEqual(entry.read_bytes(), original + b"# user change\n")
        finally:
            entry.write_bytes(original)

    def test_missing_submodule_and_restore(self):
        git(self.vault, "submodule", "deinit", "--force", "--", check_updates.SUBMODULE)
        with patch.object(check_updates, "remote_main") as remote:
            report = check_updates.inspect(self.vault)
            self.assertEqual(report["status"], "not_initialized")
            self.assertFalse(report["usable"])
            remote.assert_not_called()
        git(self.vault, "-c", "protocol.file.allow=always", "submodule", "update",
            "--init", "--recursive", "--", check_updates.SUBMODULE)
        self.assertEqual(git(self.child, "rev-parse", "HEAD"), self.locked)


class UpstreamMaterials(unittest.TestCase):
    @unittest.skipUnless((VAULT / VENDOR / ".git").exists(), "Initialize YanheKit to check real gitlink")
    def test_real_gitlink_initializes_exact_pinned_version(self):
        locked = git(VAULT, "ls-files", "--stage", "--", VENDOR).split()[1]
        with tempfile.TemporaryDirectory(prefix="yanhekit-sync-test-") as temporary:
            parent = Path(temporary)
            git(parent, "init")
            (parent / ".gitmodules").write_bytes((VAULT / ".gitmodules").read_bytes())
            git(parent, "add", ".gitmodules")
            git(parent, "update-index", "--add", "--cacheinfo", f"160000,{locked},{VENDOR}")
            commit(parent, "test real vault gitlink")
            local_source = (VAULT / VENDOR).as_uri()
            git(parent, "-c", "protocol.file.allow=always", "-c",
                f"url.{local_source}.insteadOf={check_updates.UPSTREAM}",
                "submodule", "update", "--init", "--recursive", "--", VENDOR)
            child = parent / VENDOR
            self.assertEqual(git(child, "rev-parse", "HEAD"), locked)
            self.assertTrue((child / "skills/yanhekit/scripts/yanhekit.py").is_file())
            self.assertFalse(git(child, "status", "--porcelain"))

    @UPSTREAM
    def test_cli_query_and_status_with_v112_workspace(self):
        with tempfile.TemporaryDirectory(prefix="yanhekit-material-test-") as temporary:
            course = Path(temporary) / "course"
            lecture = course / "2026-10-20第1节"
            (lecture / ".cache").mkdir(parents=True)
            (lecture / "slides").mkdir()
            (lecture / ".cache/transcript.tsv").write_text(
                "start_s\tend_s\ttext\n0\t2\t课程简介\n150\t153\t作业第一题\n180\t182\t下课\n",
                encoding="utf-8",
            )
            (lecture / "slides/index.json").write_text(
                json.dumps([{"file": "001.jpg", "time_s": 0}, {"file": "002.jpg", "time_s": 120}]),
                encoding="utf-8",
            )
            (course / "course.json").write_text(json.dumps({
                "course_id": "123", "title": "测试课程", "teacher": "测试教师", "term": "2026-2027-1",
                "lectures": [{"id": lecture.name, "sub_id": "1", "duration_s": 200}],
            }), encoding="utf-8")
            command = command_for(ENTRY)
            status = subprocess.check_output(command + ["status", str(course)], encoding="utf-8", env=ENV)
            self.assertIn("transcript", status)
            result = subprocess.check_output(
                command + ["query", str(lecture), "--match", "作业",
                           "--start", "2:30", "--end", "2:35"], encoding="utf-8", env=ENV,
            )
            self.assertEqual(result.splitlines(), [lecture.parent.name + "/" + lecture.name + ": 3 segments",
                                                   "slides/002.jpg", "[00:02:30] 作业第一题"])
            (lecture / ".cache/transcript.tsv").write_text(
                "start_s\tend_s\ttext\n0\t1\t这次作\n1\t2\t嗯，业第一题\n3\t4\t下课\n",
                encoding="utf-8",
            )
            result = subprocess.check_output(
                command + ["query", str(lecture), "-m", "作业"], encoding="utf-8", env=ENV,
            )
            self.assertIn("[00:00:00] 这次作", result)
            self.assertIn("[00:00:01] 嗯，业第一题", result)
            self.assertNotIn("下课", result)
            (lecture / ".cache/transcript.tsv").unlink()
            result = subprocess.check_output(command + ["query", str(lecture)], encoding="utf-8", env=ENV)
            self.assertIn("no transcript", result)

    @UPSTREAM
    def test_cli_help_matches_online_fast_transcript_contract(self):
        command = command_for(ENTRY)
        download = subprocess.check_output(command + ["download", "--help"], encoding="utf-8", env=ENV)
        query = subprocess.check_output(command + ["query", "--help"], encoding="utf-8", env=ENV)
        self.assertNotIn("--fast-transcript", download)
        self.assertIn("--fast-transcript", query)
        self.assertIn("fetched online", query)

    @UPSTREAM
    def test_offline_frame_with_current_and_legacy_recordings(self):
        with tempfile.TemporaryDirectory(prefix="yanhekit-frame-test-") as temporary:
            lecture = Path(temporary) / "lecture"
            lecture.mkdir()
            video = lecture / "录播-教室.mp4"
            python = [UV, "run", "--python", sys.executable, "--with", "imageio-ffmpeg>=0.6", "python", "-B"] if USE_UV else PYTHON
            subprocess.run(
                [*python, "-c",
                 "import subprocess, sys; from imageio_ffmpeg import get_ffmpeg_exe; "
                 "subprocess.run([get_ffmpeg_exe(), '-v', 'error', '-f', 'lavfi', '-i', "
                 "'color=c=blue:s=160x90:r=2', '-t', '1', '-pix_fmt', 'yuv420p', sys.argv[1]], check=True)",
                 str(video)], check=True, env=ENV,
            )
            subprocess.run([*command_for(ENTRY), "frame", str(lecture), "0"],
                           check=True, capture_output=True, env=ENV)
            output = lecture / "frames/教室-00-00-00.jpg"
            self.assertTrue(output.read_bytes().startswith(b"\xff\xd8"))
            output.unlink()
            video.rename(lecture / "录播-教师.mp4")
            subprocess.run([*command_for(COMPAT_ENTRY), "frame", str(lecture), "0"],
                           check=True, capture_output=True, env=ENV)
            self.assertTrue(output.read_bytes().startswith(b"\xff\xd8"))

    def test_partial_coverage_and_untimed_slides(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            lecture = root / "first"
            (lecture / ".cache").mkdir(parents=True)
            (lecture / "slides").mkdir()
            (root / "course.json").write_text(json.dumps({"lectures": [{"id": "first"}, {"id": "missing"}]}))
            (lecture / ".cache/subtitles.tsv").write_text("start_s\tend_s\ttext\n1\t2\t示例\n", encoding="utf-8")
            (lecture / "slides/index.json").write_text('[{"file":"untimed.jpg"}]')
            for args in (["query", str(root), "--fast-transcript"], ["status", str(root)]):
                result = subprocess.check_output([*PYTHON, str(COMPAT_ENTRY), *args], encoding="utf-8",
                                                 env=dict(ENV, PYTHONIOENCODING="cp1252"))
                self.assertIn("1/2 lectures, missing: 1", result)
                self.assertNotIn("untimed.jpg", result)

    def test_fractional_frame_names_and_external_boundary(self):
        with tempfile.TemporaryDirectory() as folder:
            lecture = Path(folder).resolve()
            (lecture / "录播-屏幕.mp4").touch()

            def render(cmd, **kwargs):
                Path(cmd[-1]).write_text(cmd[cmd.index("-ss") + 1])

            with patch.object(yanhekit_compat, "ffmpeg_path", return_value="ffmpeg"), \
                 patch.object(yanhekit_compat.subprocess, "run", side_effect=render), \
                 patch("builtins.print"):
                with patch.object(yanhekit_compat, "VAULT", lecture), self.assertRaises(ValueError):
                    yanhekit_compat.frame(lecture, [12.2], "screen")
                self.assertFalse((lecture / "frames").exists())
                yanhekit_compat.frame(lecture, [12.2, 12.8, 13], "screen")
            for suffix, value in (("12.200", "12.200"), ("12.800", "12.800"), ("13", "13.000")):
                self.assertEqual((lecture / f"frames/屏幕-00-00-{suffix}.jpg").read_text(), value)

    def test_legacy_workspace_compatibility(self):
        with tempfile.TemporaryDirectory(prefix="yanhekit-compat-test-") as temporary:
            course = Path(temporary) / "course"
            lecture = course / "2026-10-20第1节"
            (lecture / ".cache").mkdir(parents=True)
            (lecture / "slides").mkdir()
            (lecture / ".cache/subtitles.tsv").write_text(
                "start_s\tend_s\ttext\n150\t153\t旧版作业\n",
                encoding="utf-8",
            )
            (lecture / "slides/index.json").write_text(
                json.dumps([{"file": "002.jpg", "time_s": 120}]), encoding="utf-8"
            )
            (lecture / "录播-教师.mp4").write_bytes(b"legacy recording")
            (course / "course.json").write_text(json.dumps({
                "course_id": "123", "title": "测试课程", "teacher": "测试教师", "term": "2026-2027-1",
                "lectures": [{"id": lecture.name, "sub_id": "1", "duration_s": 200}],
            }), encoding="utf-8")
            result = subprocess.check_output(
                [sys.executable, "-B", str(COMPAT_ENTRY), "query", str(lecture), "--source", "subtitles", "-m", "作业"],
                encoding="utf-8", env=ENV,
            )
            self.assertIn("slides/002.jpg", result)
            self.assertIn("[00:02:30] 旧版作业", result)
            self.assertEqual(yanhekit_compat.recording(lecture, "classroom"), lecture / "录播-教师.mp4")
            status = subprocess.check_output(
                [sys.executable, "-B", str(COMPAT_ENTRY), "status", str(course)], encoding="utf-8", env=ENV,
            )
            self.assertIn("fast transcript (1 segments)", status)
            cached = lecture / ".cache/fast-transcript.tsv"
            (lecture / ".cache/subtitles.tsv").rename(cached)
            original = cached.read_bytes()
            result = subprocess.check_output(
                [sys.executable, "-B", str(COMPAT_ENTRY), "query", str(lecture), "--fast-transcript", "-m", "作业"],
                encoding="utf-8", env=ENV,
            )
            self.assertIn("[00:02:30] 旧版作业", result)
            self.assertEqual(cached.read_bytes(), original)
            text_only = course / "旧文字稿课次"
            text_only.mkdir()
            (text_only / "文字稿.txt").write_text("[02:30] 旧版导出文字稿\n", encoding="utf-8")
            text_result = subprocess.check_output(
                [sys.executable, "-B", str(COMPAT_ENTRY), "query", str(text_only), "-m", "导出"],
                encoding="utf-8", env=ENV,
            )
            self.assertIn("[00:02:30] 旧版导出文字稿", text_result)

    def test_remote_response_validation(self):
        with patch.object(check_updates, "git", return_value="unexpected output"):
            with self.assertRaises(ValueError):
                check_updates.remote_main(VAULT, 1)


if __name__ == "__main__":
    unittest.main()
