"""`workspaces` and `retire` over a synthetic source repository with linked worktrees.

The work root holds task records whose `assignment` names the worktrees; the source repository
has assigned, unassigned and drifted worktrees. Both commands are read-only, and every case checks
the source repository and the work root are unchanged.
"""

import os
import subprocess
import unittest
from pathlib import Path

import test_store as fixtures
from test_claims import make_task
from test_integration import SourceRepository, git, repository_digest


@unittest.skipUnless(fixtures.GIT_AVAILABLE, fixtures.NEEDS_GIT)
class WorkspaceCase(fixtures.StoreCase):
    def setUp(self):
        super().setUp()
        self.drop_claim()
        for task in ("B1", "C1", "E1"):
            make_task(self.root, task)
        self.repo = SourceRepository(self)
        self.base = self.repo.head()
        self.a = self.worktree("task-a")
        self.head_a = self.repo.commit("a.txt", "a\n", "Task A", root=self.a)
        self.b = self.worktree("task-b")
        self.head_b = self.repo.commit("b.txt", "b\n", "Task B", root=self.b)
        self.stray = self.worktree("stray")
        self.assign("A1", "agent:a", self.a, "task-a", self.head_a)
        self.assign("B1", "agent:b", self.b, "task-b", self.head_b)
        self.assign("C1", "agent:c", self.repo.home / "gone", "task-c", None)

    def worktree(self, branch: str) -> Path:
        path = self.repo.home / branch
        git(self.repo.root, "worktree", "add", "-q", "-b", branch, str(path), "main")
        return path

    def assign(self, task: str, actor: str, checkout: Path, branch: str, head, **extra) -> None:
        claim = {"actor": actor, "coordinator": actor, "host": "fixture", "claimed_at": "2026-09-07T11:00:00Z",
                 "allowed_paths": [f"{branch}.txt"]}
        assignment = {
            "actor": actor, "repository": str(self.repo.root), "target": "main", "checkout": str(checkout),
            "branch": branch, "base": self.base, "project_root": str(self.project), "work_root": str(self.root),
            "namespace": fixtures.NAMESPACE, "assigned_at": "2026-09-07T11:00:00Z",
        }
        assignment.update(extra)
        patch = {"claim": claim, "assignment": assignment, "lifecycle": "active"}
        if head:
            patch["result"] = {"outcome": "passed", "summary": "ready",
                               "evidence": {"criteria": "c", "revision": head}}
            patch["lifecycle"] = "done"
        self.patch_record(patch, task=task)

    def map_a(self, *commits: str) -> None:
        metadata = self.record_metadata(task="A1")
        self.patch_record({"assignment": dict(metadata["assignment"], integrated_as=list(commits))}, task="A1")

    def call(self, command: str, document=None, *arguments) -> dict:
        source_before = repository_digest(self.repo.root)
        root_before = fixtures.snapshot(self.root)
        completed, answer = self.run_cli(command, document, *arguments)
        self.assertEqual(source_before, repository_digest(self.repo.root), "the source repository changed")
        self.assertEqual(root_before, fixtures.snapshot(self.root), "the work root changed")
        self.assertTrue(answer["ok"], answer)
        return answer["result"]

    def retire(self, task: str = "A1", document=None) -> dict:
        return self.call("retire", document, "--seq", "SEQ-001", "--task", task)

    def verdicts(self, report: dict) -> dict:
        return {entry["name"]: entry["verdict"] for entry in report["gates"]}


