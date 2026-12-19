"""Identity allocation across clones of one repository.

Each case builds a bare origin and clones of it in a temporary directory, with the
work root tracked inside the project repository, and drives the real entrypoint.
Every fetch and push stays between those disposable repositories: no test reaches
a network, and "no network" is modelled by a remote URL that no longer resolves.
"""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any, cast
from unittest import mock

import test_store as fixtures
from session_flow import AllocationUnavailableError, InvalidIdentityError, allocation, store

REGISTRY_REF = allocation.DEFAULT_REF
OTHER_NAMESPACE = "0b0e7c51-93b6-4f6e-8a55-5d1f2a6c9e10"


def checked_git(root: Path, *arguments: str) -> str:
    completed = fixtures.git(root, *arguments)
    if completed.returncode:
        raise AssertionError(f"git {arguments}: {completed.stderr}")
    return completed.stdout.strip()


@unittest.skipUnless(fixtures.GIT_AVAILABLE, fixtures.NEEDS_GIT)
class ClonesCase(fixtures.StoreCase):
    """A seed project pushed to a bare origin, and clones that never see each other's commits."""

    def setUp(self):
        super().setUp()
        (self.root / ".gitignore").write_text("/.state/\n", encoding="utf-8")
        fixtures.initialize_repository(self.project)
        home = tempfile.mkdtemp(prefix="session-flow-clones-")
        self.addCleanup(shutil.rmtree, home, True)
        self.home = Path(home)
        self.origin = self.home / "origin.git"
        checked_git(self.home, "init", "--bare", "-b", "main", str(self.origin))
        checked_git(self.project, "remote", "add", "origin", str(self.origin))
        checked_git(self.project, "push", "-u", "origin", "main")
        self.operations = 0

    def publish(self) -> None:
        checked_git(self.project, "add", "-A", "--", "_devdocs")
        fixtures.git(self.project, "commit", "-m", "Publish the work root")
        checked_git(self.project, "push", "origin", "main")

    def bind_registry(self, project=None, **setting) -> dict:
        completed, answer = self.run_cli("bind-namespace", {"allocation": setting}, project=project)
        self.assertEqual(0, completed.returncode, completed.stdout)
        return answer["result"]

    def clone(self, name: str, *options: str) -> Path:
        path = self.home / name
        checked_git(self.home, "clone", *options, str(self.origin), str(path))
        checked_git(path, "config", "user.email", "fixture@example.invalid")
        checked_git(path, "config", "user.name", name)
        return path

    def work_root(self, project: Path) -> Path:
        return project / "_devdocs" / "work"

    def new_item(self, project: Path, count=1, extra=()):
        self.operations += 1
        change = {
            "new": True,
            "scope": "An identity no other clone holds.",
            "metadata": {"title": f"Captured in {project.name}"},
        }
        document = {
            "operation": f"op-capture-{self.operations:04d}",
            "coordinator": "session-add-task",
            "changes": [dict(change) for _ in range(count)] + list(extra),
        }
        return self.run_cli("transition", document, project=project)

    def capture(self, project: Path) -> dict:
        completed, answer = self.new_item(project)
        self.assertEqual(0, completed.returncode, completed.stdout)
        return answer["result"]

    def registered(self) -> dict:
        return json.loads(checked_git(self.origin, "cat-file", "blob", f"{REGISTRY_REF}:{allocation.REGISTRY_FILE}"))


