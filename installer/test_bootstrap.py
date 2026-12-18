"""Regression tests use disposable vaults, Git worktrees and synthetic records."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from installer import bootstrap as app


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def git(path, *args):
    return app._run(["git", "-C", str(path), *args]).stdout.strip()


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.target = self.root / "知识库"
        self.downloads = self.root / "Downloads"
        self.cfg = dict(target_dir=f'"{self.target}"', downloads_dir=str(self.downloads),
                        semester="2026-2027-1", week1_monday="2026-08-31", optional_skills=[])

    def test_strict_inputs_before_writes(self):
        cases = {"semester": ["..", "a/b", "A\\b", "_term", "学期", "t"*33, "x\n", "", 1, "CON"],
                 "preset": ["../bit", "bit/.", "bit\\..", " bit", ".", "unknown", None],
                 "week1_monday": ["2026-09-01", "2026-02-30", None],
                 "courses": ["all", [{}], [{"name": "A", "slots": "x"}]],
                 "timetable": [[], {"schedule": [1]}, {"schedule": [{"course_name": "X", "periods": {}}]}, {"notes": 2}, {"adjustments": {}}],
                 "optional_skills": [["unsupported"], "bad"],
                 "overwrite_target": ["yes", 1, None],
                 "visual_reviewer_model": ["flash", "FLASH_LITE", "auto", "Pro", "mini", "inherit", 1]}
        for key, values in cases.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(app.BootstrapError):
                    app.bootstrap_vault({**self.cfg, key: value})
        with patch.object(app.shutil, "which", return_value=None), self.assertRaisesRegex(app.BootstrapError, "Git"):
            app.bootstrap_vault(self.cfg)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_existing_target_and_regular_files_rejected(self):
        self.target.mkdir()
        with self.assertRaises(app.BootstrapError):
            app.bootstrap_vault(self.cfg)
        file = self.root / "file"
        file.write_bytes(b"intact")
        for key in ("target_dir", "downloads_dir", "cache_dir", "yanhekit_workspace", "autoslides_dir",
                    "slide_review_dir", "backups_dir"):
            for path in (file, file / "child"):
                with self.subTest(key=key), self.assertRaises(app.BootstrapError):
                    app._resolve_paths({**self.cfg, "target_dir": str(self.root / "new"), key: str(path)})
        self.assertEqual(file.read_bytes(), b"intact")
        self.assertIsNone(app._pick_available_vault_path(file))

    def test_repository_collision_and_external_paths(self):
        repo = self.downloads / ("agent-vault" if os.name == "nt" else "Agent-Vault")
        repo.mkdir(parents=True)
        with patch.object(app, "REPO_ROOT", repo):
            paths = app._resolve_paths(self.cfg)
            self.assertEqual(paths["cache_dir"], self.downloads / "Agent-Vault-Cache")
            self.assertEqual(paths["backups_dir"], paths["cache_dir"] / "Backups")
            paths["cache_dir"].mkdir()
            (self.downloads / "Agent-Vault-Cache-2").touch()
            self.assertEqual(app._resolve_paths(self.cfg)["cache_dir"].name, "Agent-Vault-Cache-3")
            custom = self.root / "manual"
            self.assertEqual(app._resolve_paths(dict(self.cfg, backups_dir=str(custom)))["backups_dir"], custom)
            for key in ("downloads_dir", "cache_dir", "yanhekit_workspace", "autoslides_dir",
                        "slide_review_dir", "backups_dir"):
                bad = [repo, repo / "bad", self.target, self.target / "bad", self.root]
                if key != "downloads_dir":
                    bad.append(repo.parent)
                for path in bad:
                    with self.subTest(key=key, path=path), self.assertRaises(app.BootstrapError):
                        app._resolve_paths({**self.cfg, key: str(path)})

    def test_probe_exhaustion(self):
        for name in ("Obsidian Vault", "Agent-Vault", "My-Agent-Vault", *(f"Agent-Vault-{n}" for n in range(2, 100))):
            (self.root / name).mkdir()
        self.assertIsNone(app._pick_available_vault_path(self.root))
        self.downloads.touch()
        with patch.object(app, "_default_documents_dir", return_value=self.root), \
             patch.object(app, "_default_downloads_dir", return_value=self.downloads), \
             patch.object(Path, "home", return_value=self.root):
            self.assertNotIn(self.downloads.as_posix(), app.probe_os_paths()["downloads_dir_candidates"])

    def test_probe_cli_with_cp1252_pipe(self):
        # Stub OS discovery in the child so the CLI only probes synthetic directories.
        code = """from installer import bootstrap as b