class WorkspacesTest(WorkspaceCase):
    def by_path(self, result: dict) -> dict:
        worktrees = [item for repository in result["repositories"] for item in repository["worktrees"]]
        return {os.path.realpath(item["path"]): item for item in worktrees}

    def test_assigned_unassigned_drifted_and_missing(self):
        self.repo.commit("b2.txt", "more\n", "Task B moves on", root=self.b)
        (self.a / "scratch.txt").write_text("untracked\n")
        self.repo.squash_into_main("task-a")
        result = self.call("workspaces")
        self.assertEqual(1, len(result["repositories"]))
        worktrees = self.by_path(result)
        primary = worktrees[os.path.realpath(self.repo.root)]
        self.assertTrue(primary["primary"])
        self.assertEqual([], primary["flags"])
        a = worktrees[os.path.realpath(self.a)]
        self.assertEqual(("SEQ-001/A1", "task-a", True, True), (a["record"], a["branch"], a["dirty"], a["head_matches_result"]))
        self.assertIn("integrated", a["flags"])
        self.assertNotIn("ready-to-retire", a["flags"])
        self.assertEqual((1, 1), (a["ahead"], a["behind"]))
        b = worktrees[os.path.realpath(self.b)]
        self.assertIn("head-moved-after-result", b["flags"])
        self.assertFalse(b["head_matches_result"])
        self.assertIsNone(b["claim_holder"])
        stray = worktrees[os.path.realpath(self.stray)]
        self.assertEqual((None, ["unassigned"]), (stray["record"], stray["flags"]))
        self.assertEqual([("SEQ-001/C1", ["assignment-without-worktree"])],
                         [(item["record"], item["flags"]) for item in result["missing"]])

    def test_live_claim_holder_and_branch_mismatch(self):
        self.assign("E1", "agent:e", self.stray, "not-stray", None)
        stray = self.by_path(self.call("workspaces"))[os.path.realpath(self.stray)]
        self.assertEqual(("SEQ-001/E1", "agent:e"), (stray["record"], stray["claim_holder"]))
        self.assertIn("branch-mismatch", stray["flags"])
        self.assertIsNone(stray["head_matches_result"])

    def test_ready_to_retire(self):
        squash = self.repo.squash_into_main("task-a")
        self.map_a(squash)
        a = self.by_path(self.call("workspaces"))[os.path.realpath(self.a)]
        self.assertIn("ready-to-retire", a["flags"])

    def test_extra_repositories_and_note_only_records(self):
        other = SourceRepository(self, "other")
        result = self.call("workspaces", {"repositories": [str(other.root)]})
        self.assertEqual(2, len(result["repositories"]))
        self.patch_record({"claim": {"actor": "x", "allowed_paths": []}}, task=None)
        self.assertEqual([], self.call("workspaces")["unstructured"])