class RegistryAllocationTest(ClonesCase):
    """A namespace bound to a registry hands each clone a different identity."""

    def setUp(self):
        super().setUp()
        self.bind_registry(remote="origin")
        self.publish()
        self.first = self.clone("first")
        self.second = self.clone("second")

    def test_two_clones_that_never_see_each_others_commits_get_different_identities(self):
        one = self.capture(self.first)
        two = self.capture(self.second)
        three = self.capture(self.first)
        self.assertEqual(["SEQ-003"], one["reserved"])
        self.assertEqual(["SEQ-004"], two["reserved"])
        self.assertEqual(["SEQ-005"], three["reserved"])
        self.assertFalse((self.work_root(self.second) / "seq-003").exists())
        self.assertFalse((self.work_root(self.first) / "seq-004").exists())
        self.assertEqual("", checked_git(self.origin, "log", "--format=%s", "main", "--", "_devdocs/work/seq-003"))
        self.assertEqual(5, self.registered()["highest"])

    def test_the_result_and_the_index_name_the_registry_commit(self):
        result = self.capture(self.first)
        tip = checked_git(self.origin, "rev-parse", REGISTRY_REF)
        self.assertEqual(
            [{"seq": "SEQ-003", "remote": "origin", "ref": REGISTRY_REF, "commit": tip, "attempts": 1}],
            result["allocation"],
        )
        entries = cast("Any", store.read_tombstones(self.work_root(self.first))["entries"])
        self.assertEqual(tip, entries[-1]["registry"]["commit"])
        self.assertIn("op-capture-0001", checked_git(self.origin, "log", "-1", "--format=%B", REGISTRY_REF))

    def test_a_reservation_that_loses_the_push_reads_again_and_takes_the_next_identity(self):
        push = allocation.push_registry
        raced = []

        def racing_push(work_root, binding, commit):
            if not raced:
                raced.append(self.capture(self.second)["reserved"][0])
            return push(work_root, binding, commit)

        work_root = self.work_root(self.first)
        namespace = store.read_namespace(work_root)
        with mock.patch.object(allocation, "push_registry", racing_push), mock.patch.object(allocation.time, "sleep"):
            taken = store.reserve_item_id(work_root, "op-raced-0001", namespace)
        self.assertEqual(["SEQ-003"], raced)
        self.assertEqual("SEQ-004", taken)
        reservation = store.registry_reservation(work_root, taken)
        assert reservation is not None
        self.assertEqual(2, reservation["attempts"])

    def test_two_clones_that_would_build_the_same_registry_commit_get_different_identities(self):
        """Same author, instant, operation and parent: without a nonce the losing push is a silent no-op."""
        instant = {"GIT_AUTHOR_DATE": "2026-12-07T10:00:00Z", "GIT_COMMITTER_DATE": "2026-12-07T10:00:00Z"}
        for clone in (self.first, self.second):
            checked_git(clone, "config", "user.name", "same")
        push = allocation.push_registry
        raced = []

        def reserve(clone: Path) -> str:
            work_root = self.work_root(clone)
            return store.reserve_item_id(work_root, "op-same-0001", store.read_namespace(work_root))

        def racing_push(work_root, binding, commit):
            if not raced:
                raced.append(None)
                raced[0] = reserve(self.second)
            return push(work_root, binding, commit)

        with mock.patch.dict(allocation.os.environ, instant), mock.patch.object(
            allocation, "push_registry", racing_push
        ), mock.patch.object(allocation.time, "sleep"):
            taken = reserve(self.first)
        self.assertEqual(["SEQ-003"], raced)
        self.assertEqual("SEQ-004", taken)

    def test_an_operation_with_several_new_records_takes_all_its_identities_in_one_push(self):
        before = int(checked_git(self.origin, "rev-list", "--count", REGISTRY_REF))
        completed, answer = self.new_item(self.first, count=3)
        self.assertEqual(0, completed.returncode, completed.stdout)
        result = answer["result"]
        self.assertEqual(["SEQ-003", "SEQ-004", "SEQ-005"], result["reserved"])
        self.assertEqual(before + 1, int(checked_git(self.origin, "rev-list", "--count", REGISTRY_REF)))
        self.assertEqual(1, len({entry["commit"] for entry in result["allocation"]}))
        self.assertIn("SEQ-003 to SEQ-005", checked_git(self.origin, "log", "-1", "--format=%s", REGISTRY_REF))
        self.assertEqual(["SEQ-006"], self.capture(self.second)["reserved"])

    def test_a_refused_change_in_the_same_operation_costs_no_identity(self):
        stale = {"seq": "SEQ-001", "expect_revision": 99, "metadata": {"priority": "P1"}}
        tip = checked_git(self.origin, "rev-parse", REGISTRY_REF)
        completed, answer = self.new_item(self.first, extra=[stale])
        self.assertEqual("stale-revision", answer["error"]["code"], answer)
        self.assertEqual(tip, checked_git(self.origin, "rev-parse", REGISTRY_REF))
        self.assertEqual([], store.read_tombstones(self.work_root(self.first))["entries"])

    def test_a_branch_cut_before_the_binding_still_reserves_through_the_registry(self):
        root_commit = checked_git(self.first, "rev-list", "--max-parents=0", "HEAD")
        checked_git(self.first, "checkout", "-b", "older", root_commit)
        document = json.loads(store.namespace_path(self.work_root(self.first)).read_text(encoding="utf-8"))
        self.assertNotIn("allocation", document)
        result = self.capture(self.first)
        self.assertEqual(["SEQ-003"], result["reserved"])
        self.assertEqual(REGISTRY_REF, result["allocation"][0]["ref"])
        self.assertEqual(["SEQ-004"], self.capture(self.second)["reserved"])

    def test_a_checkout_that_says_local_allocates_locally_whatever_the_default_branch_binds(self):
        completed, _ = self.run_cli("bind-namespace", {"allocation": "local"}, project=self.first)
        self.assertEqual(0, completed.returncode, completed.stdout)
        tip = checked_git(self.origin, "rev-parse", REGISTRY_REF)
        result = self.capture(self.first)
        self.assertNotIn("allocation", result)
        self.assertEqual(tip, checked_git(self.origin, "rev-parse", REGISTRY_REF))

    def test_an_identity_only_one_clone_holds_raises_the_registry_above_it(self):
        legacy = self.work_root(self.first) / "seq-040"
        legacy.mkdir()
        (legacy / "intent.md").write_text("Captured by a runtime that knew no registry.\n", encoding="utf-8")
        self.assertEqual(["SEQ-041"], self.capture(self.first)["reserved"])
        self.assertEqual(["SEQ-042"], self.capture(self.second)["reserved"])

    def test_a_reservation_leaves_the_checkout_and_the_fetch_head_alone(self):
        self.capture(self.first)
        checked_git(self.second, "fetch", "origin", "main")
        fetch_head = (self.second / ".git" / "FETCH_HEAD").read_text(encoding="utf-8")
        hook = self.second / ".git" / "hooks" / "pre-push"
        hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)
        result = self.capture(self.second)
        self.assertEqual(["SEQ-004"], result["reserved"])
        self.assertEqual(fetch_head, (self.second / ".git" / "FETCH_HEAD").read_text(encoding="utf-8"))
        self.assertEqual("main", checked_git(self.second, "symbolic-ref", "--short", "HEAD"))
        self.assertEqual("", checked_git(self.second, "status", "--porcelain", "--", "_devdocs/work"))
        self.assertTrue(result["commit"]["committed"], result["commit"])

    def test_a_shallow_clone_reserves_and_a_full_clone_stays_full(self):
        shallow = self.clone("shallow", "--depth", "1", "--no-local")
        self.capture(self.first)
        self.assertEqual(["SEQ-004"], self.capture(shallow)["reserved"])
        self.assertEqual(["SEQ-005"], self.capture(self.first)["reserved"])
        self.assertEqual("false", checked_git(self.first, "rev-parse", "--is-shallow-repository"))

    def test_a_clone_without_a_git_identity_still_reserves(self):
        checked_git(self.first, "config", "--unset", "user.email")
        checked_git(self.first, "config", "--unset", "user.name")
        checked_git(self.first, "config", "user.useConfigOnly", "true")
        work_root = self.work_root(self.first)
        isolated = {"HOME": str(self.home), "XDG_CONFIG_HOME": str(self.home), "GIT_CONFIG_NOSYSTEM": "1"}
        with mock.patch.dict(allocation.os.environ, isolated):
            taken = store.reserve_item_id(work_root, "op-anonymous-0001", store.read_namespace(work_root))
        self.assertEqual("SEQ-003", taken)
        self.assertEqual("session-flow", checked_git(self.origin, "log", "-1", "--format=%an", REGISTRY_REF))


