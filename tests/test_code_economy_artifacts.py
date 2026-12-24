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

    def audit(self, command: str, *args: str, error: str = "", evidence: str = "probe passed",
              **flags: str) -> dict[str, Any]:
        options = [command, "--out", str(self.out)]
        if command == "start":
            options.extend(["--root", str(self.root), "--name", NAME])
        if command in ("decide", "checkpoint", "finish"):
            options.extend(["--evidence", evidence])
        for flag, value in flags.items():
            for item in value.split("|"):
                options.extend(["--" + flag, item])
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

    def review(self, *files: str) -> None:
        """Plan one area per file and record the decision its candidate bytes call for."""
        self.audit("plan", *files, area="whole file")
        for file in files:
            if (self.candidate / file).read_bytes() == (self.root / file).read_bytes():
                self.audit("decide", file, area="whole file", decision="retained")
            else:
                self.audit("decide", file, area="whole file", decision="changed",
                           comparison="shorter than the baseline", check="differential probe")

    def state(self) -> dict[str, Any]:
        return json.loads((self.out / "state.json").read_text())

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
        self.review("lib/one.py")
        self.audit("checkpoint", "lib/one.py", evidence="five equivalent cases")
        self.audit("finish", error="outstanding")
        self.assertEqual(self.audit("resume")["pending"], ["lib/new.py", "lib/two words.py"])
        (self.candidate / "lib/two words.py").write_bytes(b"no final newline")
        (self.candidate / "lib/new.py").write_bytes(b"new implementation\n")
        self.review("lib/two words.py", "lib/new.py")
        self.audit("checkpoint", "lib/two words.py", "lib/new.py")
        info = self.audit("finish", evidence="combined tests passed")
        patch = self.out / (NAME + ".patch")
        self.assertEqual(info["patch"], str(patch))
        self.git("apply", "--check", str(patch))
        self.assertEqual(path.read_bytes(), b"unstaged\n")
        self.assertEqual((self.root / "lib/new.py").read_bytes(), b"untracked\n")
        self.assertEqual(self.git("diff", "--cached"), original_index)
        state = self.state()
        self.assertEqual(state["batches"][0]["evidence"], "five equivalent cases")
        self.assertEqual(state["combined"], "combined tests passed")
        self.assertTrue(self.audit("resume")["finished"])
        patch.write_bytes(b"unexpected")
        self.audit("resume", error="patch changed")

    def test_no_gain_records_review_without_a_patch(self):
        self.audit("start", "lib/one.py")
        self.audit("checkpoint", "lib/one.py", evidence="  ", error="describe the checks")
        self.review("lib/one.py")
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
        self.review("lib/one.py")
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
        self.review("lib/one.py")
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
        self.review("lib/one.py")
        self.audit("checkpoint", "lib/one.py")
        path = self.out / "state.json"
        decision = self.state()["areas"]["lib/one.py"]["whole file"]
        for field, value in (
            ("batch", True), ("batch", "  "), ("batch", ["passed"]),
            ("area", "retained"), ("area", {**decision, "decision": "skipped"}),
            ("area", {**decision, "evidence": " "}), ("area", {**decision, "check": ""}),
        ):
            with self.subTest(field=field, value=value):
                state = self.state()
                if field == "batch":
                    state["batches"][0]["evidence"] = value
                else:
                    state["areas"]["lib/one.py"]["whole file"] = value
                original = path.read_bytes()
                path.write_text(json.dumps(state))
                self.audit("resume", error="invalid checkpoint format")
                self.audit("finish", error="invalid checkpoint format")
                self.assertFalse(list(self.out.glob("*.patch")))
                path.write_bytes(original)

    def test_duplicate_checkpoint_does_not_count_as_progress(self):
        self.audit("start", "lib")
        self.review("lib/one.py")
        self.audit("checkpoint", "lib/one.py")
        path = self.out / "state.json"
        state = self.state()
        state["batches"] *= 2
        path.write_text(json.dumps(state))
        self.audit("resume", error="inconsistent checkpoint")

    def test_partial_review_leaves_the_other_areas_visible_and_blocks_the_checkpoint(self):
        orders, empty = "lib/one.py", "lib/two words.py"
        info = self.audit("start", "lib")
        self.assertEqual(info["unplanned"], [orders, empty])
        self.audit("checkpoint", orders, empty, evidence="only read was examined", error="plan areas first")
        self.audit("plan", orders, area="read|submit|summary")
        self.audit("plan", empty, area="empty module")
        self.audit("plan", "test.py", area="probe", error="exact inventory paths")
        self.audit("decide", orders, area="report", decision="retained", error="plan the area first")
        info = self.audit("decide", orders, area="read", decision="retained",
                          evidence="one query already; three variants were no shorter")
        others = {orders: ["submit", "summary"], empty: ["empty module"]}
        self.assertEqual(info["outstanding"], others)
        self.assertEqual(info["unplanned"], [])
        before = (self.out / "state.json").read_bytes()
        result = subprocess.run(
            [sys.executable, "-B", str(HELPER), "checkpoint", "--out", str(self.out),
             "--evidence", "only read was examined", "--", orders, empty],
            text=True, capture_output=True, cwd=self.root,
        )
        self.assertEqual(result.returncode, 1)
        for name in ("submit", "summary", "empty module"):
            self.assertIn(name, result.stderr)
        self.audit("finish", evidence="only read was examined", error="outstanding files remain")
        self.assertEqual((self.out / "state.json").read_bytes(), before)
        self.assertEqual(sorted(path.name for path in self.out.iterdir()), ["candidate", "state.json"])
        info = self.audit("resume")
        self.assertEqual((info["pending"], info["outstanding"], info["finished"]),
                         ([orders, empty], others, False))

    def test_resume_keeps_open_areas_and_shows_newly_discovered_work(self):
        self.audit("start", "lib/one.py")
        self.audit("plan", "lib/one.py", area="read|submit")
        self.audit("decide", "lib/one.py", area="read", decision="retained")
        self.assertEqual(self.audit("resume")["outstanding"], {"lib/one.py": ["submit"]})
        self.audit("decide", "lib/one.py", area="submit", decision="retained")
        self.audit("decide", "lib/one.py", area="submit", decision="retained", evidence="write order matters")
        self.assertEqual(self.audit("checkpoint", "lib/one.py")["outstanding"], {})
        info = self.audit("plan", "lib/one.py", area="repeated  field list")
        self.assertEqual((info["pending"], info["outstanding"]), ([], {"lib/one.py": ["repeated field list"]}))
        self.audit("finish", error="undecided areas remain")
        self.audit("decide", "lib/one.py", area="submit", decision="retained", error="already reviewed area")
        self.audit("decide", "lib/one.py", area="repeated field list", decision="changed",
                   comparison="one tuple", check="probe", error="unchanged but records a changed area")
        self.assertEqual(self.audit("resume")["outstanding"], {"lib/one.py": ["repeated field list"]})
        self.audit("decide", "lib/one.py", area="repeated field list", decision="retained",
                   evidence="frozen file; reported as a follow-up")
        self.assertTrue(self.audit("finish")["finished"])
        self.assertEqual(self.state()["areas"]["lib/one.py"]["submit"]["evidence"], "write order matters")
        self.audit("plan", "lib/one.py", area="late idea", error="already finished")

    def test_dropped_plan_or_older_state_cannot_claim_completion(self):
        self.audit("start", "lib/one.py")
        self.audit("plan", "lib/one.py", area="read|submit")
        self.audit("decide", "lib/one.py", area="read", decision="retained")
        path = self.out / "state.json"
        planned = path.read_bytes()
        state = self.state()
        del state["areas"]["lib/one.py"]["submit"]
        path.write_text(json.dumps(state))
        for command in ("resume", "checkpoint", "finish"):
            with self.subTest(dropped=command):
                self.audit(command, *(["lib/one.py"] if command == "checkpoint" else []),
                           error="area plan changed")
        state = json.loads(planned)
        state["batches"] = [{"files": {"lib/one.py": state["baseline"]["lib/one.py"]}, "evidence": "passed"}]
        del state["areas"], state["plan"]
        path.write_text(json.dumps(state))
        for command in ("resume", "finish"):
            with self.subTest(older=command):
                self.audit(command, error="no area plan")
        path.write_bytes(planned)
        self.audit("decide", "lib/one.py", area="submit", decision="retained")
        (self.root / "lib/one.py").write_bytes(b"upstream change")
        self.audit("checkpoint", "lib/one.py", error="source baseline changed")
        self.assertFalse(list(self.out.glob("*.patch")))

    def test_no_change_audit_and_shared_policy_group_can_finish(self):
        group = ("lib/one.py", "lib/two words.py")
        self.audit("start", "lib")
        self.audit("plan", *group, area="generated stubs")
        self.audit("decide", *group, area="generated stubs", decision="retained",
                   evidence="both come from one generator; regenerating reproduced the bytes")
        self.audit("checkpoint", *group)
        info = self.audit("finish")
        self.assertEqual((info["finished"], info["patch"], info["outstanding"]), (True, None, {}))
        areas = self.state()["areas"]
        self.assertEqual(areas[group[0]], areas[group[1]])
        self.assertEqual(areas[group[0]]["generated stubs"]["decision"], "retained")

    def test_selected_change_records_its_comparison_and_the_check_that_could_disprove_it(self):
        self.audit("start", "lib")
        self.audit("plan", "lib/one.py", "lib/two words.py", area="lookup")
        (self.candidate / "lib/one.py").write_bytes(b"one query\n")
        self.audit("decide", "lib/one.py", area="lookup", decision="changed", comparison="2 calls, not 130",
                   error="needs --comparison and --check")
        self.audit("decide", "lib/one.py", "lib/two words.py", area="lookup", decision="retained")
        self.audit("checkpoint", "lib/one.py", error="changed without a changed area")
        self.audit("decide", "lib/one.py", "lib/two words.py", area="lookup", decision="changed",
                   comparison="2 calls, not 130; the page-only variant hid a duplicate",
                   check="duplicate at key 130 still raises first")
        self.audit("checkpoint", "lib/one.py", "lib/two words.py", error="unchanged but records a changed area")
        self.audit("decide", "lib/two words.py", area="lookup", decision="retained")
        self.audit("checkpoint", "lib/one.py", "lib/two words.py")
        record = self.state()["areas"]["lib/one.py"]["lookup"]
        self.assertEqual(record["decision"], "changed")
        self.assertIn("page-only variant", record["comparison"])
        self.assertEqual(record["check"], "duplicate at key 130 still raises first")
        self.git("apply", "--check", self.audit("finish")["patch"])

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