class RetireTest(WorkspaceCase):
    def test_ready_report_with_compare_and_swap_commands(self):
        squash = self.repo.squash_into_main("task-a")
        self.map_a(squash)
        report = self.retire()
        self.assertEqual("ready", report["verdict"], report["gates"])
        self.assertEqual((True, False), (report["dry_run"], report["executes"]))
        self.assertIn("grants no authority", report["authority"])
        remove, delete = report["commands"]
        self.assertEqual(["worktree", "remove", str(self.a)], remove["argv"][3:])
        self.assertEqual(["update-ref", "-d", "refs/heads/task-a", self.head_a], delete["argv"][3:])
        self.assertTrue(self.a.exists(), "retire must not remove anything")
        subprocess.run(remove["argv"], check=True, capture_output=True)
        moved = self.repo.commit("late.txt", "late\n", "Late work", root=self.repo.root)
        git(self.repo.root, "update-ref", "refs/heads/task-a", moved)
        refused = subprocess.run(delete["argv"], capture_output=True, text=True)
        self.assertNotEqual(0, refused.returncode, "a moved branch must survive the compare-and-swap")
        self.assertEqual(moved, self.repo.head("refs/heads/task-a"))

    def test_refuses_an_unintegrated_revision(self):
        verdicts = self.verdicts(self.retire())
        self.assertEqual("refuse", verdicts["integrated"])
        self.assertEqual("unknown", verdicts["recorded"])

    def test_refuses_a_branch_advanced_after_record_result(self):
        self.repo.squash_into_main("task-a")
        self.repo.commit("after.txt", "after\n", "Work after the handoff", root=self.a)
        report = self.retire()
        self.assertEqual("refuse", report["verdict"])
        self.assertEqual("refuse", self.verdicts(report)["unchanged"])
        self.assertIn("moved after the recorded result", report["gates"][1]["reason"])
        self.assertEqual([], report["commands"])

    def test_refuses_untracked_files_only(self):
        squash = self.repo.squash_into_main("task-a")
        self.map_a(squash)
        (self.a / "notes.txt").write_text("not committed\n")
        report = self.retire()
        self.assertEqual({"clean": "refuse"}, {k: v for k, v in self.verdicts(report).items() if v != "pass"})
        self.assertEqual(["notes.txt"], report["gates"][2]["untracked"])

    def test_refuses_an_operation_in_progress(self):
        squash = self.repo.squash_into_main("task-a")
        self.map_a(squash)
        merge_head = Path(git(self.a, "rev-parse", "--git-path", "MERGE_HEAD"))
        merge_head = merge_head if merge_head.is_absolute() else self.a / merge_head
        merge_head.write_text(squash + "\n")
        self.addCleanup(merge_head.unlink)
        gate = self.retire()["gates"][2]
        self.assertEqual(("refuse", "a merge in progress"), (gate["verdict"], gate["reason"]))

    def test_refuses_the_primary_checkout_and_a_locked_worktree(self):
        primary = self.call("retire", {"checkout": str(self.repo.root), "target": "main"})
        self.assertIn("primary checkout", primary["gates"][3]["reason"])
        squash = self.repo.squash_into_main("task-a")
        self.map_a(squash)
        git(self.repo.root, "worktree", "lock", "--reason", "in use", str(self.a))
        gate = self.retire()["gates"][3]
        self.assertEqual("refuse", gate["verdict"])
        self.assertIn("locked (in use)", gate["reason"])

    def test_refuses_another_actors_live_claim(self):
        squash = self.repo.squash_into_main("task-a")
        self.map_a(squash)
        claim = {"actor": "agent:integrator", "coordinator": "x", "host": "fixture",
                 "claimed_at": "2026-09-07T11:00:00Z", "allowed_paths": [str(self.a) + "/**"]}
        self.patch_record({"claim": claim, "lifecycle": "active"}, task="E1")
        gate = self.retire()["gates"][4]
        self.assertEqual("refuse", gate["verdict"])
        self.assertIn("SEQ-001/E1 (agent:integrator)", gate["reason"])
        allowed = self.retire(document={"actor": "agent:integrator"})
        self.assertEqual("pass", self.verdicts(allowed)["no-live-claim"])

    def test_refuses_a_squash_without_a_recorded_mapping(self):
        self.repo.squash_into_main("task-a")
        report = self.retire()
        self.assertEqual("refuse", self.verdicts(report)["recorded"])
        self.map_a("f" * 40)
        self.assertEqual("pass", self.verdicts(self.retire())["recorded"], "merge-tree names no commit")

    def test_ancestry_needs_no_mapping(self):
        git(self.repo.root, "merge", "-q", "--ff-only", "task-a")
        report = self.retire()
        self.assertEqual("ready", report["verdict"], report["gates"])

    def test_checkout_input_and_missing_assignment(self):
        squash = self.repo.squash_into_main("task-a")
        self.map_a(squash)
        self.assertEqual("ready", self.call("retire", {"checkout": str(self.a)})["verdict"])
        stray = self.call("retire", {"checkout": str(self.stray), "target": "main"})
        self.assertEqual("refuse", stray["verdict"])
        completed, answer = self.run_cli("retire", None, "--seq", "SEQ-001", "--task", "E1")
        self.assertEqual("invalid-request", answer["error"]["code"])

    def test_an_identity_with_another_workspace_is_refused(self):
        squash = self.repo.squash_into_main("task-a")
        self.map_a(squash)
        completed, answer = self.run_cli("retire", {"checkout": str(self.stray)}, "--seq", "SEQ-001", "--task", "A1")
        self.assertEqual("invalid-request", answer["error"]["code"])
        self.assertEqual("checkout", answer["error"]["detail"]["field"])
        self.assertEqual("ready", self.retire(document={"checkout": str(self.a)})["verdict"])

    def test_a_target_branch_with_a_slash_is_protected(self):
        release = self.repo.home / "release"
        git(self.repo.root, "worktree", "add", "-q", "-b", "release/1.0", str(release), "main")
        for target in ("release/1.0", "refs/heads/release/1.0", "origin/release/1.0"):
            with self.subTest(target=target):
                gate = self.call("retire", {"checkout": str(release), "target": target})["gates"][3]
                self.assertEqual("refuse", gate["verdict"])
                self.assertIn("is the target's branch", gate["reason"])

    def test_execution_is_refused_and_never_mistaken_for_permission(self):
        for document in ({"dry_run": False}, {"execute": True}, {"apply": True}, {"force": True}, {"dry_run": "yes"}):
            with self.subTest(document=document):
                completed, answer = self.run_cli("retire", document, "--seq", "SEQ-001", "--task", "A1")
                self.assertEqual(1, completed.returncode)
                self.assertEqual("invalid-request", answer["error"]["code"])
                self.assertIn("only reports", answer["error"]["message"])
        self.assertTrue(self.a.exists())
        self.assertTrue(self.call("retire", {"dry_run": True}, "--seq", "SEQ-001", "--task", "A1")["dry_run"])


if __name__ == "__main__":
    unittest.main()