class RegistryUnavailableTest(ClonesCase):
    """Without the registry no identity is taken and nothing is written."""

    def setUp(self):
        super().setUp()
        self.bind_registry(remote="origin")
        self.publish()
        self.first = self.clone("first")

    def refused(self, project: Path) -> dict:
        root = self.work_root(project)
        before = fixtures.snapshot(root)
        completed, answer = self.new_item(project)
        self.assertEqual(1, completed.returncode, completed.stdout)
        self.assertEqual("allocation-unavailable", answer["error"]["code"], answer["error"])
        self.assertEqual(before, fixtures.snapshot(root))
        self.assertFalse(store.lock_directory(root).exists())
        return answer["error"]

    def test_without_network_access_the_capture_fails_and_writes_nothing(self):
        checked_git(self.first, "remote", "set-url", "origin", str(self.home / "unreachable.git"))
        error = self.refused(self.first)
        self.assertIn("no identity was taken", error["message"])
        self.assertIn("never choose a SEQ by hand", error["message"])
        self.assertEqual({"remote": "origin", "ref": REGISTRY_REF}, error["detail"])
        self.assertEqual(2, self.registered()["highest"])

    def test_the_capture_succeeds_with_the_next_identity_once_the_remote_answers_again(self):
        checked_git(self.first, "remote", "set-url", "origin", str(self.home / "unreachable.git"))
        self.refused(self.first)
        checked_git(self.first, "remote", "set-url", "origin", str(self.origin))
        self.assertEqual(["SEQ-003"], self.capture(self.first)["reserved"])

    def test_a_clone_with_no_such_remote_is_refused(self):
        checked_git(self.first, "remote", "rename", "origin", "upstream")
        self.assertIn("no Git remote named origin", self.refused(self.first)["message"])

    def test_a_remote_that_refuses_the_registry_ref_is_reported_with_its_reason(self):
        hook = self.origin / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\necho 'registry ref is read-only here' >&2\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)
        error = self.refused(self.first)
        self.assertIn("the remote refused the push", error["message"])
        self.assertIn("pre-receive hook declined", error["message"])
        self.assertEqual(2, self.registered()["highest"])

    def test_a_registry_ref_that_was_deleted_is_restated_by_a_person_and_never_by_a_reservation(self):
        self.capture(self.first)
        checked_git(self.origin, "update-ref", "-d", REGISTRY_REF)
        error = self.refused(self.first)
        self.assertIn("deleted or never created", error["message"])
        self.assertNotEqual(0, fixtures.git(self.origin, "rev-parse", "--verify", "--quiet", REGISTRY_REF).returncode)
        shutil.rmtree(self.work_root(self.first) / "seq-003")
        self.assertEqual(3, self.bind_registry(project=self.first, remote="origin")["registry"]["highest"])
        self.assertEqual(["SEQ-004"], self.capture(self.first)["reserved"])

    def test_a_remote_that_pushes_somewhere_else_than_it_fetches_from_is_refused(self):
        fork = self.home / "fork.git"
        checked_git(self.home, "clone", "--bare", str(self.origin), str(fork))
        tip = checked_git(fork, "rev-parse", REGISTRY_REF)
        checked_git(self.first, "remote", "set-url", "--push", "origin", str(fork))
        self.assertIn("pushes to another URL", self.refused(self.first)["message"])
        self.assertEqual(tip, checked_git(fork, "rev-parse", REGISTRY_REF))

    def test_a_git_that_does_not_answer_is_reported_as_that(self):
        work_root = self.work_root(self.first)
        namespace = store.read_namespace(work_root)
        with mock.patch.object(allocation, "git", lambda *_, **__: None):
            with self.assertRaises(AllocationUnavailableError) as raised:
                store.reserve_item_id(work_root, "op-silent-0001", namespace)
        self.assertIn("did not answer in time", str(raised.exception))
        self.assertNotIn("no Git remote named", str(raised.exception))

    def test_a_registry_that_keeps_moving_is_given_up_on_rather_than_retried_forever(self):
        tips = iter(["%040x" % number for number in range(1, 50)])
        work_root = self.work_root(self.first)
        with mock.patch.object(allocation, "remote_tip", lambda *_: next(tips)), mock.patch.object(
            allocation, "read_registry", lambda *_: 2
        ), mock.patch.object(allocation, "registry_commit", lambda *_: "0" * 40), mock.patch.object(
            allocation, "push_registry", lambda *_: None
        ), mock.patch.object(allocation.time, "sleep"):
            with self.assertRaises(AllocationUnavailableError) as raised:
                store.reserve_item_id(work_root, "op-starved-0001", store.read_namespace(work_root))
        self.assertIn(f"{allocation.ATTEMPTS} times", str(raised.exception))
        self.assertEqual([], store.read_tombstones(work_root)["entries"])

    def test_a_ref_that_holds_another_namespace_is_refused(self):
        binding = {"remote": "origin", "ref": "refs/heads/session-flow/other"}
        allocation.register(self.work_root(self.project), OTHER_NAMESPACE, binding, 7)
        work_root = self.work_root(self.first)
        namespace = cast("Any", dict(store.read_namespace(work_root), allocation=binding))
        with self.assertRaises(InvalidIdentityError) as raised:
            store.reserve_item_id(work_root, "op-foreign-0001", namespace)
        self.assertIn(OTHER_NAMESPACE, str(raised.exception))
        self.assertEqual([], store.read_tombstones(work_root)["entries"])

    def test_a_registry_past_the_last_identity_is_refused_before_anything_is_pushed(self):
        binding = {"remote": "origin", "ref": REGISTRY_REF}
        allocation.register(self.work_root(self.project), fixtures.NAMESPACE, binding, allocation.HIGHEST_NUMBER)
        tip = checked_git(self.origin, "rev-parse", REGISTRY_REF)
        work_root = self.work_root(self.first)
        with self.assertRaises(InvalidIdentityError):
            store.reserve_item_id(work_root, "op-overflow-0001", store.read_namespace(work_root))
        self.assertEqual(tip, checked_git(self.origin, "rev-parse", REGISTRY_REF))
        self.assertEqual([], store.read_tombstones(work_root)["entries"])

    def test_a_malformed_binding_stops_every_mutation_instead_of_falling_back_to_local(self):
        path = store.namespace_path(self.work_root(self.first))
        document = json.loads(path.read_text(encoding="utf-8"))
        document["allocation"] = {"remote": "origin", "ref": "refs/tags/ids"}
        path.write_text(json.dumps(document), encoding="utf-8")
        completed, answer = self.new_item(self.first)
        self.assertEqual(1, completed.returncode, completed.stdout)
        self.assertEqual("invalid-identity", answer["error"]["code"])
        self.assertFalse((self.work_root(self.first) / "seq-003").exists())


