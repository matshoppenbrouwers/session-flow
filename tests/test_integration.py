"""The read-only integration ladder behind the `integrated` command.

Each case builds a synthetic source repository in a temporary directory and asks whether a
revision landed in `main`. Every case also proves the repository is unchanged afterwards,
including the `merge-tree --write-tree` check, which writes objects only into a temporary
object directory.
"""

import hashlib
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_store as fixtures
from session_flow import InvalidRequestError, integration


def git(root: Path, *arguments: str) -> str:
    completed = subprocess.run(["git", "-C", str(root), *arguments], capture_output=True, text=True, check=False)
    if completed.returncode:
        raise AssertionError(f"git {arguments}: {completed.stderr}")
    return completed.stdout.strip()


def repository_digest(root: Path) -> dict:
    """Every file under the Git directory with its content hash: any write shows up here."""
    git_dir = root / ".git"
    return {
        str(path.relative_to(git_dir)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(git_dir.rglob("*"))
        if path.is_file()
    }


class SourceRepository:
    """A disposable source repository with helpers to commit, branch and squash."""

    def __init__(self, test: unittest.TestCase, name: str = "source"):
        home = Path(tempfile.mkdtemp(prefix="session-flow-source-"))
        test.addCleanup(shutil.rmtree, home, True)
        self.home = home
        self.root = home / name
        self.root.mkdir()
        git(self.root, "init", "-q", "-b", "main")
        git(self.root, "config", "user.email", "fixture@example.invalid")
        git(self.root, "config", "user.name", "Fixture")
        git(self.root, "config", "commit.gpgsign", "false")
        self.commit("base.txt", "base\n", "Base")

    def commit(self, name: str, text: str, message: str, root=None) -> str:
        where = root or self.root
        path = where / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        git(where, "add", "--", name)
        git(where, "commit", "-q", "-m", message)
        return git(where, "rev-parse", "HEAD")

    def checkout(self, branch: str, create: bool = False) -> None:
        git(self.root, "checkout", "-q", *(["-b"] if create else []), branch)

    def squash_into_main(self, branch: str, message: str = "Squash") -> str:
        self.checkout("main")
        git(self.root, "merge", "-q", "--squash", branch)
        git(self.root, "commit", "-q", "-m", message)
        return git(self.root, "rev-parse", "HEAD")

    def head(self, ref: str = "HEAD") -> str:
        return git(self.root, "rev-parse", ref)


@unittest.skipUnless(fixtures.GIT_AVAILABLE, fixtures.NEEDS_GIT)
class LadderTest(unittest.TestCase):
    def setUp(self):
        self.repo = SourceRepository(self)

    def ask(self, revision: str, target: str = "main", **options) -> dict:
        before = repository_digest(self.repo.root)
        answer = integration.check_integration(self.repo.root, revision, target, **options)
        self.assertEqual(before, repository_digest(self.repo.root), "the source repository changed")
        return answer

    def feature(self, *files: tuple) -> str:
        self.repo.checkout("feature", create=True)
        head = ""
        for name, text in files:
            head = self.repo.commit(name, text, f"Change {name}")
        self.repo.checkout("main")
        return head

    def test_same_commit(self):
        answer = self.ask(self.repo.head())
        self.assertEqual(("integrated", True, "same-commit"), (answer["status"], answer["integrated"], answer["matched"]))
        self.assertEqual(self.repo.head("main"), answer["target"])
        self.assertEqual(["same-commit"], [entry["name"] for entry in answer["checks"]])

    def test_ancestor(self):
        old = self.repo.head()
        self.repo.commit("later.txt", "later\n", "Later")
        answer = self.ask(old)
        self.assertEqual("ancestor", answer["matched"])
        self.assertEqual(["same-commit", "ancestor"], [entry["name"] for entry in answer["checks"]])

    def test_no_added_changes(self):
        head = self.feature(("tmp.txt", "x\n"))
        self.repo.checkout("feature")
        git(self.repo.root, "rm", "-q", "tmp.txt")
        git(self.repo.root, "commit", "-q", "-m", "Revert")
        head = self.repo.head()
        self.repo.checkout("main")
        self.repo.commit("main.txt", "main\n", "Main moves on")
        self.assertEqual("no-added-changes", self.ask(head)["matched"])

    def test_trees_match(self):
        head = self.feature(("a.txt", "a\n"))
        self.repo.commit("a.txt", "a\n", "Same content, separate commit")
        answer = self.ask(head)
        self.assertEqual("trees-match", answer["matched"])

    def test_merge_adds_nothing(self):
        head = self.feature(("a.txt", "a\n"), ("b.txt", "b\n"))
        self.repo.squash_into_main("feature")
        self.repo.commit("c.txt", "c\n", "Unrelated later work")
        answer = self.ask(head)
        self.assertEqual("merge-adds-nothing", answer["matched"])
        self.assertEqual([], answer["skipped"])

    def test_conflicting_squash_merge_is_found_by_patch_id(self):
        self.repo.commit("shared.txt", "one\n", "Shared file")
        head = self.feature(("shared.txt", "two\n"), ("extra.txt", "extra\n"))
        squash = self.repo.squash_into_main("feature")
        self.repo.commit("shared.txt", "three\n", "Main rewrites the shared line")
        answer = self.ask(head)
        outcomes = {entry["name"]: entry["outcome"] for entry in answer["checks"]}
        self.assertEqual("not-matched", outcomes["merge-adds-nothing"], answer)
        self.assertIn("conflicts", answer["checks"][4]["reason"])
        self.assertEqual("squash-patch-id", answer["matched"])
        self.assertEqual(squash, answer["commit"])
        self.assertEqual({"cap": 500, "commits": 2, "walked": 2}, answer["walk"])

    def test_walk_cap_answers_unknown_not_false(self):
        self.repo.commit("shared.txt", "one\n", "Shared file")
        head = self.feature(("shared.txt", "two\n"))
        self.repo.squash_into_main("feature")
        for number in range(3):
            self.repo.commit("shared.txt", f"later {number}\n", f"Later {number}")
        capped = self.ask(head, cap=2)
        self.assertEqual(("unknown", None, None), (capped["status"], capped["integrated"], capped["matched"]))
        self.assertEqual("unknown", capped["checks"][-1]["outcome"])
        self.assertEqual({"cap": 2, "commits": 4, "walked": 2}, capped["walk"])
        self.assertEqual("squash-patch-id", self.ask(head, cap=10)["matched"])

    def test_old_git_skips_merge_tree_and_keeps_going(self):
        head = self.feature(("a.txt", "a\n"))
        self.repo.squash_into_main("feature")
        self.repo.commit("c.txt", "c\n", "Unrelated later work")
        with mock.patch.object(integration, "git_version", return_value=(2, 37, 1)):
            answer = self.ask(head)
        self.assertEqual(["merge-adds-nothing"], answer["skipped"])
        self.assertEqual("2.37.1", answer["git_version"])
        self.assertEqual("squash-patch-id", answer["matched"])
        skipped = [entry for entry in answer["checks"] if entry["outcome"] == "skipped"]
        self.assertIn("2.38", skipped[0]["reason"])

    def test_not_integrated(self):
        head = self.feature(("a.txt", "a\n"))
        self.repo.commit("c.txt", "c\n", "Main moves on")
        answer = self.ask(head)
        self.assertEqual(("not-integrated", False, None), (answer["status"], answer["integrated"], answer["matched"]))
        self.assertEqual(list(integration.LADDER), [entry["name"] for entry in answer["checks"]])

    def test_unrelated_history_is_not_integrated(self):
        git(self.repo.root, "checkout", "-q", "--orphan", "island")
        git(self.repo.root, "rm", "-rq", "--cached", ".")
        head = self.repo.commit("island.txt", "island\n", "Unrelated root")
        answer = self.ask(head)
        self.assertEqual("not-integrated", answer["status"])

    def test_git_version_parses_vendor_suffixes(self):
        for text, expected in (
            ("git version 2.39.3 (Apple Git-146)\n", (2, 39, 3)),
            ("git version 2.43.0.windows.1\n", (2, 43, 0)),
            ("git version 2.38\n", (2, 38, 0)),
        ):
            completed = subprocess.CompletedProcess([], 0, text, "")
            with mock.patch.object(integration, "run_source_git", return_value=completed):
                self.assertEqual(expected, integration.git_version())

    def test_option_like_and_unknown_revisions_are_refused(self):
        for revision in ("--output=/tmp/owned", "-p", "", "a b"):
            with self.assertRaises(InvalidRequestError):
                integration.check_integration(self.repo.root, revision, "main")
        with self.assertRaises(InvalidRequestError):
            integration.check_integration(self.repo.root, "main", "--all")
        with self.assertRaises(InvalidRequestError):
            integration.check_integration(self.repo.root, "no-such-branch", "main")
        with self.assertRaises(InvalidRequestError):
            integration.check_integration(self.repo.home / "missing", "main", "main")


@unittest.skipUnless(fixtures.GIT_AVAILABLE, fixtures.NEEDS_GIT)
class IntegratedCommandTest(fixtures.StoreCase):
    def setUp(self):
        super().setUp()
        self.repo = SourceRepository(self)
        self.repo.checkout("task-a", create=True)
        self.head = self.repo.commit("a.txt", "a\n", "Task A")
        self.repo.squash_into_main("task-a")

    def assign(self, **overrides) -> None:
        assignment = {
            "actor": fixtures.FIXTURE_COORDINATOR,
            "repository": str(self.repo.root),
            "target": "main",
            "checkout": str(self.repo.root),
            "branch": "task-a",
            "base": self.repo.head("main~1"),
            "project_root": str(self.project),
            "work_root": str(self.root),
            "namespace": fixtures.NAMESPACE,
        }
        result = {"outcome": "passed", "summary": "done", "evidence": {"criteria": "c", "revision": self.head}}
        self.patch_record({"assignment": dict(assignment, **overrides), "result": result}, task="A1")

    def test_explicit_values_through_the_payload(self):
        completed, answer = self.run_cli(
            "integrated", {"repository": str(self.repo.root), "revision": self.head, "target": "main"}
        )
        self.assertEqual(0, completed.returncode, completed.stdout)
        result = answer["result"]
        self.assertEqual("integrated", result["status"])
        self.assertEqual({"repository": "payload", "revision": "payload", "target": "payload"}, result["sources"])

    def test_task_identity_reads_assignment_and_result(self):
        self.assign()
        before = repository_digest(self.repo.root)
        completed, answer = self.run_cli("integrated", None, "--seq", "SEQ-001", "--task", "A1")
        self.assertEqual(0, completed.returncode, completed.stdout)
        result = answer["result"]
        self.assertEqual(("integrated", "trees-match"), (result["status"], result["matched"]))
        self.assertEqual(self.head, result["revision"])
        self.assertEqual({"repository": "assignment", "revision": "result", "target": "assignment"}, result["sources"])
        self.assertEqual(before, repository_digest(self.repo.root))

    def test_payload_overrides_the_record(self):
        self.assign()
        target = self.repo.head("main~1")
        completed, answer = self.run_cli("integrated", {"target": target}, "--seq", "SEQ-001", "--task", "A1")
        self.assertEqual(0, completed.returncode, completed.stdout)
        self.assertEqual("not-integrated", answer["result"]["status"])
        self.assertEqual("payload", answer["result"]["sources"]["target"])

    def test_missing_values_and_unknown_keys_are_refused(self):
        completed, answer = self.run_cli("integrated", {"revision": self.head})
        self.assertEqual(1, completed.returncode)
        self.assertEqual("invalid-request", answer["error"]["code"])
        self.assertEqual(["repository", "target"], answer["error"]["detail"]["missing"])
        completed, answer = self.run_cli("integrated", {"fetch": True})
        self.assertEqual("invalid-request", answer["error"]["code"])


if __name__ == "__main__":
    unittest.main()
