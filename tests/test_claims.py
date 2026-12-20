"""The read-only `claims` command and the sample pre-commit hook that calls it."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import test_store as fixtures
from session_flow import claims, records, store

HOOK = fixtures.SCRIPTS_ROOT / "session_flow" / "pre_commit_claims.py"


def make_task(root: Path, task: str) -> None:
    template = records.read_record(store.record_path(root, "SEQ-001", "A1"))
    metadata = dict(template["metadata"], task=task, title=f"Claims fixture {task}")
    records.write_record_file(store.record_path(root, "SEQ-001", task), records.render_record(metadata, "Scope.", ""))


class ClaimsCase(fixtures.StoreCase):
    def setUp(self):
        super().setUp()
        self.drop_claim()
        for task in ("B1", "C1", "D1"):
            make_task(self.root, task)
        self.hold("A1", "agent:a", ["src/a/**"])
        self.hold("B1", "agent:b", ["./docs/", "/abs/integration/**"])
        self.hold("C1", "agent:c", ["src/c.py"], result={"outcome": "passed"})
        self.hold("D1", "agent:d", ["src/d.py"], lifecycle="cancelled")

    def hold(self, task: str, actor: str, paths: list, **extra) -> None:
        claim = {"actor": actor, "coordinator": actor, "host": "fixture",
                 "claimed_at": "2026-09-07T11:00:00Z", "allowed_paths": paths}
        self.patch_record(dict({"claim": claim, "lifecycle": "active"}, **extra), task=task)

    def ask(self, document=None) -> dict:
        completed, answer = self.run_cli("claims", document)
        self.assertEqual(0, completed.returncode, completed.stdout)
        return answer["result"]


class ClaimsCommandTest(ClaimsCase):
    def test_lists_only_live_claims(self):
        before = fixtures.snapshot(self.root)
        result = self.ask()
        self.assertEqual(["SEQ-001/A1", "SEQ-001/B1"], [entry["record"] for entry in result["claims"]])
        self.assertEqual("agent:a", result["claims"][0]["actor"])
        self.assertEqual(["src/a/**"], result["claims"][0]["allowed_paths"])
        self.assertEqual(before, fixtures.snapshot(self.root))

    def test_live_claims_function_matches_the_claim_rule(self):
        names = [entry["record"] for entry in claims.live_claims(self.root)]
        expected = [records.record_name(records.read_record(path)["identity"])
                    for path in store.stored_record_paths(self.root)
                    if store.live_claim(records.read_record(path)) is not None]
        self.assertEqual(sorted(expected), names)

    def test_marks_own_claims(self):
        result = self.ask({"actor": "agent:a"})
        self.assertEqual({"SEQ-001/A1": True, "SEQ-001/B1": False},
                         {entry["record"]: entry["own"] for entry in result["claims"]})

    def test_paths_overlap_with_the_normalized_rule(self):
        result = self.ask({"actor": "agent:x", "paths": ["src/a/deep/file.py", "src/ab.py", "docs/x.md", "src/c.py"]})
        self.assertTrue(result["overlap"])
        self.assertEqual(
            [("src/a/deep/file.py", "SEQ-001/A1", "agent:a"), ("docs/x.md", "SEQ-001/B1", "agent:b")],
            [(entry["path"], entry["record"], entry["holder"]) for entry in result["conflicts"]],
        )

    def test_own_claims_do_not_conflict(self):
        result = self.ask({"actor": "agent:a", "paths": ["src/a/file.py"]})
        self.assertEqual(([], False), (result["conflicts"], result["overlap"]))

    def test_without_an_actor_every_claim_counts(self):
        result = self.ask({"paths": ["src/a/file.py"]})
        self.assertIsNone(result["actor"])
        self.assertEqual(["SEQ-001/A1"], [entry["record"] for entry in result["conflicts"]])

    def test_root_catches_absolute_claim_scopes(self):
        result = self.ask({"actor": "agent:x", "paths": ["shared.txt"], "root": "/abs/integration"})
        self.assertEqual(["SEQ-001/B1"], [entry["record"] for entry in result["conflicts"]])
        self.assertIn("/abs/integration/shared.txt", result["checked"])

    def test_a_project_nested_in_the_checked_repository_still_meets_its_claims(self):
        nested = f"{self.project.name}/src/a/file.py"
        document = {"actor": "agent:x", "paths": [nested, "elsewhere/src/a/file.py"], "root": str(self.project.parent)}
        result = self.ask(document)
        self.assertEqual([(nested, "SEQ-001/A1")], [(entry["path"], entry["record"]) for entry in result["conflicts"]])

    def test_bad_payloads_are_refused(self):
        for document in ({"paths": "src"}, {"paths": [""]}, {"root": "relative", "paths": ["a"]},
                         {"actor": ""}, {"apply": True}):
            with self.subTest(document=document):
                completed, answer = self.run_cli("claims", document)
                self.assertEqual(1, completed.returncode)
                self.assertEqual("invalid-request", answer["error"]["code"])


@unittest.skipUnless(fixtures.GIT_AVAILABLE, fixtures.NEEDS_GIT)
class PreCommitHookTest(ClaimsCase):
    def setUp(self):
        super().setUp()
        home = Path(tempfile.mkdtemp(prefix="session-flow-hook-"))
        self.addCleanup(shutil.rmtree, home, True)
        self.source = home / "source"
        self.source.mkdir()
        (self.source / "README").write_text("base\n")
        fixtures.initialize_repository(self.source)
        hook = self.source / ".git" / "hooks" / "pre-commit"
        hook.write_text(f"#!/bin/sh\nexec {sys.executable} {HOOK} --project-root {self.project} \"$@\"\n")
        hook.chmod(0o755)

    def commit(self, name: str, **environment) -> subprocess.CompletedProcess:
        path = self.source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("change\n")
        fixtures.git(self.source, "add", "--", name)
        env = {key: value for key, value in os.environ.items() if not key.startswith("SESSION_FLOW_")}
        env.update(environment)
        return subprocess.run(["git", "-C", str(self.source), "commit", "-m", "Change"],
                              capture_output=True, text=True, check=False, env=env)

    def test_warns_by_default_and_commits(self):
        completed = self.commit("src/a/file.py", SESSION_FLOW_ACTOR="agent:x")
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertIn("SEQ-001/A1, claimed by agent:a", completed.stderr)
        self.assertIn("warning only", completed.stderr)

    def test_blocks_when_asked_and_can_be_overridden(self):
        blocked = self.commit("src/a/file.py", SESSION_FLOW_ACTOR="agent:x", SESSION_FLOW_CLAIMS_HOOK="block")
        self.assertEqual(1, blocked.returncode)
        self.assertIn("commit stopped", blocked.stderr)
        allowed = self.commit("src/a/file.py", SESSION_FLOW_ACTOR="agent:x", SESSION_FLOW_CLAIMS_HOOK="block",
                              SESSION_FLOW_ALLOW_CLAIMED="1")
        self.assertEqual(0, allowed.returncode, allowed.stderr)
        self.assertIn("overrides the block", allowed.stderr)

    def test_own_claim_and_unclaimed_files_pass_quietly(self):
        own = self.commit("src/a/file.py", SESSION_FLOW_ACTOR="agent:a", SESSION_FLOW_CLAIMS_HOOK="block")
        self.assertEqual((0, ""), (own.returncode, own.stderr.strip()))
        free = self.commit("other.txt", SESSION_FLOW_CLAIMS_HOOK="block")
        self.assertEqual(0, free.returncode, free.stderr)

    def test_unset_actor_counts_own_claims_and_says_so(self):
        completed = self.commit("src/a/file.py", SESSION_FLOW_CLAIMS_HOOK="block")
        self.assertEqual(1, completed.returncode)
        self.assertIn("SESSION_FLOW_ACTOR is unset", completed.stderr)

    def test_a_runtime_failure_warns_and_lets_the_commit_through(self):
        hook = self.source / ".git" / "hooks" / "pre-commit"
        hook.write_text(f"#!/bin/sh\nexec {sys.executable} {HOOK} --project-root {self.source / 'nowhere'} --block\n")
        completed = self.commit("src/a/file.py", SESSION_FLOW_ACTOR="agent:x")
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertIn("did not run", completed.stderr)


if __name__ == "__main__":
    unittest.main()