class BindRegistryTest(ClonesCase):
    """`bind-namespace` records the registry only after the remote has accepted it."""

    def namespace_document(self, project=None) -> dict:
        root = self.work_root(project or self.project)
        return json.loads(store.namespace_path(root).read_text(encoding="utf-8"))

    def test_binding_creates_the_registry_at_the_highest_identity_this_clone_sees(self):
        result = self.bind_registry(remote="origin")
        self.assertEqual({"remote": "origin", "ref": REGISTRY_REF}, self.namespace_document()["allocation"])
        self.assertEqual({"format": 1, "namespace": fixtures.NAMESPACE, "highest": 2}, self.registered())
        self.assertTrue(result["registry"]["changed"])
        self.assertTrue(result["commit"]["committed"], result["commit"])
        self.assertEqual("", checked_git(self.project, "status", "--porcelain", "--", "_devdocs"))

    def test_a_floor_starts_the_registry_above_identities_this_clone_cannot_see(self):
        self.bind_registry(remote="origin", floor=1089)
        self.assertNotIn("floor", self.namespace_document()["allocation"])
        self.assertEqual(["SEQ-1090"], self.capture(self.project)["reserved"])

    def test_binding_again_raises_the_floor_and_never_lowers_the_registry(self):
        self.bind_registry(remote="origin", floor=50)
        self.assertFalse(self.bind_registry(remote="origin", floor=10)["registry"]["changed"])
        self.assertEqual(50, self.registered()["highest"])
        self.assertTrue(self.bind_registry(remote="origin", floor=60)["registry"]["changed"])
        self.assertEqual(60, self.registered()["highest"])

    def test_a_named_ref_is_used_instead_of_the_default(self):
        ref = "refs/heads/claude/session-flow-ids"
        self.bind_registry(remote="origin", ref=ref)
        self.capture(self.project)
        held = json.loads(checked_git(self.origin, "cat-file", "blob", f"{ref}:{allocation.REGISTRY_FILE}"))
        self.assertEqual(3, held["highest"])
        self.assertNotEqual(0, fixtures.git(self.origin, "rev-parse", "--verify", "--quiet", REGISTRY_REF).returncode)

    def test_an_unreachable_remote_leaves_the_namespace_unbound(self):
        checked_git(self.project, "remote", "set-url", "origin", str(self.home / "unreachable.git"))
        error = self.assert_fails_without_writing(
            "bind-namespace", {"allocation": {"remote": "origin"}}, "allocation-unavailable"
        )
        self.assertIn("did not answer", error["message"])
        self.assertNotIn("allocation", self.namespace_document())

    def test_a_ref_that_cannot_hold_the_registry_is_refused(self):
        for ref in ("session-flow/ids", "refs/tags/ids", "refs/heads/ids..lock", "refs/heads/a.lock/ids"):
            with self.subTest(ref=ref):
                self.assert_fails_without_writing(
                    "bind-namespace", {"allocation": {"ref": ref}}, "invalid-request"
                )

    def test_an_unknown_key_and_a_negative_floor_are_refused(self):
        for setting in ({"branch": "ids"}, {"floor": -1}, {"floor": True}, {"floor": 1000000}, "shared"):
            with self.subTest(setting=setting):
                self.assert_fails_without_writing("bind-namespace", {"allocation": setting}, "invalid-request")

    def test_a_remote_or_ref_that_could_be_read_as_something_else_is_refused(self):
        for setting in ({"remote": "-o"}, {"remote": "origin\n"}, {"remote": "a/b"}, {"ref": REGISTRY_REF + "\n"}):
            with self.subTest(setting=setting):
                self.assert_fails_without_writing("bind-namespace", {"allocation": setting}, "invalid-request")

    def test_local_is_recorded_and_leaves_the_registry_on_the_remote(self):
        self.bind_registry(remote="origin")
        completed, answer = self.run_cli("bind-namespace", {"allocation": "local"})
        self.assertEqual(0, completed.returncode, completed.stdout)
        self.assertEqual({"mode": "local"}, answer["result"]["registry"])
        self.assertEqual("local", self.namespace_document()["allocation"])
        self.assertEqual(2, self.registered()["highest"])
        self.assertNotIn("allocation", self.capture(self.project))

    def test_binding_the_same_registry_again_changes_nothing(self):
        self.bind_registry(remote="origin")
        again = self.bind_registry(remote="origin")
        self.assertFalse(again["changed"])
        self.assertFalse(again["registry"]["changed"])

    def test_moving_to_another_ref_carries_the_highest_identity_across(self):
        other = "refs/heads/session-flow/moved"
        self.bind_registry(remote="origin", floor=50)
        self.assertEqual(50, self.bind_registry(remote="origin", ref=other)["registry"]["highest"])
        self.assertEqual(other, self.namespace_document()["allocation"]["ref"])
        self.assertEqual(["SEQ-051"], self.capture(self.project)["reserved"])

    def test_a_malformed_stored_binding_is_replaced_by_a_new_bind(self):
        path = store.namespace_path(self.root)
        document = self.namespace_document()
        document["allocation"] = {"remote": "origin", "ref": "refs/tags/ids"}
        path.write_text(json.dumps(document), encoding="utf-8")
        self.bind_registry(remote="origin")
        self.assertEqual({"remote": "origin", "ref": REGISTRY_REF}, self.namespace_document()["allocation"])

    def test_binding_a_repository_keeps_the_registry_binding(self):
        self.bind_registry(remote="origin")
        (self.project / "sibling").mkdir()
        completed, answer = self.run_cli(
            "bind-namespace", {"repository": {"name": "sibling", "path": "../../sibling"}}
        )
        self.assertEqual(0, completed.returncode, completed.stdout)
        self.assertIn("sibling", [entry["name"] for entry in self.namespace_document()["repositories"]])
        self.assertEqual({"remote": "origin", "ref": REGISTRY_REF}, self.namespace_document()["allocation"])


