"""Exercise the installed auditor's command surface against real, disposable Git repositories."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

HELPER = Path(__file__).resolve().parents[1] / "skills" / "code-economy-auditor" / "audit.py"
NAME = "2026-01-02-orders"


class AuditTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "source"
        self.out = self.root.with_name("audit")
        self.candidate = self.out / "candidate"
        (self.root / "lib").mkdir(parents=True)
        (self.root / "lib/one.py").write_bytes(b"first\n")
        (self.root / "lib/two words.py").write_bytes(b"second\n")
        (self.root / "test.py").write_bytes(b"unchanged\n")
        (self.root / ".gitignore").write_bytes(b"secret\n")
        (self.root / "secret").write_bytes(b"ignored\n")
        self.git("init", "-q")
        self.git("add", ".")
        self.git("-c", "user.name=Tester", "-c", "user.email=t@example.org",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "base")

    def git(self, *args: str) -> bytes:
        return subprocess.check_output(["git", *args], cwd=self.root)

    def audit(self, command: str, *args: str, error: str = "", evidence: str = "probe passed") -> dict[str, Any]:
        options = [command, "--out", str(self.out)]
        if command == "start":
            options.extend(["--root", str(self.root), "--name", NAME])
        if command in ("checkpoint", "finish"):
            options.extend(["--evidence", evidence])
        if args:
            options.extend(["--", *args])
        result = subprocess.run(
            [sys.executable, "-B", str(HELPER), *options],
            text=True, capture_output=True, cwd=self.root,
        )
        if error:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(error, result.stderr)
            return {}
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_resume_dirty_snapshot_and_replay_only_the_recommended_delta(self):
        path = self.root / "lib/one.py"
        path.write_bytes(b"staged\n")
        self.git("add", "lib/one.py")
        path.write_bytes(b"unstaged\n")
        (self.root / "lib/new.py").write_bytes(b"untracked\n")
        (self.root / "scratch").write_bytes(b"unrelated\n")
        original_index = self.git("diff", "--cached")
        info = self.audit("start", "lib", "lib/one.py")
        self.assertEqual(info["pending"], ["lib/new.py", "lib/one.py", "lib/two words.py"])
        self.assertFalse((self.candidate / "secret").exists())
        self.assertFalse((self.candidate / "scratch").exists())
        self.assertEqual((self.candidate / "lib/one.py").read_bytes(), b"unstaged\n")
        (self.candidate / "lib/one.py").write_bytes(b"better\n")
        self.assertEqual(self.audit("resume")["in_progress"], ["lib/one.py"])
        self.audit("checkpoint", "lib/one.py", evidence="five equivalent cases")
        self.audit("finish", error="outstanding")
        self.assertEqual(self.audit("resume")["pending"], ["lib/new.py", "lib/two words.py"])
        (self.candidate / "lib/two words.py").write_bytes(b"no final newline")
        (self.candidate / "lib/new.py").write_bytes(b"new implementation\n")
        self.audit("checkpoint", "lib/two words.py", "lib/new.py")
        info = self.audit("finish", evidence="combined tests passed")
        patch = self.out / (NAME + ".patch")
        self.assertEqual(info["patch"], str(patch))
        self.git("apply", "--check", str(patch))
        self.assertEqual(path.read_bytes(), b"unstaged\n")
        self.assertEqual((self.root / "lib/new.py").read_bytes(), b"untracked\n")
        self.assertEqual(self.git("diff", "--cached"), original_index)
        state = json.loads((self.out / "state.json").read_text())
        self.assertEqual(state["batches"][0]["evidence"], "five equivalent cases")
        self.assertEqual(state["combined"], "combined tests passed")
        self.assertTrue(self.audit("resume")["finished"])
        patch.write_bytes(b"unexpected")
        self.audit("resume", error="patch changed")

    def test_no_gain_records_review_without_a_patch(self):
        self.audit("start", "lib/one.py")
        self.audit("checkpoint", "lib/one.py", evidence="  ", error="describe the checks")
        self.audit("checkpoint", "lib/one.py", evidence="kept the simpler original")
        self.assertIsNone(self.audit("finish")["patch"])
        self.assertFalse(list(self.out.glob("*.patch")))

    def test_scope_and_verification_cannot_silently_change(self):
        self.audit("start", "lib")
        (self.candidate / "test.py").write_bytes(b"tampered")
        self.audit("checkpoint", "lib/one.py", error="out-of-scope")
        (self.candidate / "test.py").write_bytes(b"unchanged\n")
        (self.candidate / "lib/one.py").write_bytes(b"changed")
        self.audit("checkpoint", "lib/two words.py", error="outside this batch")
        self.audit("checkpoint", "lib/one.py")
        self.audit("checkpoint", "lib/one.py", error="outstanding inventory")
        (self.candidate / "lib/one.py").write_bytes(b"untested")
        self.audit("resume", error="already reviewed")
        (self.root / "test.py").write_bytes(b"upstream change")
        self.audit("resume", error="source baseline changed")

    def test_scope_growth_invalidates_a_directory_checkpoint(self):
        self.audit("start", "lib")
        (self.root / "lib/another.py").write_bytes(b"new file")
        self.audit("resume", error="source baseline changed")

    def test_interrupted_finish_requires_the_exact_replayed_patch(self):
        self.audit("start", "lib/one.py")
        (self.candidate / "lib/one.py").write_bytes(b"second\n")
        self.audit("checkpoint", "lib/one.py")
        checkpoint = (self.out / "state.json").read_bytes()
        result = self.audit("finish")
        (self.out / "state.json").write_bytes(checkpoint)
        self.assertEqual(self.audit("finish"), result)
        (self.out / "state.json").write_bytes(checkpoint)
        Path(result["patch"]).write_bytes(b"unrelated work")
        self.audit("finish", error="another patch exists")
        self.assertEqual(Path(result["patch"]).read_bytes(), b"unrelated work")

    def test_malformed_checkpoint_cannot_substitute_for_evidence(self):
        self.audit("start", "lib/one.py")
        (self.candidate / "lib/one.py").write_bytes(b"changed")
        self.audit("checkpoint", "lib/one.py")
        path = self.out / "state.json"
        state = json.loads(path.read_text())
        for value in (True, "  ", ["passed"]):
            with self.subTest(value=value):
                state["batches"][0]["evidence"] = value
                path.write_text(json.dumps(state))
                self.audit("resume", error="invalid checkpoint format")
                self.audit("finish", error="invalid checkpoint format")
                self.assertFalse(list(self.out.glob("*.patch")))

    def test_duplicate_checkpoint_does_not_count_as_progress(self):
        self.audit("start", "lib")
        self.audit("checkpoint", "lib/one.py")
        path = self.out / "state.json"
        state = json.loads(path.read_text())
        state["batches"] *= 2
        path.write_text(json.dumps(state))
        self.audit("resume", error="inconsistent checkpoint")

    def test_rejects_unexpected_files_and_explicit_scope_escapes(self):
        self.audit("start", "../source", error="invalid scope")
        self.audit("start", "lib", "missing", error="no Git-visible files")
        self.out = self.root / "audit"
        self.audit("start", ".", error="outside the source")
        self.out = self.root.with_name("audit")
        self.audit("start", ".")
        (self.candidate / "extra").write_bytes(b"not in inventory")
        self.audit("resume", error="unexpected candidate file")

    @unittest.skipIf(os.name == "nt", "requires POSIX symlink support")
    def test_links_cannot_be_used_to_edit_the_original(self):
        (self.root / "lib/link").symlink_to(self.root / "test.py")
        info = self.audit("start", "lib")
        self.assertIn("lib/link", info["omitted"])
        self.assertFalse((self.candidate / "lib/link").exists())
        file = self.candidate / "lib/one.py"
        file.unlink()
        file.symlink_to(self.root / "lib/one.py")
        self.audit("resume", error="unexpected link")