from pathlib import Path
import sys
root = Path(sys.argv[1]).parent
Path.home = lambda: root
b._default_documents_dir = lambda: root
b._default_downloads_dir = lambda: root / 'Downloads'
raise SystemExit(b.main(['--probe-paths', '--target-dir', sys.argv[1]]))"""
        for valid in (True, False):
            if not valid:
                self.target.touch()
            proc = subprocess.run([sys.executable, "-B", "-c", code, str(self.target)], cwd=ROOT,
                                  capture_output=True, check=True, env=dict(os.environ, PYTHONIOENCODING="cp1252"))
            result = json.loads(proc.stdout.decode("utf-8"))
            self.assertEqual(result["target_valid"], valid)
            self.assertEqual(result["target_error"] is None, valid)
        proc = subprocess.run([sys.executable, "-B", str(ROOT / "installer/bootstrap.py"), "--config", str(self.target / "无法读取")],
                              capture_output=True, env=dict(os.environ, PYTHONIOENCODING="cp1252"))
        self.assertEqual(proc.returncode, 2)
        self.assertIn("无法读取", json.loads(proc.stderr.decode("utf-8"))["message"])

    def test_slug_collisions_and_windows_devices(self):
        names = ["Math", "math", "CON", "AUX", "nul", "cOm1", "lpt9.txt", "Prn", "a"*88, "A"*70]
        courses = app._normalize_courses({"courses": [dict(name="Example", domain="AUX", slug=x) for x in names]})
        self.assertEqual(courses[1]["slug"], "math-2")
        self.assertEqual(len({c["rel_dir"].casefold() for c in courses}), len(names))
        for course in courses:
            for field in ("slug", "domain"):
                self.assertTrue(course[field].isascii())
                self.assertLessEqual(len(course[field]), 64)
                self.assertFalse(app.RESERVED.match(course[field]))

    def test_guard_rejects_escape_before_writing(self):
        with self.assertRaises(app.BootstrapError):
            app._write(self.target, self.target / "../outside", "bad")
        self.assertFalse((self.root / "outside").exists())

    def test_atomic_rollback_and_check_order(self):
        for step in ("_render_vault", "_check_skill_links", "_init_git_and_submodule"):
            with self.subTest(step=step), patch.object(app, step, side_effect=RuntimeError(step)), \
                 self.assertRaisesRegex(RuntimeError, step):
                app.bootstrap_vault(self.cfg)
            self.assertFalse(self.target.exists())
            self.assertEqual(list(self.root.glob(".*.staging-*")), [])
        with patch.object(app, "_verify", side_effect=app.BootstrapError("audit")), \
             patch.object(app, "_init_git_and_submodule") as init, self.assertRaises(app.BootstrapError):
            app.bootstrap_vault(self.cfg)
        init.assert_not_called()

    def test_existing_target_overwrite_and_downloads_autocreate(self):
        self.target.mkdir()
        (self.target / "Notes").mkdir()
        (self.target / "old.txt").write_text("legacy", encoding="utf-8")
        new_downloads = self.root / "BrandNewDownloads"
        probe = app.probe_os_paths(target_dir=str(self.target), downloads_dir=str(new_downloads))
        self.assertTrue(probe["target_valid"])
        self.assertTrue(probe["target_exists"])
        self.assertFalse(probe["target_empty"])
        self.assertEqual(probe["target_entries"], ["Notes/", "old.txt"])
        self.assertEqual(probe["target_total_entries"], 2)
        self.assertTrue(probe["downloads_valid"])
        self.assertFalse(probe["downloads_exists"])
        self.assertTrue(probe["downloads_will_create"])
        self.assertEqual(Path(probe["cache_dir"]), new_downloads / "Agent-Vault")
        self.assertEqual(Path(probe["backups_dir"]), new_downloads / "Agent-Vault" / "Backups")

        # Mid-build failure with overwrite_target=True must keep existing target intact.
        with patch.object(app, "_init_git_and_submodule", side_effect=RuntimeError("boom")), \
             self.assertRaisesRegex(RuntimeError, "boom"):
            app.bootstrap_vault(dict(self.cfg, downloads_dir=str(new_downloads), overwrite_target=True))
        self.assertEqual((self.target / "old.txt").read_text(encoding="utf-8"), "legacy")
        self.assertEqual(list(self.root.glob(".*.staging-*")), [])
        self.assertEqual(list(self.root.glob(".*.replacing-*")), [])

        # Confirmed overwrite replaces target cleanly and auto-creates downloads_dir.
        result = app.bootstrap_vault(dict(self.cfg, downloads_dir=str(new_downloads), overwrite_target=True))
        self.assertTrue(result["overwrote_target"])
        self.assertEqual(result["vault_audit_issues"], 0)
        self.assertFalse((self.target / "old.txt").exists())
        self.assertTrue((self.target / "AGENTS.md").is_file())
        self.assertTrue(new_downloads.is_dir())
        self.assertTrue((new_downloads / "Agent-Vault" / "Backups").is_dir())
        self.assertEqual(list(self.root.glob(".*.replacing-*")), [])

        # Protected system roots cannot be overwritten even with overwrite_target=True.
        docs = self.root / "Documents"
        docs.mkdir()
        with patch.object(app, "_default_documents_dir", return_value=docs):
            bad_probe = app.probe_os_paths(target_dir=str(docs))
            self.assertFalse(bad_probe["target_valid"])
            with self.assertRaises(app.BootstrapError):
                app.bootstrap_vault(dict(self.cfg, target_dir=str(docs), overwrite_target=True))

    def test_publish_collision_protects_existing_directory(self):
        def collide(*_):
            self.target.mkdir()
            (self.target / "marker").write_bytes(b"original")
        for overwrite, message in ((False, "already exists"), (True, "changed during installation")):
            with self.subTest(overwrite=overwrite):
                with patch.object(app, "_init_git_and_submodule", side_effect=collide), \
                     self.assertRaisesRegex(app.BootstrapError, message):
                    app.bootstrap_vault(dict(self.cfg, overwrite_target=overwrite))
                marker = self.target / "marker"
                self.assertEqual(marker.read_bytes(), b"original")
                self.assertFalse(list(self.root.glob(".*.staging-*")))
                marker.unlink()
                self.target.rmdir()

    def test_target_alias_rejected_before_replacing_its_destination(self):
        self.target.mkdir()
        marker = self.target / "marker"
        marker.write_bytes(b"original")
        alias = self.root / "Alias"
        if os.name == "nt":
            subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                 "$ErrorActionPreference = 'Stop'; New-Item -ItemType Junction "
                 "-Path $env:AV_TEST_ALIAS -Target $env:AV_TEST_TARGET | Out-Null"],
                env=dict(os.environ, AV_TEST_ALIAS=str(alias), AV_TEST_TARGET=str(self.target)),
                capture_output=True, check=True,
            )
        else:
            alias.symlink_to(self.target, target_is_directory=True)

        probe = app.probe_os_paths(target_dir=str(alias))
        self.assertFalse(probe["target_valid"])
        self.assertRegex(probe["target_error"], "symlink or junction")
        with self.assertRaisesRegex(app.BootstrapError, "symlink or junction"):
            app.bootstrap_vault(dict(self.cfg, target_dir=str(alias), overwrite_target=True))
        self.assertEqual(marker.read_bytes(), b"original")
        self.assertFalse(self.downloads.exists())

    def test_probe_rejects_blocked_work_directories(self):
        cache = self.downloads / "Agent-Vault"
        cache.mkdir(parents=True)
        for name in ("YanheKit", "AutoSlides", "Slide-Review", "Backups"):
            with self.subTest(name=name):
                blocked = cache / name
                blocked.touch()
                probe = app.probe_os_paths(str(self.target), str(self.downloads))
                self.assertFalse(probe["downloads_valid"])
                self.assertIn(name, probe["downloads_error"])
                with self.assertRaisesRegex(app.BootstrapError, "not a directory"):
                    app.bootstrap_vault(self.cfg)
                blocked.unlink()

    def test_publish_failure_restores_replaced_target(self):
        self.target.mkdir()
        marker = self.target / "marker"
        marker.write_bytes(b"original")
        original_rename = Path.rename

        def rename(path, destination):
            if ".staging-" in path.name:
                raise PermissionError("publish blocked")
            return original_rename(path, destination)

        with patch.object(app, "_init_git_and_submodule", return_value="test"), \
             patch.object(Path, "rename", rename), self.assertRaisesRegex(PermissionError, "publish blocked"):
            app.bootstrap_vault(dict(self.cfg, overwrite_target=True))
        self.assertEqual(marker.read_bytes(), b"original")
        self.assertFalse(list(self.root.glob(".*.staging-*")))
        self.assertFalse(list(self.root.glob(".*.replacing-*")))

    def test_cleanup_failure_reports_successful_publish(self):
        self.target.mkdir()
        (self.target / "marker").write_bytes(b"original")
        with patch.object(app, "_init_git_and_submodule", return_value="test"), \
             patch.object(app.shutil, "rmtree", side_effect=PermissionError("cleanup blocked")):
            result = app.bootstrap_vault(dict(self.cfg, overwrite_target=True))
        backup, = self.root.glob(".*.replacing-*")
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["overwrote_target"])
        self.assertIn(str(backup), result["cleanup_warning"])
        self.assertEqual((backup / "marker").read_bytes(), b"original")
        self.assertTrue((self.target / "Home.md").is_file())

    def test_lean_clone_config_and_timetable(self):
        cfg = dict(self.cfg, courses=[dict(name="Sample|One\nTwo", slug="Demo", domain="Examples",
                                           teacher="A|B", code="X|Y", slots=["1|2\n3"])],
                   timetable=dict(schedule=[dict(course_name="Sample|One\nTwo", periods="1|2", adjusted=True)],
                                  undetermined_courses=[dict(name="Pending")], adjustments=["changed"],
                                  notes=["note"], source_note="source"))
        config = self.root / "config.json"
        config.write_text(json.dumps(cfg), encoding="utf-8")
        proc = subprocess.run([sys.executable, "-B", str(ROOT / "installer/bootstrap.py"), "--config", str(config)],
                              capture_output=True, env=dict(os.environ, PYTHONIOENCODING="cp1252"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("知识库", proc.stdout.decode("utf-8"))
        self.assertEqual(json.loads(proc.stdout)["vault_audit_issues"], 0)
        agents = self.target / ".agents"
        shared, local = load(agents / "vault-config.json"), load(agents / "vault-local.json")
        self.assertNotIn("paths", shared)
        self.assertNotIn("models", shared)
        self.assertIsNone(shared["preferences"]["source_cleanup"])
        self.assertEqual(local["paths"]["vault_root"], self.target.as_posix())
        self.assertEqual(local["models"], {"visual_reviewer": None, "known_models_snapshot": []})
        self.assertTrue(Path(local["paths"]["backups_dir"]).is_dir())
        self.assertEqual(git(self.target, "ls-files", ".agents/*.json").splitlines().count(".agents/vault-config.json"), 1)
        self.assertEqual(git(self.target, "check-ignore", ".agents/vault-local.json"), ".agents/vault-local.json")
        self.assertEqual(git(self.target, "status", "--short"), "")
        timetable = next(self.target.rglob("Semester Timetable *.md")).read_text(encoding="utf-8")
        for text in ("Pending", "changed", "source", "note", r"Sample\|One Two", r"1\|2"):
            self.assertIn(text, timetable)
        course = Path("Academic/Examples/Demo")
        for path in ("To-Do-List.md", course / "Course Index 课程索引.md"):
            text = (self.target / path).read_text(encoding="utf-8")
            for cell in (r"Sample\|One Two", r"A\|B", r"X\|Y", r"1\|2 3"):
                self.assertIn(cell, text)
        for path in ("System", "Media", "Personal", "Essays", "Readings", course / "Attachments"):
            self.assertFalse((self.target / path).exists())
        clone = self.root / "克隆"
        git(self.root, "clone", "--quiet", str(self.target), str(clone))
        self.assertFalse((clone / ".agents/vault-local.json").exists())
        for path in ("Inbox", course / "Slides", course / "Homework"):
            self.assertEqual((clone / path / ".gitkeep").read_bytes(), b"")
        for expected in ([], ["内部"]):
            if expected:
                (clone / expected[0]).mkdir()
            report = json.loads(app._run([sys.executable, "-B", str(clone / ".agents/scripts/vault_audit.py")]).stdout)
            self.assertEqual(report["non_ascii_directories"], expected)
            for key in ("missing_local_links", "ambiguous_local_links", "empty_files"):
                self.assertEqual(report[key], [])
            self.assertFalse(report["navigation"]["folder_declaration_errors"])
            self.assertFalse(any(report["navigation"]["actionable"].values()))

    def test_template_values_never_reexpanded(self):
        path = self.root / "source"
        path.write_text("{{A}} {{B}}", encoding="utf-8")
        self.assertEqual(app._render_template(path, {"A": "{{B}}", "B": "value"}), "{{B}} value")

    def test_duplicate_courses_have_distinct_task_headings(self):
        courses = [
            dict(name="Sample", slug="Sample-A"),
            dict(name="Sample", slug="Sample-B"),
            dict(name="Vault 初始化", slug="Intro"),
        ]
        app.bootstrap_vault(dict(self.cfg, courses=courses))
        todo = (self.target / "To-Do-List.md").read_text(encoding="utf-8")
        headings = re.findall(r"(?m)^> ### (.+)$", todo)
        self.assertEqual(headings, [
            "Vault 初始化", "Sample", "Sample (General-Education/Sample-B)",
            "Vault 初始化 (General-Education/Intro)",
        ])

    def test_skill_combinations_and_mirror(self):
        lecture, slide = app.OPTIONAL_SKILLS
        for i, skills in enumerate(([], [slide], [lecture], [lecture, slide])):
            with self.subTest(skills=skills):
                target = self.root / f"Vault{i}"
                result = app.bootstrap_vault(dict(self.cfg, target_dir=str(target), optional_skills=skills,
                                                   **({"init_yanhekit_submodule": False} if lecture in skills else {})))
                self.assertFalse(result["yanhekit_submodule_initialized"])
                self.assertIsNone(result["visual_reviewer_model"])
                app._check_skill_links(target)
                for folder in (".agents/skills", ".claude/skills"):
                    installed = target / folder
                    self.assertEqual(sorted(x.name for x in installed.iterdir()), result["installed_skills"])
                    for file in ("vault-interactive-tutor/settings.yaml", "vault-lecture-review/references/course-map.json"):
                        self.assertEqual((installed / file).is_file(), folder.startswith(".agents") and
                                         ("tutor" in file or lecture in skills))
                (target / ".claude/skills/bad.md").write_text("[bad](missing.md)", encoding="utf-8")
                with self.assertRaisesRegex(app.BootstrapError, "Broken skill link"):
                    app._check_skill_links(target)
                (target / ".claude/skills/bad.md").write_text("[bad](#missing)", encoding="utf-8")
                with self.assertRaisesRegex(app.BootstrapError, "Broken skill anchor"):
                    app._check_skill_links(target)

    def test_generic_preset_and_explicit_model(self):
        result = app.bootstrap_vault(dict(self.cfg, preset="generic", claude_skills_mirror=False,
                                          visual_reviewer_model="example-vision", optional_skills=["vault-slide-archive"]))
        self.assertFalse((self.target / ".claude").exists())
        self.assertFalse(result["yanhekit_submodule_initialized"])
        self.assertEqual(load(self.target / ".agents/vault-local.json")["models"]["visual_reviewer"], "example-vision")

    @unittest.skipUnless((ROOT / "vendor/yanhekit/.git").exists(), "Initialize local vendor to test the real pin")
    def test_offline_submodule_survives_staging_rename(self):
        preset = app._load_preset("bit")
        result = app.bootstrap_vault(dict(self.cfg, optional_skills=["vault-lecture-review"]))
        self.assertTrue(result["yanhekit_submodule_initialized"])
        app._check_skill_links(self.target)
        self.assertEqual(git(self.target / ".agents/vendor/yanhekit", "rev-parse", "HEAD"), preset["yanhekit_commit"])
        modules = (self.target / ".gitmodules").read_text(encoding="utf-8")
        self.assertIn(preset["yanhekit_repo"], modules)
        self.assertNotIn("file://", modules)
        self.assertFalse(git(self.target, "status", "--short"))

    def test_missing_pin_fails_before_clone(self):
        git(self.root, "init")
        with self.assertRaisesRegex(app.BootstrapError, "pinned commit"):
            app.bootstrap_vault(dict(self.cfg, optional_skills=["vault-lecture-review"], yanhekit_source=str(self.root)))
        self.assertFalse(self.target.exists())
        self.assertFalse(self.downloads.exists())

    def test_subprocess_isolation_timeout_and_redaction(self):
        keys = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")
        with patch.dict(os.environ, dict.fromkeys(keys, "bad")):
            proc = app._run([sys.executable, "-B", "-c",
                             "import os,json;print(json.dumps([os.getenv(k) for k in " +
                             repr(keys + ("PYTHONIOENCODING", "PYTHONUTF8")) + "]))"])
        self.assertEqual(json.loads(proc.stdout), [None]*4 + ["utf-8", "1"])
        url = "https://example:secret@invalid.test/"
        with self.assertRaises(subprocess.CalledProcessError) as raised:
            app._run([sys.executable, "-B", "-c", "import sys;sys.exit(sys.argv[1])", url])
        self.assertNotIn("secret", str(raised.exception) + raised.exception.stderr)
        with self.assertRaises(app.BootstrapError) as timeout:
            app._run([sys.executable, "-B", "-c", "import time;time.sleep(1)", url], timeout=0.05)
        self.assertNotIn("secret", str(timeout.exception))


class RepositoryHygieneTests(unittest.TestCase):
    def test_optional_local_denylist(self):
        raw = os.getenv("AGENT_VAULT_LOCAL_DENYLIST", "").strip()
        if not raw:
            return
        denylist_file = Path(raw)
        if denylist_file.is_file():
            raw = denylist_file.read_text(encoding="utf-8-sig")
        tokens = json.loads(raw) if raw.lstrip().startswith("[") else re.split(r"[,;\r\n]+", raw)
        tokens = [token.strip().casefold() for token in tokens if token.strip()]
        hits = []
        for path in ROOT.rglob("*"):
            if ".git" in path.relative_to(ROOT).parts or not path.is_file() or path.is_symlink():
                continue
            text = path.read_text(encoding="utf-8-sig", errors="ignore").casefold()
            if any(token in text for token in tokens):
                hits.append(path.relative_to(ROOT).as_posix())
        self.assertFalse(hits, f"Local denylist matches in {hits}")

    def test_wizard_copies_match_and_sync_is_optional(self):
        wizard = (ROOT / ".agents/skills/vault-init/SKILL.md").read_bytes()
        self.assertEqual(wizard, (ROOT / ".claude/skills/vault-init/SKILL.md").read_bytes())
        for text in (wizard.decode("utf-8"), (ROOT / "README.md").read_text(encoding="utf-8")):
            for phrase in ("Inbox/", "rclone crypt", "Ctrl + Shift + C", "To-Do-List", "随问随走"):
                self.assertIn(phrase, text)

    def test_slide_docs_do_not_hardcode_a_default_model(self):
        for path in (ROOT / "templates/skills/vault-slide-archive").rglob("*.md"):
            self.assertNotRegex(path.read_text(encoding="utf-8"),
                                r'(?i)(?:gpt|gemini|deepseek|claude|qwen)-\d|"(?:requested_model|effective_model)"\s*:\s*"[\w-]',
                                f"Hardcoded visual model in {path.name}")


if __name__ == "__main__":
    unittest.main()