class LocalAllocationTest(ClonesCase):
    """Without a registry a clone still avoids every identity on a ref it has fetched.

    The seed's tombstone index is local state, so a clone starts from the one stored item.
    """

    def setUp(self):
        super().setUp()
        self.first = self.clone("first")
        self.second = self.clone("second")

    def test_an_identity_on_a_fetched_branch_is_taken_before_it_is_merged(self):
        checked_git(self.first, "checkout", "-b", "feature")
        self.assertEqual(["SEQ-002"], self.capture(self.first)["reserved"])
        checked_git(self.first, "push", "origin", "feature")
        checked_git(self.second, "fetch", "origin")
        self.assertFalse((self.work_root(self.second) / "seq-002").exists())
        self.assertIn("SEQ-002", store.taken_ids(self.work_root(self.second)))
        self.assertEqual(["SEQ-003"], self.capture(self.second)["reserved"])

    def test_an_identity_on_another_local_branch_is_taken_even_without_the_local_index(self):
        checked_git(self.first, "checkout", "-b", "feature")
        self.capture(self.first)
        checked_git(self.first, "checkout", "main")
        shutil.rmtree(store.state_directory(self.work_root(self.first)))
        self.assertFalse((self.work_root(self.first) / "seq-002").exists())
        self.assertEqual(["SEQ-003"], self.capture(self.first)["reserved"])

    def test_local_allocation_reports_no_registry_and_reaches_no_remote(self):
        checked_git(self.first, "remote", "set-url", "origin", str(self.home / "unreachable.git"))
        result = self.capture(self.first)
        self.assertEqual(["SEQ-002"], result["reserved"])
        self.assertNotIn("allocation", result)

    def test_two_clones_that_have_not_fetched_each_other_still_collide(self):
        """The limit the registry removes, kept visible so the local mode is not mistaken for safe."""
        self.assertEqual(self.capture(self.first)["reserved"], self.capture(self.second)["reserved"])

    def test_a_root_outside_any_repository_allocates_as_before(self):
        loose = Path(tempfile.mkdtemp(prefix="session-flow-loose-"))
        self.addCleanup(shutil.rmtree, loose, True)
        shutil.copytree(fixtures.FIXTURES / "root", loose / "work")
        self.assertEqual(set(), allocation.ids_on_refs(loose / "work"))
        self.assertEqual("SEQ-003", store.next_item_id(loose / "work"))


class DoctorAllocationTest(ClonesCase):
    """`doctor` says how identities are allocated and what local allocation leaves open."""

    def storage(self, project=None) -> dict:
        completed, answer = self.run_cli("doctor", project=project)
        self.assertEqual(0, completed.returncode, completed.stderr)
        return answer["result"]["storage"]

    def test_local_allocation_beside_a_remote_is_named_as_a_limitation(self):
        storage = self.storage()
        self.assertEqual({"mode": "local"}, storage["allocation"])
        self.assertTrue(any("allocate the same SEQ" in line for line in storage["limitations"]))

    def test_a_bound_registry_is_reported_with_its_last_known_state(self):
        self.bind_registry(remote="origin")
        self.capture(self.project)
        storage = self.storage()
        self.assertEqual(
            {"mode": "registry", "remote": "origin", "ref": REGISTRY_REF, "last_known_highest": 3},
            storage["allocation"],
        )
        self.assertFalse(any("allocate the same SEQ" in line for line in storage["limitations"]))

    def test_doctor_reports_what_it_last_saw_and_reaches_no_remote(self):
        self.bind_registry(remote="origin")
        self.publish()
        clone = self.clone("first")
        self.assertIsNone(self.storage(clone)["allocation"]["last_known_highest"])
        self.capture(clone)
        self.capture(self.project)
        checked_git(clone, "remote", "set-url", "origin", str(self.home / "unreachable.git"))
        self.assertEqual(4, self.registered()["highest"])
        self.assertEqual(3, self.storage(clone)["allocation"]["last_known_highest"])


if __name__ == "__main__":
    unittest.main()
