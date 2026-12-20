"""Root lock, identity reservation, tombstones, and operation-journal behaviour.

Every rejection here must happen before a write, so the write-sensitive cases run
the real entrypoint against a temporary work root and compare a file snapshot
taken before and after the call. Only the temporary root is ever mutated.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any, Dict, Optional, cast
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_ROOT = REPO_ROOT / "scripts"
ENTRYPOINT = SCRIPTS_ROOT / "session-flow.py"
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "lifecycle" / "store"
NAMESPACE = "6f1d4a02-3c58-4a1e-9b77-0c2f8d5e4411"
FIXTURE_COORDINATOR = "session-next"
TAKEOVER_AUTHORITY = {
    "actor": "maintainer",
    "authority": {"source": "user-request", "revision": "2026-09-07T11:00:00Z"},
    "scope": ["reassign"],
    "decided_at": "2026-09-07T11:30:00Z",
}

if str(SCRIPTS_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT))

from session_flow import (  # noqa: E402
    InvalidIdentityError,
    InvalidRequestError,
    MissingAuthorityError,
    RootBusyError,
    records,
    store,
)
from session_flow._types import Identity, JSONObject, Record, Request  # noqa: E402

GIT_AVAILABLE = shutil.which("git") is not None
NEEDS_GIT = "git is required to version the work root"


def git(root: Path, *arguments) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(root), *arguments], capture_output=True, text=True, check=False
    )


def initialize_repository(root: Path) -> None:
    git(root, "init", "-b", "main")
    git(root, "config", "user.email", "fixture@example.invalid")
    git(root, "config", "user.name", "Fixture Coordinator")
    git(root, "add", "-A")
    git(root, "commit", "-m", "Initialize synthetic work records")


def payload(name: str) -> Dict[str, Any]:
    return json.loads((FIXTURES / "payloads" / name).read_text(encoding="utf-8"))


def snapshot(root: Path) -> dict:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def read_owner(root: Path) -> Dict[str, Any]:
    """The recorded lock owner; the tests that call this expect one to exist."""
    owner = store.read_owner(root)
    assert owner is not None
    return owner


def load_operation(root: Path, operation_id: str) -> Dict[str, Any]:
    """The journal of an operation; the tests that call this expect it to exist."""
    journal = store.load_operation(root, operation_id)
    assert journal is not None
    return journal


def temporary_files(root: Path) -> list:
    return [str(path) for path in root.rglob(store.TEMPORARY_PREFIX + "*")]


class StoreCase(unittest.TestCase):
    """A disposable project holding a copy of the synthetic work root."""

    def setUp(self):
        directory = tempfile.mkdtemp(prefix="session-flow-store-")
        self.addCleanup(shutil.rmtree, directory, True)
        self.project = Path(directory)
        self.root = self.project / "_devdocs" / "work"
        shutil.copytree(FIXTURES / "root", self.root)
        self.seed_claim()

    def patch_record(self, patch: dict, seq="SEQ-001", task=None) -> dict:
        """Edit a fixture record in place, leaving its revision where the payloads expect it."""
        path = store.record_path(self.root, seq, task)
        current = records.read_record(path)
        metadata = store.patch_metadata(current["metadata"], patch)
        records.write_record_file(
            path, records.render_record(metadata, current["scope"], current["body"])
        )
        return metadata

    def seed_claim(self, actor=FIXTURE_COORDINATOR, seq="SEQ-001", task=None) -> dict:
        """Claim a fixture record: no command may change a lifecycle without a claim."""
        claim = {
            "actor": actor,
            "coordinator": actor,
            "host": "fixture",
            "claimed_at": "2026-09-07T11:00:00Z",
            "allowed_paths": [],
        }
        self.patch_record({store.CLAIM_FIELD: claim}, seq, task)
        return claim

    def accept_fixture(self, seq="SEQ-001", task=None) -> None:
        """Give a fixture record an acceptance naming its current scope: `claim` needs one."""
        path = store.record_path(self.root, seq, task)
        fingerprint = records.scope_fingerprint(records.read_record(path))
        acceptance = {
            "actor": "user:fixture",
            "accepted_at": "2026-09-07T10:00:00Z",
            "authority": {"source": "user request", "revision": "2026-09-07T10:00:00Z"},
            "fingerprint": fingerprint,
            "scope": ["implement", "verify"],
        }
        self.patch_record({"acceptance": acceptance}, seq, task)

    def drop_claim(self, seq="SEQ-001", task=None) -> None:
        self.patch_record({store.CLAIM_FIELD: None}, seq, task)

    def request(self, command: str, document=None, seq=None, task=None) -> Request:
        # Deliberately partial: `board_path`, `html` and `name` stay absent, as these tests always built it.
        return cast("Request", {
            "protocol": 1,
            "command": command,
            "project_root": str(self.project),
            "work_root": str(self.root),
            "sequence_path": str(self.project / "_devdocs" / "SEQUENCE.md"),
            "namespace": None,
            "seq": seq,
            "task": task,
            "input": document,
            "config": {},
        })

    def payload_file(self, document: dict) -> Path:
        path = self.project / ("payload-%d.json" % len(list(self.project.glob("payload-*.json"))))
        path.write_text(json.dumps(document), encoding="utf-8")
        return path

    def run_cli(self, command: str, document=None, *arguments, project=None):
        root = self.project if project is None else project
        call = [sys.executable, "-B", str(ENTRYPOINT), command, "--project-root", str(root)]
        if document is not None:
            call += ["--input", str(self.payload_file(document))]
        completed = subprocess.run(call + list(arguments), capture_output=True, text=True, check=False)
        return completed, json.loads(completed.stdout)

    def assert_fails_without_writing(
        self, command: str, document: Optional[dict], code: str
    ) -> dict:
        before = snapshot(self.root)
        completed, answer = self.run_cli(command, document)
        self.assertEqual(1, completed.returncode, completed.stdout)
        self.assertFalse(answer["ok"])
        self.assertEqual(code, answer["error"]["code"], answer["error"]["message"])
        self.assertEqual(before, snapshot(self.root))
        return answer["error"]

    def install_owner(self, fixture: str, **overrides) -> dict:
        document = json.loads((FIXTURES / "lock" / fixture).read_text(encoding="utf-8"))
        document.update(overrides)
        store.lock_directory(self.root).mkdir(parents=True)
        store.write_json(store.owner_path(self.root), document)
        return document

    def install_prepared_operation(self, document=None) -> str:
        document = document or {"operation": "op-interrupted-0001"}
        operation_id = document["operation"]
        store.write_json(
            store.operation_path(self.root, operation_id),
            {
                "format": 1,
                "operation": operation_id,
                "command": "transition",
                "state": "prepared",
                "payload_fingerprint": records.digest(document),
                "changes": [],
            },
        )
        return operation_id

    def record_metadata(self, seq="SEQ-001", task=None) -> dict:
        return records.read_record(store.record_path(self.root, seq, task))["metadata"]


class OperationIdTest(unittest.TestCase):
    def test_a_missing_operation_gets_a_fresh_generated_id(self):
        first = store.with_operation_id({"seq": "SEQ-001"})
        second = store.with_operation_id({"seq": "SEQ-001"})
        self.assertRegex(cast("str", first["operation"]), r"^op-[0-9a-f-]{36}$")
        self.assertNotEqual(first["operation"], second["operation"])

    def test_a_supplied_operation_is_kept(self):
        document = {"operation": "op-kept"}
        self.assertIs(document, store.with_operation_id(cast("JSONObject", document)))


class RootLockTest(StoreCase):
    """The lock is a directory created exclusively, released only by its owner."""

    def test_the_first_lock_records_host_coordinator_and_token(self):
        ownership = store.acquire_lock(self.root, "session-next")
        self.addCleanup(store.release_lock, self.root, ownership)
        self.assertTrue(store.lock_directory(self.root).is_dir())
        owner = read_owner(self.root)
        self.assertEqual(store.current_host(), owner["host"])
        self.assertEqual("session-next", owner["coordinator"])
        self.assertEqual(os.getpid(), owner["pid"])
        self.assertEqual(ownership["token"], owner["token"])

    def test_a_second_coordinator_is_refused_and_told_who_holds_the_root(self):
        ownership = store.acquire_lock(self.root, "session-next")
        self.addCleanup(store.release_lock, self.root, ownership)
        with self.assertRaises(RootBusyError) as raised:
            store.acquire_lock(self.root, "session-delegation")
        self.assertEqual("alive", raised.exception.detail["liveness"])
        self.assertIn("session-next", str(raised.exception))

    def test_only_the_matching_lock_is_released(self):
        ownership = store.acquire_lock(self.root, "session-next")
        with self.assertRaises(RootBusyError):
            store.release_lock(self.root, {"token": "0" * 32})
        self.assertTrue(store.owner_path(self.root).is_file())
        store.release_lock(self.root, ownership)
        self.assertFalse(store.lock_directory(self.root).exists())

    def test_an_expired_timestamp_never_releases_a_live_owner(self):
        self.install_owner("live-owner.json", host=store.current_host(), pid=os.getpid())
        with self.assertRaises(RootBusyError):
            store.acquire_lock(self.root, "session-next")
        with self.assertRaises(RootBusyError) as raised:
            store.acquire_lock(self.root, "session-next", {"reason": "the timestamp looks old"})
        self.assertEqual("alive", raised.exception.detail["liveness"])

    def test_a_takeover_needs_the_owner_to_be_gone(self):
        held = self.install_owner("gone-owner.json", host=store.current_host())
        self.assertEqual("gone", store.owner_liveness(store.read_owner(self.root)))
        with self.assertRaises(RootBusyError):
            store.acquire_lock(self.root, "session-next")
        ownership = store.acquire_lock(self.root, "session-next", {"reason": "owner process is gone"})
        self.assertEqual(held["token"], cast("Any", ownership["took_over_from"])["token"])
        self.assertEqual(ownership["token"], cast("Any", read_owner(self.root))["token"])

    def test_an_unrecorded_owner_can_be_taken_over(self):
        store.lock_directory(self.root).mkdir(parents=True)
        self.assertEqual("unrecorded", store.owner_liveness(store.read_owner(self.root)))
        ownership = store.acquire_lock(self.root, "session-next", {"reason": "no owner was recorded"})
        self.assertEqual(store.current_host(), ownership["host"])

    def test_a_takeover_stops_while_a_prepared_operation_waits(self):
        self.install_owner("gone-owner.json", host=store.current_host())
        operation_id = self.install_prepared_operation()
        with self.assertRaises(RootBusyError) as raised:
            store.acquire_lock(self.root, "session-next", {"reason": "owner process is gone"})
        self.assertIn("reconcile", str(raised.exception))
        self.assertEqual([operation_id], raised.exception.detail["pending_operations"])

    def test_competing_coordinators_have_one_effective_owner(self):
        taken, refused = [], []
        barrier = threading.Barrier(8)

        def contend():
            barrier.wait()
            try:
                taken.append(store.acquire_lock(self.root, "session-next"))
            except RootBusyError:
                refused.append(True)

        threads = [threading.Thread(target=contend) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(1, len(taken))
        self.assertEqual(7, len(refused))
        self.assertEqual(taken[0]["token"], read_owner(self.root)["token"])


class ReservationTest(StoreCase):
    """Identities are allocated against retained items and the tombstone index."""

    def test_reservation_skips_retained_items_and_tombstoned_identities(self):
        self.assertEqual({"SEQ-001", "SEQ-002"}, store.taken_ids(self.root))
        self.assertEqual("SEQ-003", store.next_item_id(self.root))

    def test_a_crashed_reservation_keeps_its_identity_taken(self):
        first = store.reserve_item_id(self.root, "op-crash-0002")
        self.assertEqual("SEQ-003", first)
        self.assertFalse((self.root / "seq-003").exists())
        self.assertEqual("SEQ-004", store.reserve_item_id(self.root, "op-next-0003"))
        entries = {entry["seq"]: entry for entry in cast("Any", store.read_tombstones(self.root)["entries"])}
        self.assertEqual("op-crash-0002", entries["SEQ-003"]["operation"])
        self.assertEqual({"SEQ-001", "SEQ-002", "SEQ-003", "SEQ-004"}, store.taken_ids(self.root))

    def test_an_alias_in_the_index_is_never_reallocated(self):
        document = store.read_tombstones(self.root)
        document["entries"].append(
            {"seq": "SEQ-009", "state": "retired", "aliases": ["SEQ-011", "legacy-task-0042"]}
        )
        store.write_json(store.tombstones_path(self.root), document)
        self.assertEqual("SEQ-012", store.next_item_id(self.root))
        self.assertIn("legacy-task-0042", store.taken_ids(self.root))


class TransitionTest(StoreCase):
    """The transition sequence, its journal, and its rejections."""

    def test_a_transition_applies_the_change_and_journals_both_hashes(self):
        before_text = (self.root / "seq-001" / "intent.md").read_text(encoding="utf-8")
        completed, answer = self.run_cli("transition", payload("lifecycle-change.json"))
        self.assertEqual(0, completed.returncode, completed.stderr)
        result = answer["result"]
        self.assertEqual("applied", result["state"])
        self.assertFalse(result["replayed"])
        self.assertEqual(NAMESPACE, result["namespace"])
        self.assertEqual(2, result["records"][0]["revision"])
        self.assertIn("views", result)

        metadata = self.record_metadata()
        self.assertEqual("active", metadata["lifecycle"])
        self.assertEqual(2, metadata["revision"])

        after_text = (self.root / "seq-001" / "intent.md").read_text(encoding="utf-8")
        journal = load_operation(self.root, "op-lifecycle-0001")
        self.assertEqual("applied", journal["state"])
        self.assertEqual(records.digest(before_text), journal["changes"][0]["before"])
        self.assertEqual(records.digest(after_text), journal["changes"][0]["after"])
        self.assertEqual([], temporary_files(self.root))

    def test_the_scope_and_prose_survive_a_metadata_only_transition(self):
        original = records.read_record(self.root / "seq-001" / "intent.md")
        self.run_cli("transition", payload("lifecycle-change.json"))
        updated = records.read_record(self.root / "seq-001" / "intent.md")
        self.assertEqual(original["scope"], updated["scope"])
        self.assertEqual(original["body"], updated["body"])

    def test_a_stale_expected_revision_fails_before_any_write(self):
        error = self.assert_fails_without_writing(
            "transition", payload("stale-revision.json"), "stale-revision"
        )
        self.assertEqual(1, error["detail"]["held"])
        self.assertEqual(9, error["detail"]["expected"])

    def test_a_second_transition_applies_on_the_new_revision(self):
        self.run_cli("transition", payload("lifecycle-change.json"))
        document = payload("lifecycle-change.json")
        document["operation"] = "op-lifecycle-0002"
        document["changes"][0]["expect_revision"] = 2
        document["changes"][0]["metadata"] = {"lifecycle": "blocked"}
        completed, answer = self.run_cli("transition", document)
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(3, self.record_metadata()["revision"])

    def test_retrying_an_applied_operation_returns_the_prior_result(self):
        _, first = self.run_cli("transition", payload("lifecycle-change.json"))
        after_first = snapshot(self.root)
        completed, second = self.run_cli("transition", payload("lifecycle-change.json"))
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertTrue(second["result"]["replayed"])
        self.assertEqual(first["result"]["records"], second["result"]["records"])
        self.assertEqual(2, self.record_metadata()["revision"])
        self.assertEqual(after_first["seq-001/intent.md"], snapshot(self.root)["seq-001/intent.md"])

    def test_reusing_an_operation_identity_with_another_payload_fails(self):
        self.run_cli("transition", payload("lifecycle-change.json"))
        error = self.assert_fails_without_writing(
            "transition", payload("conflicting-change.json"), "invalid-identity"
        )
        self.assertEqual("op-lifecycle-0001", error["detail"]["operation"])
        self.assertEqual("active", self.record_metadata()["lifecycle"])

    def test_a_prepared_operation_blocks_another_operation(self):
        self.install_prepared_operation()
        error = self.assert_fails_without_writing(
            "transition", payload("lifecycle-change.json"), "root-busy"
        )
        self.assertIn("reconcile", error["message"])

    def test_retrying_a_prepared_operation_is_refused_rather_than_repeated(self):
        document = payload("lifecycle-change.json")
        self.install_prepared_operation(document)
        error = self.assert_fails_without_writing("transition", document, "root-busy")
        self.assertEqual("prepared", error["detail"]["state"])

    def test_a_new_item_reserves_the_next_identity_at_revision_one(self):
        completed, answer = self.run_cli("transition", payload("new-item.json"))
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(["SEQ-003"], answer["result"]["reserved"])
        metadata = self.record_metadata("SEQ-003")
        self.assertEqual(1, metadata["revision"])
        self.assertEqual(NAMESPACE, metadata["namespace"])
        self.assertEqual("captured", metadata["lifecycle"])
        reserved = [entry["seq"] for entry in cast("Any", store.read_tombstones(self.root)["entries"])]
        self.assertIn("SEQ-003", reserved)

    def test_a_change_without_an_expected_revision_is_refused(self):
        document = payload("lifecycle-change.json")
        document["changes"][0].pop("expect_revision")
        self.assert_fails_without_writing("transition", document, "invalid-request")

    def test_two_changes_to_one_record_are_refused(self):
        document = payload("lifecycle-change.json")
        document["changes"].append(dict(document["changes"][0]))
        self.assert_fails_without_writing("transition", document, "invalid-request")

    def intercept_canonical_write(self, replacement):
        original = store.apply_planned_changes
        store.apply_planned_changes = replacement
        self.addCleanup(setattr, store, "apply_planned_changes", original)
        return original

    def test_the_prepared_operation_is_durable_before_the_records_are_replaced(self):
        observed = {}

        def observe(plan):
            observed["journal"] = load_operation(self.root, "op-lifecycle-0001")
            observed["record"] = (self.root / "seq-001" / "intent.md").read_text(encoding="utf-8")
            return original(plan)

        original = self.intercept_canonical_write(observe)
        store.transition(self.request("transition", payload("lifecycle-change.json")))
        journal = observed["journal"]
        self.assertEqual("prepared", journal["state"])
        self.assertEqual(records.digest(observed["record"]), journal["changes"][0]["before"])
        self.assertNotEqual(journal["changes"][0]["before"], journal["changes"][0]["after"])
        self.assertEqual(2, self.record_metadata()["revision"])

    def test_an_interrupted_canonical_write_leaves_a_reconcilable_operation(self):
        def interrupt(plan):
            raise KeyboardInterrupt("the coordinator was stopped mid-write")

        self.intercept_canonical_write(interrupt)
        with self.assertRaises(KeyboardInterrupt):
            store.transition(self.request("transition", payload("lifecycle-change.json")))
        journal = load_operation(self.root, "op-lifecycle-0001")
        self.assertEqual("prepared", journal["state"])
        self.assertEqual(1, self.record_metadata()["revision"])
        self.assertFalse(store.lock_directory(self.root).exists())

        following = payload("lifecycle-change.json")
        following["operation"] = "op-lifecycle-0009"
        error = self.assert_fails_without_writing("transition", following, "root-busy")
        self.assertEqual(["op-lifecycle-0001"], error["detail"]["pending_operations"])

    def test_the_journal_names_the_coordinator_that_applied_it(self):
        self.run_cli("transition", payload("lifecycle-change.json"))
        owner = load_operation(self.root, "op-lifecycle-0001")["owner"]
        self.assertEqual("session-next", owner["coordinator"])
        self.assertEqual(store.current_host(), owner["host"])
        self.assertIn("token", owner)

    def test_a_takeover_request_that_is_not_an_object_is_refused(self):
        document = payload("lifecycle-change.json")
        document["takeover"] = True
        self.assert_fails_without_writing("transition", document, "invalid-request")

    def test_a_transition_without_a_payload_is_refused(self):
        completed, answer = self.run_cli("transition")
        self.assertEqual(1, completed.returncode)
        self.assertEqual("invalid-request", answer["error"]["code"])

    def test_a_locked_root_refuses_a_transition_without_writing(self):
        ownership = store.acquire_lock(self.root, "session-delegation")
        self.addCleanup(store.release_lock, self.root, ownership)
        error = self.assert_fails_without_writing(
            "transition", payload("lifecycle-change.json"), "root-busy"
        )
        self.assertEqual("session-delegation", error["detail"]["owner"]["coordinator"])

    def test_the_lock_is_released_after_an_applied_transition(self):
        self.run_cli("transition", payload("lifecycle-change.json"))
        self.assertFalse(store.lock_directory(self.root).exists())

    def test_the_lock_is_released_after_a_rejected_transition(self):
        self.run_cli("transition", payload("stale-revision.json"))
        self.assertFalse(store.lock_directory(self.root).exists())


class LifecycleGuardTest(StoreCase):
    """Every existing-record mutation is judged against the transition table and the claim."""

    def setUp(self):
        super().setUp()
        self.accept_fixture(task="A1")

    def change(self, lifecycle: str, expect_revision=1, **fields) -> dict:
        document = payload("lifecycle-change.json")
        document.update(fields)
        document["changes"][0].update(
            {"expect_revision": expect_revision, "metadata": {"lifecycle": lifecycle}}
        )
        return document

    def test_an_illegal_change_from_a_coordinator_holding_no_claim_is_refused(self):
        """The phase 4A reproduction: `done` to `captured`, sent by a coordinator with no claim."""
        self.patch_record({"lifecycle": "done", store.CLAIM_FIELD: None})
        error = self.assert_fails_without_writing(
            "transition", self.change("captured", coordinator="stranger"), "invalid-identity"
        )
        self.assertIn("done work cannot become captured", error["message"])
        self.assertEqual("captured", error["detail"]["requested"])
        self.assertEqual("done", self.record_metadata()["lifecycle"])

    def test_an_illegal_change_is_refused_even_from_the_claim_holder(self):
        self.patch_record({"lifecycle": "done"})
        self.assert_fails_without_writing("transition", self.change("captured"), "invalid-identity")

    def test_a_lifecycle_value_outside_the_vocabulary_is_refused(self):
        self.assert_fails_without_writing("transition", self.change("nearly-done"), "invalid-request")

    def test_an_unclaimed_record_cannot_change_its_lifecycle_at_all(self):
        self.drop_claim()
        error = self.assert_fails_without_writing(
            "transition", self.change("active"), "missing-authority"
        )
        self.assertIn("carries no claim", error["message"])
        self.assertIn("`claim` command", error["message"])

    def test_a_lifecycle_change_from_an_actor_without_the_claim_is_refused(self):
        error = self.assert_fails_without_writing(
            "transition", self.change("active", actor="agent:stranger"), "missing-authority"
        )
        self.assertEqual(FIXTURE_COORDINATOR, error["detail"]["actor"])
        self.assertIn("only the claiming actor", error["message"])

    def test_the_claiming_actor_changes_the_lifecycle(self):
        completed, _ = self.run_cli("transition", self.change("active", actor=FIXTURE_COORDINATOR))
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual("active", self.record_metadata()["lifecycle"])

    def test_one_unclaimed_record_refuses_the_whole_operation(self):
        error = self.assert_fails_without_writing(
            "transition", payload("two-record-change.json"), "missing-authority"
        )
        self.assertIn("SEQ-001/A1", error["message"])

    def test_accepting_captured_work_precedes_any_claim(self):
        self.patch_record({"lifecycle": "captured", store.CLAIM_FIELD: None})
        completed, _ = self.run_cli("transition", self.change("accepted"))
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual("accepted", self.record_metadata()["lifecycle"])

    def test_a_claim_starts_the_work_and_an_applicable_result_closes_it_through_the_guard(self):
        self.assertEqual("accepted", self.record_metadata(task="A1")["lifecycle"])
        completed, _ = self.run_cli("claim", payload("claim.json"))
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual("active", self.record_metadata(task="A1")["lifecycle"])
        completed, _ = self.run_cli("record-result", payload("result.json"))
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual("done", self.record_metadata(task="A1")["lifecycle"])

    def test_reopening_done_work_still_needs_a_correction(self):
        self.patch_record({"lifecycle": "done"})
        error = self.assert_fails_without_writing(
            "transition", self.change("active"), "missing-authority"
        )
        self.assertIn("correction", error["message"])

    def test_a_reopening_with_a_correction_is_applied(self):
        self.patch_record({"lifecycle": "done"})
        correction = {"reason": "the delivery never happened", "actor": "maintainer"}
        completed, _ = self.run_cli("transition", self.change("active", correction=correction))
        self.assertEqual(0, completed.returncode, completed.stderr)
        metadata = self.record_metadata()
        self.assertEqual("active", metadata["lifecycle"])
        self.assertEqual([correction], metadata["corrections"])

    def test_a_reopening_appends_to_the_corrections_already_recorded(self):
        earlier = {"reason": "an earlier reopening", "actor": "maintainer"}
        self.patch_record({"lifecycle": "done", "corrections": [earlier]})
        correction = {"reason": "the evidence was stale", "actor": "maintainer"}
        completed, _ = self.run_cli("transition", self.change("active", correction=correction))
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual([earlier, correction], self.record_metadata()["corrections"])

    def record_change(self, command, lifecycle="active", **fields):
        document: Dict[str, Any] = payload("acceptance.json") if command == "accept" else {"expect_revision": 1}
        document["actor"] = FIXTURE_COORDINATOR
        document.update(fields)
        if command == "accept":
            document["lifecycle"] = lifecycle
        else:
            document["metadata"] = {"lifecycle": lifecycle}
        return document

    def assert_record_refused(self, command, document):
        before = snapshot(self.root)
        completed, answer = self.run_cli(command, document, "--seq", "SEQ-001")
        self.assertEqual(1, completed.returncode, completed.stdout)
        self.assertEqual("missing-authority", answer["error"]["code"])
        self.assertEqual(before, snapshot(self.root))
        return answer["error"]

    def test_accept_and_revise_refuse_unclaimed_lifecycle_changes(self):
        """Claim ownership is enforced on every path, including direct record writes."""
        self.drop_claim()
        for command in ("revise", "accept"):
            with self.subTest(command=command):
                error = self.assert_record_refused(command, self.record_change(command))
                self.assertIn("carries no claim", error["message"])

    def test_accept_and_revise_refuse_a_non_holding_actor(self):
        for command in ("revise", "accept"):
            with self.subTest(command=command):
                error = self.assert_record_refused(
                    command, self.record_change(command, actor="agent:stranger")
                )
                self.assertEqual(FIXTURE_COORDINATOR, error["detail"]["actor"])

    def test_accept_and_revise_allow_the_claim_holder(self):
        for command in ("revise", "accept"):
            with self.subTest(command=command):
                self.patch_record({"lifecycle": "accepted", "revision": 1})
                completed, answer = self.run_cli(
                    command, self.record_change(command), "--seq", "SEQ-001"
                )
                self.assertEqual(0, completed.returncode, answer)
                self.assertEqual("active", self.record_metadata()["lifecycle"])

    def test_initial_acceptance_is_exempt_on_each_record_path(self):
        for command in ("revise", "accept"):
            with self.subTest(command=command):
                self.patch_record({"lifecycle": "captured", "revision": 1, store.CLAIM_FIELD: None})
                completed, answer = self.run_cli(
                    command, self.record_change(command, "accepted"), "--seq", "SEQ-001"
                )
                self.assertEqual(0, completed.returncode, answer)
                self.assertEqual("accepted", self.record_metadata()["lifecycle"])

    def test_unchanged_lifecycle_needs_no_claim_on_each_record_path(self):
        self.drop_claim()
        for command in ("revise", "accept"):
            with self.subTest(command=command):
                self.patch_record({"revision": 1})
                completed, answer = self.run_cli(
                    command, self.record_change(command, "accepted"), "--seq", "SEQ-001"
                )
                self.assertEqual(0, completed.returncode, answer)

    def test_a_revision_without_lifecycle_needs_no_claim(self):
        self.drop_claim()
        completed, answer = self.run_cli(
            "revise", {"expect_revision": 1, "body": "Progress recorded."}, "--seq", "SEQ-001"
        )
        self.assertEqual(0, completed.returncode, answer)
        self.assertEqual("accepted", self.record_metadata()["lifecycle"])

    def test_revise_uses_the_coordinator_when_no_actor_is_supplied(self):
        document = self.record_change("revise", coordinator=FIXTURE_COORDINATOR)
        del document["actor"]
        completed, answer = self.run_cli("revise", document, "--seq", "SEQ-001")
        self.assertEqual(0, completed.returncode, answer)



class CompletionGateTest(StoreCase):
    """`done` is refused while inapplicable evidence, an owed delivery, or an open task stands."""

    STALE_FINGERPRINT = "sha256:" + "0" * 64
    DELIVERY = {"required": True, "repository": "session-flow", "target": "merged pull request"}

    def setUp(self):
        super().setUp()
        self.patch_record({"lifecycle": "active"})
        self.seed_gate_inputs()

    def seed_gate_inputs(self, task=None) -> None:
        """Acceptance and a passing entry for the record's current scope fingerprint."""
        fingerprint = self.fingerprint(task=task)
        self.patch_record(
            {
                "acceptance": {
                    "fingerprint": fingerprint,
                    "actor": "maintainer",
                    "authority": {"source": "user-request", "revision": "2026-09-07T09:00:00Z"},
                    "scope": ["complete"],
                    "accepted_at": "2026-09-07T09:00:00Z",
                },
                "evidence": [
                    {"criteria": "baseline", "fingerprint": fingerprint, "result": "pass"}
                ],
            },
            task=task,
        )

    def complete(self, task=None) -> dict:
        document = payload("lifecycle-change.json")
        document["changes"][0].update(
            {"task": task, "expect_revision": 1, "metadata": {"lifecycle": "done"}}
        )
        return document

    def close_task(self, task="A1") -> None:
        self.patch_record({"lifecycle": "done"}, task=task)

    def fingerprint(self, seq="SEQ-001", task=None) -> str:
        return records.scope_fingerprint(
            records.read_record(store.record_path(self.root, seq, task))
        )

    def test_a_parent_with_an_open_task_cannot_be_completed(self):
        error = self.assert_fails_without_writing(
            "transition", self.complete(), "inapplicable-evidence"
        )
        self.assertEqual(["A1"], error["detail"]["open_tasks"])
        self.assertIn("neither done nor cancelled", error["message"])
        self.assertEqual("active", self.record_metadata()["lifecycle"])

    def test_a_required_delivery_without_a_receipt_cannot_be_completed(self):
        self.close_task()
        self.patch_record({"delivery": self.DELIVERY})
        self.seed_gate_inputs()
        error = self.assert_fails_without_writing(
            "transition", self.complete(), "inapplicable-evidence"
        )
        self.assertIn("merged pull request", error["message"])
        self.assertIn("delivered_at", error["message"])

    def test_evidence_gathered_against_another_fingerprint_cannot_complete_the_item(self):
        self.close_task()
        self.patch_record(
            {
                "evidence": [
                    {
                        "criteria": "the second writer is refused",
                        "fingerprint": self.STALE_FINGERPRINT,
                        "result": "pass",
                    }
                ]
            }
        )
        error = self.assert_fails_without_writing(
            "transition", self.complete(), "inapplicable-evidence"
        )
        self.assertIn("the second writer is refused", error["message"])
        self.assertEqual(self.fingerprint(), error["detail"]["fingerprint"])

    def test_a_record_without_acceptance_cannot_be_completed(self):
        self.close_task()
        self.patch_record({"acceptance": None})
        error = self.assert_fails_without_writing(
            "transition", self.complete(), "inapplicable-evidence"
        )
        self.assertIn("accept", error["message"])

    def test_a_waived_entry_still_counts_as_recorded_evidence(self):
        self.close_task()
        self.patch_record(
            {
                "evidence": [
                    {"criteria": "baseline", "fingerprint": self.fingerprint(), "result": "waived"}
                ]
            }
        )
        completed, _ = self.run_cli("transition", self.complete())
        self.assertEqual(0, completed.returncode, completed.stderr)

    def test_an_item_satisfying_every_clause_is_completed(self):
        self.close_task()
        self.patch_record({"delivery": dict(self.DELIVERY, delivered_at="2026-09-08T09:00:00Z")})
        self.seed_gate_inputs()
        completed, _ = self.run_cli("transition", self.complete())
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual("done", self.record_metadata()["lifecycle"])

    def revise_to_done(self):
        return self.run_cli(
            "revise", {"expect_revision": 1, "actor": FIXTURE_COORDINATOR, "metadata": {"lifecycle": "done"}}, "--seq", "SEQ-001"
        )

    def test_revise_reaches_the_same_gate_as_a_planned_transition(self):
        """`revise` writes without the store's plan, and completion is judged there too."""
        completed, answer = self.revise_to_done()
        self.assertEqual(1, completed.returncode, completed.stdout)
        self.assertEqual("inapplicable-evidence", answer["error"]["code"])
        self.assertEqual(["A1"], answer["error"]["detail"]["open_tasks"])
        self.assertEqual("active", self.record_metadata()["lifecycle"])

    def test_revise_completes_an_item_that_satisfies_the_gate(self):
        self.close_task()
        completed, _ = self.revise_to_done()
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual("done", self.record_metadata()["lifecycle"])

    def accept_to_done(self):
        return self.run_cli(
            "accept",
            {
                "expect_revision": 1,
                "lifecycle": "done",
                "actor": FIXTURE_COORDINATOR,
                "authority": {"source": "maintainer decision", "revision": "2026-09-08T09:00:00Z"},
                "scope": ["complete"],
                "decided_at": "2026-09-08T09:00:00Z",
            },
            "--seq",
            "SEQ-001",
        )

    def test_accept_reaches_the_same_gate(self):
        """`accept` takes its lifecycle from the payload, so it can target `done` too."""
        completed, answer = self.accept_to_done()
        self.assertEqual(1, completed.returncode, completed.stdout)
        self.assertEqual("inapplicable-evidence", answer["error"]["code"])
        self.assertEqual(["A1"], answer["error"]["detail"]["open_tasks"])
        self.assertEqual("active", self.record_metadata()["lifecycle"])

    def test_a_leaf_task_is_not_judged_as_a_parent(self):
        self.seed_claim(task="A1")
        self.patch_record({"lifecycle": "active"}, task="A1")
        self.seed_gate_inputs(task="A1")
        self.assertEqual([], records.open_tasks(self.root, cast("Identity", {"seq": "SEQ-001", "task": "A1"})))
        completed, _ = self.run_cli("transition", self.complete(task="A1"))
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual("done", self.record_metadata(task="A1")["lifecycle"])


class RootValidationTest(StoreCase):
    """Configuration and paths are validated before the canonical records change."""

    def test_a_missing_namespace_file_fails_before_any_write(self):
        (self.root / "namespace.json").unlink()
        self.assert_fails_without_writing(
            "transition", payload("lifecycle-change.json"), "invalid-identity"
        )

    def test_an_unknown_namespace_format_fails_before_any_write(self):
        shutil.copy(FIXTURES / "invalid" / "namespace-unknown-format.json", self.root / "namespace.json")
        self.assert_fails_without_writing(
            "transition", payload("lifecycle-change.json"), "unsupported-format"
        )

    def test_a_binding_that_is_not_a_directory_is_rejected(self):
        shutil.copy(FIXTURES / "invalid" / "namespace-missing-binding.json", self.root / "namespace.json")
        error = self.assert_fails_without_writing(
            "transition", payload("lifecycle-change.json"), "invalid-identity"
        )
        self.assertEqual("absent-companion", error["detail"]["binding"])

    def test_a_record_addressed_through_a_symbolic_link_is_rejected(self):
        elsewhere = self.project / "outside"
        elsewhere.mkdir()
        try:
            (self.root / "seq-004").symlink_to(elsewhere, target_is_directory=True)
        except (OSError, NotImplementedError) as failure:
            self.skipTest("this filesystem does not support symbolic links: %s" % failure)
        with self.assertRaises(InvalidIdentityError) as raised:
            store.record_path(self.root, "SEQ-004")
        self.assertIn("symbolic link", str(raised.exception))

    def test_a_special_file_in_the_work_root_is_rejected(self):
        if not hasattr(os, "mkfifo"):
            self.skipTest("this platform has no named pipes")
        try:
            os.mkfifo(str(self.root / "seq-005"))
        except (OSError, NotImplementedError) as failure:
            self.skipTest("this filesystem does not support named pipes: %s" % failure)
        with self.assertRaises(InvalidIdentityError) as raised:
            store.record_path(self.root, "SEQ-005")
        self.assertIn("regular file", str(raised.exception))

    def test_an_absent_work_root_is_named_rather_than_created(self):
        shutil.rmtree(self.root)
        with self.assertRaises(InvalidIdentityError):
            store.transition(self.request("transition", payload("lifecycle-change.json")))
        self.assertFalse(self.root.exists())


@unittest.skipUnless(GIT_AVAILABLE, "git is required to commit the work root")
class WorkRootVersioningTest(StoreCase):
    """History belongs to Git: an applied transition ends in a commit."""

    def git(self, *arguments) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", "-C", str(self.root), *arguments], capture_output=True, text=True, check=False
        )

    def initialize_repository(self):
        self.git("init", "-b", "main")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "user.name", "Fixture Coordinator")
        self.git("add", "-A")
        self.git("commit", "-m", "Initialize synthetic work records")

    def test_an_applied_transition_ends_in_a_commit(self):
        self.initialize_repository()
        _, answer = self.run_cli("transition", payload("lifecycle-change.json"))
        commit = answer["result"]["commit"]
        self.assertTrue(commit["committed"], commit)
        self.assertEqual(commit["commit"], self.git("rev-parse", "HEAD").stdout.strip())
        self.assertEqual("2", self.git("rev-list", "--count", "HEAD").stdout.strip())
        self.assertIn('"lifecycle": "active"', self.git("show", "HEAD:seq-001/intent.md").stdout)

    def test_a_commit_with_no_paths_of_its_own_leaves_a_staged_change_staged(self):
        self.initialize_repository()
        other = self.root / "seq-001" / "intent.md"
        other.write_text(other.read_text(encoding="utf-8") + "\nStaged by another session.\n", encoding="utf-8")
        self.git("add", "--", "seq-001/intent.md")
        commit = store.commit_work_root(self.root, "session-flow: nothing", {})
        self.assertFalse(commit["committed"], commit)
        self.assertIn("nothing to commit", commit["reason"])
        self.assertEqual("1", self.git("rev-list", "--count", "HEAD").stdout.strip())
        self.assertEqual("seq-001/intent.md", self.git("diff", "--cached", "--name-only").stdout.strip())

    def test_an_unversioned_root_reports_that_it_was_not_committed(self):
        _, answer = self.run_cli("transition", payload("lifecycle-change.json"))
        commit = answer["result"]["commit"]
        self.assertFalse(commit["committed"])
        self.assertIn("backup and restore are unavailable", commit["reason"])


CAPTURE_PAYLOAD = {
    "scope": "A captured item whose record the commit must still find as written.",
    "body": "## Original request\n\nCapture it.",
    "metadata": {"title": "Capture under the commit guard"},
}


@unittest.skipUnless(GIT_AVAILABLE, NEEDS_GIT)
class CommitOwnershipTest(StoreCase):
    """The commit holds an operation's own paths, as written, and says how to finish it when it cannot."""

    def setUp(self):
        super().setUp()
        (self.root / ".gitignore").write_text(".state/\nscratch/\n", encoding="utf-8")
        initialize_repository(self.root)

    def intent(self, seq="SEQ-001", task=None) -> Path:
        return store.record_path(self.root, seq, task)

    def append(self, path: Path, text: str) -> str:
        path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")
        return path.read_text(encoding="utf-8")

    def head_paths(self) -> set:
        return set(git(self.root, "show", "--name-only", "--format=", "HEAD").stdout.split())

    def commit_count(self) -> str:
        return git(self.root, "rev-list", "--count", "HEAD").stdout.strip()

    def expected_for(self, *paths: Path) -> dict:
        return {str(path): records.digest(path.read_text(encoding="utf-8")) for path in paths}

    def run_recovery(self, commit: dict) -> subprocess.CompletedProcess:
        return subprocess.run(commit["command"], shell=True, capture_output=True, text=True, check=False)

    def test_a_digest_mismatch_offers_a_command_for_every_path_of_the_operation(self):
        intent, task = self.intent(), self.intent(task="A1")
        self.append(intent, "\nWritten by the operation.\n")
        self.append(task, "\nAlso written by the operation.\n")
        expected = self.expected_for(intent, task)
        self.append(task, "\nChanged by someone else afterwards.\n")
        commit = store.commit_work_root(self.root, "session-flow: both", expected)
        self.assertFalse(commit["committed"], commit)
        self.assertEqual(["seq-001/tasks/A1.md"], commit["changed"])
        self.assertEqual(["seq-001/intent.md", "seq-001/tasks/A1.md"], commit["paths"])
        self.assertIn("review the changed files", commit["reason"])
        self.assertEqual("1", self.commit_count())
        recovered = self.run_recovery(commit)
        self.assertEqual(0, recovered.returncode, recovered.stderr)
        self.assertEqual({"seq-001/intent.md", "seq-001/tasks/A1.md"}, self.head_paths())

    def test_a_new_path_that_gitignore_matches_is_left_out_and_the_rest_commits(self):
        intent = self.intent()
        self.append(intent, "\nWritten by the operation.\n")
        ignored = self.root / "scratch" / "tasks-index.md"
        ignored.parent.mkdir()
        ignored.write_text("generated\n", encoding="utf-8")
        commit = store.commit_work_root(self.root, "session-flow: one", self.expected_for(intent, ignored))
        self.assertTrue(commit["committed"], commit)
        self.assertEqual({"seq-001/intent.md"}, self.head_paths())

    def test_an_operation_whose_every_path_is_ignored_fails_plainly_and_stages_nothing(self):
        ignored = self.root / "scratch" / "tasks-index.md"
        ignored.parent.mkdir()
        ignored.write_text("generated\n", encoding="utf-8")
        commit = store.commit_work_root(self.root, "session-flow: none", self.expected_for(ignored))
        self.assertEqual(
            {
                "committed": False,
                "reason": "every path the operation wrote is untracked and ignored by Git, "
                "so there was nothing left to commit",
            },
            commit,
        )
        self.assertEqual("1", self.commit_count())
        self.assertEqual("", git(self.root, "diff", "--cached", "--name-only").stdout)

    def test_nothing_to_commit_carries_no_recovery_command(self):
        intent = self.intent()
        commit = store.commit_work_root(self.root, "session-flow: same", self.expected_for(intent))
        self.assertFalse(commit["committed"], commit)
        self.assertIn("nothing to commit", commit["reason"])
        self.assertEqual({"committed", "reason"}, set(commit))

    def test_a_non_ascii_path_that_gitignore_matches_is_left_out(self):
        ignored = self.root / "scratch" / "r\u00e9sum\u00e9.md"
        ignored.parent.mkdir()
        ignored.write_text("generated\n", encoding="utf-8")
        self.assertEqual(
            {"scratch/r\u00e9sum\u00e9.md"}, store.untracked_ignored(self.root, ["scratch/r\u00e9sum\u00e9.md"])
        )

    def test_a_path_with_glob_characters_is_committed_alone_and_recovered_alone(self):
        bracketed = self.root / "seq-001" / "notes[1].md"
        lookalike = self.root / "seq-001" / "notes1.md"
        bracketed.write_text("the operation's file\n", encoding="utf-8")
        lookalike.write_text("someone else's file\n", encoding="utf-8")
        expected = self.expected_for(bracketed)
        committed = store.commit_work_root(self.root, "session-flow: bracket", expected)
        self.assertTrue(committed["committed"], committed)
        self.assertEqual({"seq-001/notes[1].md"}, self.head_paths())
        self.assertIn("?? seq-001/notes1.md", git(self.root, "status", "--porcelain").stdout)

        self.append(bracketed, "more\n")
        expected = self.expected_for(bracketed)
        self.append(bracketed, "and more\n")
        failed = store.commit_work_root(self.root, "session-flow: again", expected)
        self.assertFalse(failed["committed"], failed)
        self.assertEqual(["seq-001/notes[1].md"], failed["paths"])
        self.assertIn("--literal-pathspecs add", failed["command"])
        self.assertIn("--literal-pathspecs commit", failed["command"])
        self.assertEqual(0, self.run_recovery(failed).returncode)
        self.assertEqual({"seq-001/notes[1].md"}, self.head_paths())

    def request_for(self, command: str) -> Request:
        document, seq = {
            "capture": (CAPTURE_PAYLOAD, "SEQ-004"),
            "revise": ({"expect_revision": 1, "metadata": {"priority": "P0"}}, "SEQ-001"),
            "accept": (
                dict(payload("acceptance.json"), actor=FIXTURE_COORDINATOR, expect_revision=1),
                "SEQ-001",
            ),
        }[command]
        return cast("Request", dict(self.request(command, document, seq=seq), namespace=NAMESPACE))

    def assert_change_between_write_and_commit_is_caught(self, command: str) -> None:
        request = self.request_for(command)
        regenerate_views = store.regenerate_views
        edited = []

        def interfere(*arguments, **options):
            record = self.intent(cast("str", request["seq"]))
            edited.append(self.append(record, "\nAnother session edited this record.\n"))
            return regenerate_views(*arguments, **options)

        with mock.patch.object(store, "regenerate_views", side_effect=interfere):
            result = getattr(store, command)(request)
        self.assertFalse(result["commit"]["committed"], result["commit"])
        self.assertIn("changed", result["commit"])
        self.assertEqual(edited[0], self.intent(cast("str", request["seq"])).read_text(encoding="utf-8"))
        self.assertEqual("1", self.commit_count())

    def test_a_capture_edited_after_it_was_written_is_not_committed(self):
        self.assert_change_between_write_and_commit_is_caught("capture")

    def test_a_revise_edited_after_it_was_written_is_not_committed(self):
        self.assert_change_between_write_and_commit_is_caught("revise")

    def test_an_accept_edited_after_it_was_written_is_not_committed(self):
        self.assert_change_between_write_and_commit_is_caught("accept")

    def test_a_record_write_returns_the_digest_of_the_text_it_wrote(self):
        result = records.revise(self.request_for("revise"))
        self.assertEqual(
            records.digest(self.intent().read_text(encoding="utf-8")), result["digest"]
        )

    def test_a_render_failure_after_the_record_write_still_returns_the_record(self):
        request = self.request_for("revise")
        with mock.patch.object(store, "regenerate_views", side_effect=OSError(5, "I/O error")):
            result = store.revise(request)
        self.assertFalse(result["views"]["refreshed"])
        self.assertIn("run render", result["views"]["reason"])
        self.assertEqual("SEQ-001", result["identity"]["seq"])
        self.assertEqual("P0", self.record_metadata()["priority"])

    def test_an_unreadable_file_during_the_commit_is_reported_with_the_record(self):
        request = self.request_for("revise")
        failure = UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
        with mock.patch.object(store, "commit_work_root", side_effect=failure):
            result = store.revise(request)
        self.assertFalse(result["commit"]["committed"])
        self.assertIn("could not be read", result["commit"]["reason"])
        self.assertEqual("SEQ-001", result["identity"]["seq"])


class RecordWriteValidationTest(StoreCase):
    """A request the handler would refuse never takes the root lock, not even over a dead owner."""

    def test_an_unknown_key_is_refused_before_a_takeover_happens(self):
        held = self.install_owner("gone-owner.json", host=store.current_host())
        document = dict(CAPTURE_PAYLOAD, scrope="a misspelt key", takeover={"reason": "owner is gone"})
        request = cast(
            "Request", dict(self.request("capture", document, seq="SEQ-004"), namespace=NAMESPACE)
        )
        with self.assertRaises(InvalidRequestError) as raised:
            store.capture(request)
        self.assertIn("scrope", str(raised.exception))
        self.assertEqual(held["token"], read_owner(self.root)["token"])

    def test_a_valid_request_may_take_over_a_dead_owners_lock(self):
        self.install_owner("gone-owner.json", host=store.current_host())
        document = dict(CAPTURE_PAYLOAD, takeover={"reason": "owner is gone"})
        request = cast(
            "Request", dict(self.request("capture", document, seq="SEQ-004"), namespace=NAMESPACE)
        )
        result = store.capture(request)
        self.assertEqual("SEQ-004", result["identity"]["seq"])
        self.assertFalse(store.lock_directory(self.root).exists())


class RenderCommandTest(StoreCase):
    """`render` writes views under the root lock like every other writing command."""

    def test_render_is_refused_while_another_holder_has_the_root_lock(self):
        ownership = store.acquire_lock(self.root, "session-delegation")
        self.addCleanup(store.release_lock, self.root, ownership)
        before = snapshot(self.root)
        completed, answer = self.run_cli("render")
        self.assertEqual(1, completed.returncode, completed.stdout)
        self.assertEqual("root-busy", answer["error"]["code"])
        self.assertEqual(before, snapshot(self.root))

    def test_render_works_without_a_state_directory_and_releases_the_lock(self):
        shutil.rmtree(store.state_directory(self.root))
        completed, answer = self.run_cli("render")
        self.assertEqual(0, completed.returncode, answer)
        self.assertTrue((self.project / "_devdocs" / "SEQUENCE.md").is_file())
        self.assertFalse(store.lock_directory(self.root).exists())


class StrictPayloadTest(StoreCase):
    """A mutating command refuses a top-level key it never reads and lists the ones it does."""

    def test_each_command_refuses_an_unknown_key(self):
        self.run_cli("claim", payload("claim.json"))
        commands = {
            "transition": payload("lifecycle-change.json"),
            "claim": payload("claim.json"),
            "record-result": payload("result.json"),
        }
        for command, document in commands.items():
            with self.subTest(command=command):
                error = self.assert_fails_without_writing(command, dict(document, bogus=1), "invalid-request")
                self.assertIn("bogus", error["message"])
                self.assertIn("expect_revision" if command != "transition" else "changes", error["message"])

    def test_the_misspelt_revision_key_is_named_rather_than_dropped(self):
        document = payload("claim.json")
        document["expected_revision"] = document.pop("expect_revision")
        error = self.assert_fails_without_writing("claim", document, "invalid-request")
        self.assertIn("expected_revision", error["message"])


class ClaimAndResultTest(StoreCase):
    """A claim is a bounded assignment; a result is the claimed actor's own report."""

    def setUp(self):
        super().setUp()
        self.accept_fixture(task="A1")

    def claim_the_task(self):
        return self.run_cli("claim", payload("claim.json"))

    def test_a_claim_records_actor_coordinator_and_allowed_paths(self):
        completed, answer = self.claim_the_task()
        self.assertEqual(0, completed.returncode, completed.stderr)
        claim = self.record_metadata(task="A1")["claim"]
        self.assertEqual("agent:store-implementer", claim["actor"])
        self.assertEqual("session-delegation", claim["coordinator"])
        self.assertEqual(["scripts/session_flow/store.py", "tests/test_store.py"], claim["allowed_paths"])
        self.assertEqual(2, answer["result"]["records"][0]["revision"])

    def test_a_second_actor_needs_authority_to_take_a_claim(self):
        self.claim_the_task()
        document = payload("claim.json")
        document.update({"operation": "op-claim-0002", "actor": "agent:other", "expect_revision": 2})
        self.assert_fails_without_writing("claim", document, "missing-authority")

    def takeover(self, authority, operation="op-claim-0003") -> dict:
        document = payload("claim.json")
        document.update(
            {
                "operation": operation,
                "actor": "agent:other",
                "expect_revision": 2,
                "takeover_claim": authority,
            }
        )
        return document

    def test_an_explicit_takeover_reassigns_the_claim(self):
        self.claim_the_task()
        completed, _ = self.run_cli("claim", self.takeover(TAKEOVER_AUTHORITY))
        self.assertEqual(0, completed.returncode, completed.stderr)
        claim = self.record_metadata(task="A1")["claim"]
        self.assertEqual("agent:other", claim["actor"])
        self.assertEqual("agent:store-implementer", claim["reassigned_from"])
        self.assertEqual("maintainer", claim["takeover"]["actor"])
        self.assertEqual(TAKEOVER_AUTHORITY["authority"], claim["takeover"]["authority"])
        self.assertEqual(["reassign"], claim["takeover"]["scope"])
        self.assertEqual("2026-09-07T11:30:00Z", claim["takeover"]["at"])

    def test_a_bare_takeover_flag_reassigns_nothing(self):
        self.claim_the_task()
        error = self.assert_fails_without_writing(
            "claim", self.takeover(True), "missing-authority"
        )
        self.assertIn("`actor` and an `authority`", error["message"])
        self.assertIn("`source`", error["message"])
        self.assertEqual("agent:store-implementer", self.record_metadata(task="A1")["claim"]["actor"])

    def test_a_takeover_naming_provenance_as_its_authority_is_refused(self):
        self.claim_the_task()
        document = self.takeover(
            dict(TAKEOVER_AUTHORITY, authority={"source": "auto", "revision": 3})
        )
        error = self.assert_fails_without_writing("claim", document, "missing-authority")
        self.assertIn("provenance, not authority", error["message"])

    def test_a_first_claim_needs_no_takeover_authority(self):
        self.drop_claim(task="A1")
        completed, _ = self.claim_the_task()
        self.assertEqual(0, completed.returncode, completed.stderr)
        claim = self.record_metadata(task="A1")["claim"]
        self.assertEqual("agent:store-implementer", claim["actor"])
        self.assertNotIn("takeover", claim)
        self.assertNotIn("reassigned_from", claim)

    def test_a_result_without_a_claim_is_refused(self):
        document = payload("result.json")
        document["expect_revision"] = 1
        self.assert_fails_without_writing("record-result", document, "missing-authority")

    def test_only_the_claiming_actor_records_the_result(self):
        self.claim_the_task()
        document = payload("result.json")
        document["actor"] = "agent:other"
        self.assert_fails_without_writing("record-result", document, "missing-authority")

    def test_the_claimed_outcome_is_recorded_with_its_evidence(self):
        self.claim_the_task()
        completed, answer = self.run_cli("record-result", payload("result.json"))
        self.assertEqual(0, completed.returncode, completed.stderr)
        result = self.record_metadata(task="A1")["result"]
        self.assertEqual("passed", result["outcome"])
        self.assertEqual("one effective writer", result["evidence"]["criteria"])
        self.assertIn("recorded_at", result)
        self.assertEqual(3, answer["result"]["records"][0]["revision"])

    def test_an_unknown_outcome_is_refused(self):
        self.claim_the_task()
        document = payload("result.json")
        document["result"]["outcome"] = "probably fine"
        self.assert_fails_without_writing("record-result", document, "invalid-request")

    def test_a_claim_carries_no_schedule_or_execution_instruction(self):
        self.claim_the_task()
        claim = self.record_metadata(task="A1")["claim"]
        self.assertEqual(
            {"actor", "coordinator", "host", "claimed_at", "allowed_paths"}, set(claim)
        )

    def test_a_claim_on_an_unknown_task_is_refused_before_any_write(self):
        document = payload("claim.json")
        document.update({"operation": "op-claim-0004", "task": "Z9"})
        self.assert_fails_without_writing("claim", document, "invalid-identity")


class ResultSettlementTest(StoreCase):
    """A result settles only an `active` task, and identity decides task versus item."""

    ACTOR = "agent:store-implementer"
    EVIDENCE = {"criteria": "one effective writer", "environment": "fixture root"}

    def setUp(self):
        super().setUp()
        self.seed_claim(actor=self.ACTOR, task="A1")
        self.patch_record({"lifecycle": "active"}, task="A1")
        self.accept()

    def accept(self, task: Optional[str] = "A1") -> None:
        fingerprint = records.scope_fingerprint(records.read_record(store.record_path(self.root, "SEQ-001", task)))
        self.patch_record(
            {
                "acceptance": {
                    "actor": "user:fixture",
                    "accepted_at": "2026-09-07T10:00:00Z",
                    "authority": {"source": "user request", "revision": "2026-09-07T10:00:00Z"},
                    "fingerprint": fingerprint,
                    "scope": ["implement", "verify"],
                }
            },
            task=task,
        )

    def send(self, command: str, document: dict, *arguments) -> dict:
        completed, answer = self.run_cli(command, document, *arguments)
        self.assertEqual(0, completed.returncode, completed.stdout + completed.stderr)
        return answer["result"]

    def result(
        self, outcome="passed", evidence: Any = "default", task: Optional[str] = "A1", actor=None
    ) -> dict:
        body: Dict[str, Any] = {"outcome": outcome}
        if evidence == "default":
            evidence = self.EVIDENCE
        if evidence is not None:
            body["evidence"] = dict(evidence) if isinstance(evidence, dict) else evidence
        document = {
            "coordinator": "session-delegation",
            "actor": actor or self.ACTOR,
            "seq": "SEQ-001",
            "expect_revision": self.record_metadata(task=task)["revision"],
            "result": body,
        }
        if task:
            document["task"] = task
        return document

    def lifecycle(self, task="A1") -> str:
        return self.record_metadata(task=task)["lifecycle"]

    def evidence_entries(self, task="A1") -> list:
        return self.record_metadata(task=task).get("evidence") or []

    def move(self, lifecycle: str, actor=None) -> None:
        self.send(
            "transition",
            {
                "coordinator": "session-delegation",
                "actor": actor or self.ACTOR,
                "changes": [
                    {
                        "seq": "SEQ-001",
                        "task": "A1",
                        "expect_revision": self.record_metadata(task="A1")["revision"],
                        "metadata": {"lifecycle": lifecycle},
                    }
                ],
            },
        )

    def test_a_passed_result_on_a_blocked_task_is_recorded_and_the_task_does_not_move(self):
        self.send("record-result", self.result("blocked", evidence=None))
        self.assertEqual("blocked", self.lifecycle())
        answer = self.send("record-result", self.result())
        metadata = self.record_metadata(task="A1")
        self.assertEqual("blocked", metadata["lifecycle"])
        self.assertEqual("passed", metadata["result"]["outcome"])
        self.assertEqual([], self.evidence_entries())
        self.assertEqual(
            "SEQ-001/A1 is `blocked`, not `active`, so the result was recorded without evidence and "
            "the task did not move; transition it to `active` as the claim holder and record the "
            "result again",
            answer["not_closed"],
        )

    def test_a_blocked_task_moved_back_to_active_by_its_claim_holder_closes_on_passed(self):
        self.send("record-result", self.result("blocked", evidence=None))
        self.send("record-result", self.result())
        self.move("active")
        answer = self.send("record-result", self.result())
        self.assertFalse(answer.get("not_closed"))
        self.assertEqual("done", self.lifecycle())
        self.assertEqual(1, len(self.evidence_entries()))

    def test_a_passed_result_on_an_accepted_task_that_holds_a_claim_is_not_closed(self):
        self.patch_record({"lifecycle": "accepted"}, task="A1")
        answer = self.send("record-result", self.result())
        self.assertEqual("accepted", self.lifecycle())
        self.assertEqual([], self.evidence_entries())
        self.assertIn("`accepted`, not `active`", answer["not_closed"])

    def test_a_passed_result_on_a_done_task_adds_no_evidence_entry(self):
        self.send("record-result", self.result())
        self.assertEqual("done", self.lifecycle())
        self.assertEqual(1, len(self.evidence_entries()))
        answer = self.send("record-result", self.result())
        self.assertEqual("done", self.lifecycle())
        self.assertEqual(1, len(self.evidence_entries()))
        self.assertIn("`done`, not `active`", answer["not_closed"])

    def test_a_blocked_result_on_a_non_active_task_leaves_its_lifecycle(self):
        self.patch_record({"lifecycle": "accepted"}, task="A1")
        answer = self.send("record-result", self.result("blocked", evidence=None))
        self.assertEqual("accepted", self.lifecycle())
        self.assertEqual("blocked", self.record_metadata(task="A1")["result"]["outcome"])
        self.assertFalse(answer.get("not_closed"))

    def test_the_evidence_entry_names_its_source_actor_and_time(self):
        self.send("record-result", self.result(evidence=dict(self.EVIDENCE, revision="5a1c3e9", limitations=["none"])))
        metadata = self.record_metadata(task="A1")
        self.assertEqual(
            {
                "criteria": "one effective writer",
                "fingerprint": records.scope_fingerprint(records.read_record(store.record_path(self.root, "SEQ-001", "A1"))),
                "revision": "5a1c3e9",
                "environment": "fixture root",
                "result": "pass",
                "limitations": ["none"],
                "source": "record-result",
                "actor": self.ACTOR,
                "recorded_at": metadata["result"]["recorded_at"],
            },
            metadata["evidence"][0],
        )

    def test_evidence_criteria_must_be_a_non_empty_string(self):
        for criteria in (["one effective writer"], {"name": "x"}, True, 3, "", "  ", None):
            with self.subTest(criteria=criteria):
                error = self.assert_fails_without_writing(
                    "record-result", self.result(evidence={"criteria": criteria}), "invalid-request"
                )
                self.assertIn("non-empty string", error["message"])
                self.assertNotIn("add those fields", error["message"])

    def test_evidence_with_only_criteria_is_recorded(self):
        self.send("record-result", self.result(evidence={"criteria": "one effective writer"}))
        self.assertEqual("done", self.lifecycle())
        self.assertIsNone(self.evidence_entries()[0]["environment"])

    def test_task_cannot_be_set_on_an_item_by_revise(self):
        document = {"coordinator": "session-next", "expect_revision": 1, "metadata": {"task": "A1"}}
        before = snapshot(self.root)
        completed, answer = self.run_cli("revise", document, "--seq", "SEQ-001")
        self.assertEqual(1, completed.returncode, completed.stdout)
        self.assertEqual("invalid-identity", answer["error"]["code"])
        self.assertIn("`task` is part of the record's identity", answer["error"]["message"])
        self.assertEqual(before, snapshot(self.root))

    def test_task_cannot_be_changed_by_a_transition_patch(self):
        document = {
            "coordinator": "session-delegation",
            "actor": self.ACTOR,
            "changes": [
                {
                    "seq": "SEQ-001",
                    "task": "A1",
                    "expect_revision": self.record_metadata(task="A1")["revision"],
                    "metadata": {"task": "B7"},
                }
            ],
        }
        error = self.assert_fails_without_writing("transition", document, "invalid-identity")
        self.assertIn("`task` is part of the record's identity", error["message"])

    def test_a_result_on_an_item_never_closes_it_even_when_its_metadata_names_a_task(self):
        self.patch_record({"lifecycle": "active", "task": "A1", store.CLAIM_FIELD: None})
        self.seed_claim(actor=self.ACTOR)
        self.accept(task=None)
        self.patch_record({"lifecycle": "done"}, task="A1")
        self.send("record-result", self.result(task=None))
        metadata = self.record_metadata()
        self.assertEqual("active", metadata["lifecycle"])
        self.assertEqual("passed", metadata["result"]["outcome"])
        self.assertNotIn("evidence", metadata)

    def test_capture_writes_a_task_record_task_from_the_task_argument(self):
        document = {"scope": "A new task.", "metadata": {"task": "Z9", "title": "New"}}
        self.send("capture", document, "--namespace", NAMESPACE, "--seq", "SEQ-002", "--task", "A2")
        self.assertEqual("A2", self.record_metadata("SEQ-002", "A2")["task"])
        self.send("capture", {"scope": "A new item.", "metadata": {"task": "Z9"}}, "--namespace", NAMESPACE, "--seq", "SEQ-003")
        self.assertNotIn("task", self.record_metadata("SEQ-003"))

    def test_a_new_record_transition_takes_task_only_from_the_path(self):
        change = {"new": True, "scope": "A new item.", "metadata": {"title": "t", "task": "A1"}}
        self.send("transition", {"coordinator": "session-next", "changes": [change]})
        self.assertNotIn("task", self.record_metadata("SEQ-003"))
        change = {"new": True, "task": "B2", "scope": "A new task.", "metadata": {"title": "t", "task": "Z9"}}
        self.send("transition", {"coordinator": "session-next", "changes": [change]})
        self.assertEqual("B2", self.record_metadata("SEQ-004", "B2")["task"])


class PrerequisiteGateTest(StoreCase):
    """A claim waits on the records its `depends_on` names, and says which one stops it."""

    def setUp(self):
        super().setUp()
        self.accept_fixture(task="A1")

    def test_a_prerequisite_that_is_not_done_refuses_the_claim(self):
        self.patch_record({store.DEPENDS_FIELD: ["SEQ-001"]}, task="A1")
        error = self.assert_fails_without_writing("claim", payload("claim.json"), "invalid-request")
        self.assertIn("SEQ-001/A1 depends on", error["message"])
        self.assertEqual(["SEQ-001"], error["detail"]["unmet"])
        self.assertNotIn("claim", self.record_metadata(task="A1"))

    def test_a_finished_prerequisite_lets_the_claim_through(self):
        self.patch_record({"lifecycle": "done"})
        self.patch_record({store.DEPENDS_FIELD: ["SEQ-001"]}, task="A1")
        completed, _ = self.run_cli("claim", payload("claim.json"))
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual("agent:store-implementer", self.record_metadata(task="A1")["claim"]["actor"])

    def test_an_unknown_prerequisite_is_refused_as_an_unknown_one(self):
        """A dangling identity needs a different repair from an unfinished one, so it is named so."""
        self.patch_record({store.DEPENDS_FIELD: ["SEQ-042/Z1"]}, task="A1")
        error = self.assert_fails_without_writing("claim", payload("claim.json"), "invalid-identity")
        self.assertIn("no record exists", error["message"])
        self.assertEqual("SEQ-042/Z1", error["detail"]["prerequisite"])

    def test_an_entry_that_is_not_an_identity_is_refused(self):
        self.patch_record({store.DEPENDS_FIELD: ["the views task"]}, task="A1")
        self.assert_fails_without_writing("claim", payload("claim.json"), "invalid-identity")

    def test_a_cycle_is_refused_rather_than_walked_until_the_stack_ends(self):
        self.patch_record({store.DEPENDS_FIELD: ["SEQ-001/A1"]})
        self.patch_record({store.DEPENDS_FIELD: ["SEQ-001"]}, task="A1")
        error = self.assert_fails_without_writing("claim", payload("claim.json"), "invalid-identity")
        self.assertIn("close on themselves", error["message"])
        self.assertEqual(["SEQ-001", "SEQ-001/A1"], error["detail"]["cycle"])

    def test_a_record_depending_on_itself_closes_on_itself(self):
        self.assertEqual(["SEQ-001/A1"], store.cyclic_prerequisites({"SEQ-001/A1": ["SEQ-001/A1"]}))
        self.assertEqual([], store.cyclic_prerequisites({"SEQ-001/A1": ["SEQ-001"], "SEQ-001": []}))


class WriteScopeTest(StoreCase):
    """`allowed_paths` is enforced between concurrent claims of different actors."""

    def setUp(self):
        super().setUp()
        self.accept_fixture(task="A1")

    def hold_scope(self, paths: list, actor="agent:other", seq="SEQ-001", task=None) -> None:
        """Give a record a live claim of another actor over `paths`."""
        self.patch_record(
            {
                store.CLAIM_FIELD: {
                    "actor": actor,
                    "coordinator": actor,
                    "host": "fixture",
                    "claimed_at": "2026-09-07T11:00:00Z",
                    store.ALLOWED_PATHS_FIELD: paths,
                }
            },
            seq,
            task,
        )

    def claim_paths(self, paths: Any) -> dict:
        return dict(payload("claim.json"), allowed_paths=paths)

    def assert_claimed(self, document: dict) -> None:
        completed, _ = self.run_cli("claim", document)
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual("agent:store-implementer", self.record_metadata(task="A1")["claim"]["actor"])

    def test_two_actors_cannot_hold_overlapping_paths(self):
        self.hold_scope(["scripts/session_flow"])
        error = self.assert_fails_without_writing("claim", payload("claim.json"), "invalid-request")
        self.assertIn("SEQ-001 is claimed by agent:other", error["message"])
        self.assertEqual("agent:other", error["detail"]["holder"])
        self.assertEqual(["scripts/session_flow/store.py"], error["detail"]["overlapping"])

    def test_a_disjoint_concurrent_claim_still_succeeds(self):
        self.hold_scope(["references/work-item-contract.md"])
        self.assert_claimed(payload("claim.json"))

    def test_the_same_actor_may_hold_its_own_overlapping_paths(self):
        self.hold_scope(["scripts/session_flow/store.py"], actor="agent:store-implementer")
        self.assert_claimed(payload("claim.json"))

    def test_a_sibling_directory_is_not_inside_the_claimed_one(self):
        self.hold_scope(["src/a"])
        self.assert_claimed(self.claim_paths(["src/ab"]))

    def test_a_file_inside_a_claimed_directory_overlaps_it(self):
        self.hold_scope(["src/a"])
        self.assert_fails_without_writing("claim", self.claim_paths(["src/a/b.py"]), "invalid-request")

    def test_a_claim_over_the_whole_tree_overlaps_every_path(self):
        for whole in (".", "./", "./**"):
            with self.subTest(whole=whole):
                self.hold_scope([whole])
                self.assert_fails_without_writing("claim", payload("claim.json"), "invalid-request")

    def test_a_claim_declaring_no_scope_overlaps_nothing(self):
        """An empty list is an undeclared scope, not a claim over the whole tree."""
        self.hold_scope([])
        self.assert_claimed(payload("claim.json"))

    def test_a_declared_scope_meets_an_undeclared_one_without_overlapping(self):
        self.hold_scope(["scripts/session_flow/store.py"])
        self.assert_claimed(self.claim_paths([]))

    def test_a_closed_record_holds_no_live_claim(self):
        self.hold_scope(["scripts/session_flow/store.py"])
        self.patch_record({"lifecycle": "cancelled"})
        self.assert_claimed(payload("claim.json"))

    def test_a_reported_claim_no_longer_bounds_its_paths(self):
        self.hold_scope(["scripts/session_flow/store.py"])
        self.patch_record({store.RESULT_FIELD: {"outcome": "passed"}})
        self.assert_claimed(payload("claim.json"))

    def test_reclaiming_after_a_failed_result_clears_it_and_reserves_the_paths(self):
        self.run_cli("claim", payload("claim.json"))
        failed = payload("result.json")
        failed["result"]["outcome"] = "failed"
        self.run_cli("record-result", failed)
        reclaim = dict(payload("claim.json"), operation="op-claim-0002", expect_revision=3)
        completed, _ = self.run_cli("claim", reclaim)
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertNotIn(store.RESULT_FIELD, self.record_metadata(task="A1"))

        self.drop_claim()
        self.accept_fixture()
        other = dict(
            payload("claim.json"),
            operation="op-claim-0003",
            actor="agent:other",
            task=None,
            expect_revision=1,
            allowed_paths=["scripts/session_flow"],
        )
        error = self.assert_fails_without_writing("claim", other, "invalid-request")
        self.assertEqual("agent:store-implementer", error["detail"]["holder"])

    def test_a_write_scope_that_is_not_a_list_of_paths_is_refused(self):
        self.assert_fails_without_writing("claim", self.claim_paths("src/a"), "invalid-request")

    def test_a_path_compares_by_directory_after_normalization(self):
        self.assertEqual(store.normalized_scope("src/a/"), store.normalized_scope("./src/a"))
        self.assertEqual(store.normalized_scope("src/a"), store.normalized_scope("src/a/**"))
        self.assertFalse(store.scopes_overlap("src/ab", "src/a"))
        self.assertTrue(store.scopes_overlap("src/a/b.py", "src/a"))


class TaskDiagnosticTest(StoreCase):
    """A refusal on a task names the task, not only the item that holds it."""

    def setUp(self):
        super().setUp()
        self.accept_fixture(task="A1")

    def test_a_claim_held_by_another_actor_names_the_task(self):
        self.run_cli("claim", payload("claim.json"))
        document = dict(payload("claim.json"), operation="op-claim-0009", actor="agent:other")
        document["expect_revision"] = 2
        error = self.assert_fails_without_writing("claim", document, "missing-authority")
        self.assertIn("SEQ-001/A1 is claimed by", error["message"])

    def test_a_result_without_a_claim_names_the_task(self):
        document = dict(payload("result.json"), expect_revision=1)
        error = self.assert_fails_without_writing("record-result", document, "missing-authority")
        self.assertIn("SEQ-001/A1 carries no claim", error["message"])

    def test_a_result_from_another_actor_names_the_task(self):
        self.run_cli("claim", payload("claim.json"))
        document = dict(payload("result.json"), actor="agent:other")
        error = self.assert_fails_without_writing("record-result", document, "missing-authority")
        self.assertIn("SEQ-001/A1 is claimed by", error["message"])

    def test_an_item_level_refusal_still_names_the_item_alone(self):
        document = dict(payload("result.json"), task=None, expect_revision=1)
        self.drop_claim()
        error = self.assert_fails_without_writing("record-result", document, "missing-authority")
        self.assertIn("SEQ-001 carries no claim", error["message"])


class DirectCallTest(StoreCase):
    """The handlers keep the documented request/response signature."""

    def test_transition_answers_the_dispatch_signature(self):
        result = store.transition(self.request("transition", payload("lifecycle-change.json")))
        self.assertEqual("applied", result["state"])
        self.assertEqual(2, result["records"][0]["revision"])

    def test_a_missing_claim_raises_the_named_authority_error(self):
        document = payload("result.json")
        document["expect_revision"] = 1
        with self.assertRaises(MissingAuthorityError):
            store.record_result(self.request("record-result", document))


class RecoveryCase(StoreCase):
    """A work root left mid-operation by an interruption injected at one stage."""

    def setUp(self):
        super().setUp()
        self.seed_claim(task="A1")

    def crash_during(self, stage: str, document: dict) -> None:
        with mock.patch.object(store, stage, side_effect=KeyboardInterrupt("the coordinator stopped")):
            with self.assertRaises(KeyboardInterrupt):
                store.transition(self.request("transition", document))

    def apply_only_the_first_change(self, document: dict) -> None:
        def half(plan):
            store.finish_change(plan[0])
            raise KeyboardInterrupt("the coordinator stopped between canonical writes")

        with mock.patch.object(store, "apply_planned_changes", half):
            with self.assertRaises(KeyboardInterrupt):
                store.transition(self.request("transition", document))

    def install_contentless_operation(self) -> str:
        document = json.loads(
            (FIXTURES / "invalid" / "operation-without-content.json").read_text(encoding="utf-8")
        )
        path = self.root / "seq-001" / "intent.md"
        document["changes"][0]["path"] = str(path)
        document["changes"][0]["before"] = records.digest(path.read_text(encoding="utf-8"))
        store.write_json(store.operation_path(self.root, document["operation"]), document)
        return document["operation"]

    def reconcile(self, document=None) -> dict:
        return store.reconcile(self.request("reconcile", document))

    def revision(self, seq="SEQ-001", task=None) -> int:
        return self.record_metadata(seq, task)["revision"]

    def task_text(self) -> str:
        return (self.root / "seq-001" / "tasks" / "A1.md").read_text(encoding="utf-8")


class InterruptedOperationTest(RecoveryCase):
    """An interruption at every stage either resolves or stays explicitly blocked."""

    def test_an_interrupted_reservation_keeps_its_identity_taken(self):
        self.crash_during("write_prepared_operation", payload("new-item.json"))
        self.assertIn("SEQ-003", store.taken_ids(self.root))
        self.assertFalse((self.root / "seq-003").exists())
        self.assertIsNone(store.load_operation(self.root, "op-capture-0001"))

        answer = self.reconcile()
        self.assertEqual("resolved", answer["state"])
        self.assertEqual([], answer["operations"])
        self.assertIn("SEQ-003", answer["reserved"])

        completed, following = self.run_cli("transition", payload("new-item.json"))
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(["SEQ-004"], following["result"]["reserved"])

    def test_an_interrupted_prepared_write_leaves_nothing_to_recover(self):
        self.crash_during("write_prepared_operation", payload("lifecycle-change.json"))
        self.assertIsNone(store.load_operation(self.root, "op-lifecycle-0001"))
        self.assertEqual(1, self.revision())
        self.assertFalse(store.lock_directory(self.root).exists())
        self.assertEqual([], self.reconcile()["operations"])

        completed, _ = self.run_cli("transition", payload("lifecycle-change.json"))
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(2, self.revision())

    def test_reconcile_finishes_an_operation_whose_records_were_never_replaced(self):
        self.crash_during("apply_planned_changes", payload("two-record-change.json"))
        self.assertEqual("prepared", load_operation(self.root, "op-two-record-0001")["state"])
        self.assertEqual(1, self.revision())
        self.assertEqual(1, self.revision(task="A1"))

        answer = self.reconcile()
        self.assertEqual("resolved", answer["state"])
        self.assertEqual(["op-two-record-0001"], answer["resolved"])
        self.assertEqual([], answer["blocked"])
        self.assertEqual("active", self.record_metadata()["lifecycle"])
        self.assertEqual(2, self.revision())
        self.assertEqual(2, self.revision(task="A1"))

        journal = load_operation(self.root, "op-two-record-0001")
        self.assertEqual("applied", journal["state"])
        self.assertTrue(journal["result"]["recovered"])
        self.assertEqual([], temporary_files(self.root))

    def test_reconcile_finishes_an_operation_on_a_record_saved_with_crlf_endings(self):
        intent = self.root / "seq-001" / "intent.md"
        intent.write_bytes(intent.read_bytes().replace(b"\n", b"\r\n"))
        self.crash_during("apply_planned_changes", payload("lifecycle-change.json"))
        journal = load_operation(self.root, "op-lifecycle-0001")
        self.assertEqual(store.current_digest(intent), journal["changes"][0]["before"])
        self.assertEqual(1, self.revision())
        answer = self.reconcile()
        self.assertEqual("resolved", answer["state"], answer)
        self.assertEqual(2, self.revision())
        self.assertEqual("active", self.record_metadata()["lifecycle"])

    def test_a_journal_that_recorded_a_newline_translated_digest_still_matches(self):
        intent = self.root / "seq-001" / "intent.md"
        intent.write_bytes(intent.read_bytes().replace(b"\n", b"\r\n"))
        change = {"path": str(intent), "before": records.digest(intent.read_text(encoding="utf-8"))}
        self.assertEqual(store.APPLIED, store.change_state(dict(change, after=change["before"]))["state"])
        self.assertEqual(
            store.DIVERGED, store.change_state(dict(change, before="sha256:0", after="sha256:1"))["state"]
        )

    def test_reconcile_finishes_a_partially_applied_operation(self):
        self.apply_only_the_first_change(payload("two-record-change.json"))
        self.assertEqual(2, self.revision())
        self.assertEqual(1, self.revision(task="A1"))

        answer = self.reconcile()
        self.assertEqual("resolved", answer["state"])
        states = {entry["task"]: entry["state"] for entry in answer["operations"][0]["changes"]}
        self.assertEqual({None: "applied", "A1": "pending"}, states)
        self.assertEqual(2, self.revision(task="A1"))
        self.assertEqual("active", self.record_metadata(task="A1")["lifecycle"])

    def test_an_interrupted_view_refresh_leaves_an_applied_operation(self):
        self.crash_during("regenerate_views", payload("lifecycle-change.json"))
        journal = load_operation(self.root, "op-lifecycle-0001")
        self.assertEqual("applied", journal["state"])
        self.assertNotIn("views", journal)
        self.assertEqual(2, self.revision())

        answer = self.reconcile()
        self.assertEqual("resolved", answer["state"])
        self.assertEqual([], answer["operations"])
        self.assertTrue(answer["views"]["refreshed"], answer["views"])

        completed, retried = self.run_cli("transition", payload("lifecycle-change.json"))
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertTrue(retried["result"]["replayed"])
        self.assertEqual(2, self.revision())

    def test_reconcile_is_reachable_through_the_entrypoint(self):
        self.crash_during("apply_planned_changes", payload("two-record-change.json"))
        completed, answer = self.run_cli("reconcile")
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual("resolved", answer["result"]["state"])
        self.assertEqual(["op-two-record-0001"], answer["result"]["resolved"])
        self.assertEqual(2, self.revision(task="A1"))

    def test_reconcile_repeats_no_external_effect(self):
        self.crash_during("apply_planned_changes", payload("two-record-change.json"))
        observed = []
        original = store.run_git

        def watch(work_root, arguments):
            observed.append(list(arguments))
            return original(work_root, arguments)

        with mock.patch.object(store, "run_git", watch):
            self.assertEqual("resolved", self.reconcile()["state"])
        self.assertTrue(observed)
        self.assertEqual(
            [], [call for call in observed if call[0] in ("push", "fetch", "clone", "remote")]
        )

    @unittest.skipUnless(GIT_AVAILABLE, NEEDS_GIT)
    def test_a_reconciled_operation_ends_in_a_commit(self):
        initialize_repository(self.root)
        self.crash_during("apply_planned_changes", payload("two-record-change.json"))
        answer = self.reconcile()
        self.assertTrue(answer["commit"]["committed"], answer["commit"])
        self.assertIn('"lifecycle": "active"', git(self.root, "show", "HEAD:seq-001/tasks/A1.md").stdout)


class DivergenceTest(RecoveryCase):
    """Unexplained divergence stops reconciliation rather than overwriting it."""

    def diverge_the_task_record(self) -> str:
        self.apply_only_the_first_change(payload("two-record-change.json"))
        foreign = self.task_text() + "\nEdited outside the runtime.\n"
        (self.root / "seq-001" / "tasks" / "A1.md").write_text(foreign, encoding="utf-8")
        return foreign

    def test_unexplained_divergence_blocks_instead_of_overwriting(self):
        foreign = self.diverge_the_task_record()
        answer = self.reconcile()
        self.assertEqual("blocked", answer["state"])
        self.assertEqual(["op-two-record-0001"], answer["blocked"])
        self.assertEqual([], answer["resolved"])
        self.assertEqual(foreign, self.task_text())
        self.assertEqual("prepared", load_operation(self.root, "op-two-record-0001")["state"])
        self.assertFalse(answer["commit"]["committed"])
        self.assertIn("divergence", answer["commit"]["reason"])

    def test_the_blocked_change_names_why_it_could_not_be_finished(self):
        self.diverge_the_task_record()
        answer = self.reconcile()
        diverged = [entry for entry in answer["operations"][0]["changes"] if entry["state"] == "diverged"]
        self.assertEqual(1, len(diverged))
        self.assertEqual("A1", diverged[0]["task"])
        self.assertIn("outside this runtime", diverged[0]["reason"])
        self.assertNotEqual(diverged[0]["expected"], diverged[0]["found"])

    def test_a_diverged_operation_keeps_refusing_new_operations(self):
        self.diverge_the_task_record()
        self.reconcile()
        error = self.assert_fails_without_writing(
            "transition", payload("lifecycle-change.json"), "root-busy"
        )
        self.assertEqual(["op-two-record-0001"], error["detail"]["pending_operations"])

    def test_a_repeated_reconcile_stays_blocked_rather_than_forcing_the_change(self):
        foreign = self.diverge_the_task_record()
        self.assertEqual("blocked", self.reconcile()["state"])
        self.assertEqual("blocked", self.reconcile()["state"])
        self.assertEqual(foreign, self.task_text())

    def test_a_journal_entry_without_rendered_content_cannot_be_finished(self):
        operation = self.install_contentless_operation()
        before = (self.root / "seq-001" / "intent.md").read_text(encoding="utf-8")
        answer = self.reconcile()
        self.assertEqual("blocked", answer["state"])
        self.assertEqual([operation], answer["blocked"])
        self.assertIn("no rendered content", answer["operations"][0]["changes"][0]["reason"])
        self.assertEqual(before, (self.root / "seq-001" / "intent.md").read_text(encoding="utf-8"))


class ReconcileOwnershipTest(RecoveryCase):
    """Recovery inspects the owner before it takes the root over."""

    def test_reconcile_is_refused_while_a_live_coordinator_holds_the_root(self):
        ownership = store.acquire_lock(self.root, "session-delegation")
        self.addCleanup(store.release_lock, self.root, ownership)
        with self.assertRaises(RootBusyError) as raised:
            self.reconcile()
        self.assertEqual("alive", raised.exception.detail["liveness"])

    def test_reconcile_takes_over_from_a_coordinator_that_is_gone(self):
        self.crash_during("apply_planned_changes", payload("two-record-change.json"))
        self.install_owner("gone-owner.json", host=store.current_host())
        answer = self.reconcile()
        self.assertEqual("resolved", answer["state"])
        self.assertEqual(2, self.revision(task="A1"))
        self.assertFalse(store.lock_directory(self.root).exists())

    def test_a_retired_identity_is_not_reported_as_an_unwritten_reservation(self):
        document = store.read_tombstones(self.root)
        document["entries"].append({"seq": "SEQ-007", "state": "retired", "aliases": ["SEQ-008"]})
        store.write_json(store.tombstones_path(self.root), document)
        self.assertIn("SEQ-007", store.taken_ids(self.root))
        self.assertEqual(["SEQ-002"], self.reconcile()["reserved"])


@unittest.skipUnless(GIT_AVAILABLE, NEEDS_GIT)
class BackupTest(StoreCase):
    """Backup verifies the configured remote and pushes. It defines no archive format."""

    def setUp(self):
        super().setUp()
        initialize_repository(self.root)
        self.remote = self.project / "records.git"
        git(self.project, "init", "--bare", "-b", "main", str(self.remote))
        git(self.root, "remote", "add", "origin", str(self.remote))

    def test_backup_pushes_the_configured_remote(self):
        completed, answer = self.run_cli("backup", {"remote": "origin"})
        self.assertEqual(0, completed.returncode, completed.stderr)
        result = answer["result"]
        self.assertTrue(result["pushed"], result)
        self.assertTrue(result["complete"])
        self.assertEqual("origin", result["remote"])
        self.assertEqual(str(self.remote), result["url"])
        self.assertEqual("main", result["branch"])
        self.assertIsNone(result["reason"])
        self.assertEqual(result["commit"], git(self.remote, "rev-parse", "HEAD").stdout.strip())

    def test_backup_reports_records_the_push_does_not_carry(self):
        (self.root / "seq-001" / "notes.md").write_text("Written outside a transition.\n", encoding="utf-8")
        _, answer = self.run_cli("backup")
        result = answer["result"]
        self.assertTrue(result["pushed"])
        self.assertFalse(result["complete"])
        self.assertEqual(["seq-001/notes.md"], result["uncommitted"])
        self.assertIn("not committed", result["reason"])

    def test_backup_without_a_remote_names_the_command_that_adds_one(self):
        git(self.root, "remote", "remove", "origin")
        completed, answer = self.run_cli("backup")
        self.assertEqual(1, completed.returncode)
        self.assertEqual("invalid-identity", answer["error"]["code"])
        self.assertIn("remote add", answer["error"]["message"])

    def test_a_remote_name_that_is_not_a_remote_name_is_refused(self):
        completed, answer = self.run_cli("backup", {"remote": "--upload-pack=touch"})
        self.assertEqual(1, completed.returncode)
        self.assertEqual("invalid-request", answer["error"]["code"])


@unittest.skipUnless(GIT_AVAILABLE, NEEDS_GIT)
class RestoreTest(StoreCase):
    """Restore is a checkout of the repository that already holds the records."""

    def setUp(self):
        super().setUp()
        initialize_repository(self.root)
        self.target = self.project / "restored"

    def build_source(self) -> str:
        completed, _ = self.run_cli("accept", payload("acceptance.json"), "--seq", "SEQ-001")
        self.assertEqual(0, completed.returncode, completed.stderr)
        operation = self.install_prepared_operation()
        git(self.root, "add", "-A")
        git(self.root, "commit", "-m", "Accept SEQ-001 and leave one operation prepared")
        return operation

    def restore_request(self, document) -> Request:
        return cast("Request", dict(self.request("restore", document), work_root=str(self.target)))

    def restored_record(self) -> Record:
        return records.read_record(self.target / "seq-001" / "intent.md")

    def test_a_restore_into_an_empty_root_reproduces_the_records(self):
        operation = self.build_source()
        source_text = (self.root / "seq-001" / "intent.md").read_text(encoding="utf-8")

        result = store.restore(self.restore_request({"source": str(self.root)}))
        self.assertTrue(result["restored"])
        self.assertEqual(NAMESPACE, result["namespace"])
        self.assertEqual(["SEQ-001"], result["identities"])
        self.assertEqual(["SEQ-002"], result["reserved"])
        self.assertEqual([operation], result["pending_operations"])
        self.assertEqual(source_text, (self.target / "seq-001" / "intent.md").read_text(encoding="utf-8"))
        self.assertEqual(
            git(self.root, "rev-parse", "HEAD").stdout.strip(),
            git(self.target, "rev-parse", "HEAD").stdout.strip(),
        )

    def test_the_restored_acceptance_still_applies_to_the_restored_scope(self):
        self.build_source()
        store.restore(self.restore_request({"source": str(self.root)}))
        restored = self.restored_record()
        metadata: Dict[str, Any] = restored["metadata"]
        acceptance = metadata["acceptance"]
        self.assertEqual("maintainer", acceptance["actor"])
        self.assertEqual("maintainer decision", acceptance["authority"]["source"])
        self.assertEqual(records.scope_fingerprint(restored), acceptance["fingerprint"])
        self.assertTrue(records.acceptance_applies(restored))

    def test_a_named_revision_is_checked_out_rather_than_the_default_branch(self):
        self.build_source()
        first = git(self.root, "rev-list", "--max-parents=0", "HEAD").stdout.strip()
        result = store.restore(self.restore_request({"source": str(self.root), "revision": first}))
        self.assertEqual(first, result["commit"])
        self.assertEqual([], result["pending_operations"])
        self.assertEqual(1, self.restored_record()["identity"]["revision"])
        self.assertNotIn("acceptance", self.restored_record()["metadata"])

    def test_a_root_that_already_holds_records_is_never_overwritten(self):
        self.build_source()
        with self.assertRaises(InvalidIdentityError) as raised:
            store.restore(self.request("restore", {"source": str(self.root)}))
        self.assertIn("empty work root", str(raised.exception))
        self.assertEqual(2, self.record_metadata()["revision"])

    def test_restore_needs_a_source_repository(self):
        with self.assertRaises(InvalidRequestError):
            store.restore(self.restore_request({}))
        self.assertFalse(self.target.exists())

    def test_a_source_that_looks_like_a_git_option_is_refused(self):
        with self.assertRaises(InvalidRequestError):
            store.restore(self.restore_request({"source": "--upload-pack=touch /tmp/pwned"}))
        self.assertFalse(self.target.exists())

    def test_a_revision_that_looks_like_a_git_option_is_refused(self):
        self.build_source()
        with self.assertRaises(InvalidRequestError):
            store.restore(
                self.restore_request({"source": str(self.root), "revision": "--exec=touch /tmp/pwned"})
            )

    def test_restore_is_reachable_through_the_entrypoint(self):
        self.build_source()
        project = self.project / "elsewhere"
        project.mkdir()
        (project / ".session-flow.json").write_text(
            json.dumps({"paths": {"work": "work"}}), encoding="utf-8"
        )
        completed, answer = self.run_cli(
            "restore", {"source": str(self.root)}, project=project
        )
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(["SEQ-001"], answer["result"]["identities"])
        self.assertTrue((project / "work" / "namespace.json").is_file())


@unittest.skipUnless(GIT_AVAILABLE, NEEDS_GIT)
class VersioningReportTest(StoreCase):
    """What versions the work root: its own repository, an enclosing one, or nothing.

    `git rev-parse --show-toplevel` run inside the root answers for the nearest
    enclosing repository, so the report must not read that as the root being versioned.
    """

    def ignore_the_work_root(self) -> None:
        (self.project / ".gitignore").write_text("_devdocs/work/\n", encoding="utf-8")

    def report(self) -> dict:
        return store.versioning_report(self.root)

    def test_a_root_that_is_its_own_repository_is_versioned(self):
        initialize_repository(self.root)
        report = self.report()
        self.assertTrue(report["versioned"])
        self.assertTrue(report["own_repository"])
        self.assertEqual(os.path.realpath(self.root), os.path.realpath(report["repository"]))

    def test_a_root_ignored_by_the_enclosing_repository_is_unversioned(self):
        self.ignore_the_work_root()
        initialize_repository(self.project)
        report = self.report()
        self.assertFalse(report["versioned"])
        self.assertEqual(
            os.path.realpath(self.project), os.path.realpath(report["enclosing_repository"])
        )
        self.assertIn("ignored by the enclosing repository", report["limitations"][0])

    def test_a_root_tracked_by_the_enclosing_repository_is_versioned_by_it(self):
        initialize_repository(self.project)
        report = self.report()
        self.assertTrue(report["versioned"])
        self.assertFalse(report["own_repository"])
        self.assertEqual(os.path.realpath(self.project), os.path.realpath(report["repository"]))

    def test_a_root_in_no_repository_at_all_is_unversioned(self):
        report = self.report()
        self.assertFalse(report["versioned"])
        self.assertNotIn("enclosing_repository", report)
        self.assertIn("is not a Git repository", report["limitations"][0])

    def test_doctor_reports_an_ignored_nested_root_as_unversioned(self):
        self.ignore_the_work_root()
        initialize_repository(self.project)
        completed, answer = self.run_cli("doctor")
        self.assertEqual(0, completed.returncode, completed.stderr)
        storage = answer["result"]["storage"]
        self.assertFalse(storage["versioned"])
        self.assertTrue(
            any("ignored by the enclosing repository" in line for line in storage["limitations"]),
            storage["limitations"],
        )

    def enclosing_repository_with_a_remote(self) -> Path:
        self.ignore_the_work_root()
        initialize_repository(self.project)
        remote = self.project / "enclosing.git"
        git(self.project, "init", "--bare", "-b", "main", str(remote))
        git(self.project, "remote", "add", "origin", str(remote))
        return remote

    def test_backup_refuses_a_root_the_enclosing_repository_ignores(self):
        """Otherwise backup resolves the enclosing repository's remote and pushes that instead."""
        remote = self.enclosing_repository_with_a_remote()
        completed, answer = self.run_cli("backup")
        self.assertEqual(1, completed.returncode, completed.stdout)
        self.assertEqual("invalid-identity", answer["error"]["code"])
        self.assertIn("ignored by the enclosing repository", answer["error"]["message"])
        self.assertEqual("0", git(remote, "rev-list", "--all", "--count").stdout.strip())

    def test_a_transition_on_an_ignored_nested_root_names_the_unversioned_reason(self):
        self.enclosing_repository_with_a_remote()
        commit = store.commit_work_root(self.root, "session-flow: transition", {})
        self.assertFalse(commit["committed"])
        self.assertIn("ignored by the enclosing repository", commit["reason"])


class BindNamespaceTest(StoreCase):
    """`bind-namespace` creates the work root's namespace.json and binds repositories into it."""

    def bind(self, document=None, *, project=None):
        completed, answer = self.run_cli("bind-namespace", document, project=project)
        return completed, answer

    def namespace_document(self) -> dict:
        return json.loads((self.root / "namespace.json").read_text(encoding="utf-8"))

    @unittest.skipUnless(GIT_AVAILABLE, NEEDS_GIT)
    def test_a_bound_root_stays_clean_after_a_locked_operation(self):
        shutil.rmtree(self.root)
        self.root.mkdir()
        initialize_repository(self.root)
        completed, answer = self.bind()
        self.assertEqual(0, completed.returncode, answer)
        self.assertTrue(answer["result"]["commit"]["committed"], answer)
        self.assertEqual("", git(self.root, "status", "--porcelain").stdout)

        completed, answer = self.run_cli("transition", payload("new-item.json"))
        self.assertEqual(0, completed.returncode, answer)
        self.assertTrue(answer["result"]["commit"]["committed"], answer)
        self.assertEqual("", git(self.root, "status", "--porcelain").stdout)
        self.assertEqual("", git(self.root, "ls-files", "--", ".state").stdout)
        self.assertTrue(store.operations_directory(self.root).is_dir())
        self.assertTrue(store.tombstones_path(self.root).is_file())
        self.assertEqual([], store.record_changes(self.root))

    @unittest.skipUnless(GIT_AVAILABLE, NEEDS_GIT)
    def test_binding_preserves_existing_ignore_rules_and_is_idempotent(self):
        initialize_repository(self.root)
        ignore = self.root / ".gitignore"
        ignore.write_text("local-notes", encoding="utf-8")
        completed, answer = self.bind()
        self.assertEqual(0, completed.returncode, answer)
        self.assertEqual("local-notes\n/.state/\n", ignore.read_text(encoding="utf-8"))
        completed, answer = self.bind()
        self.assertEqual(0, completed.returncode, answer)
        self.assertFalse(answer["result"]["changed"])
        self.assertEqual("local-notes\n/.state/\n", ignore.read_text(encoding="utf-8"))

    def test_an_unbound_root_gets_a_namespace_written_by_the_runtime(self):
        (self.root / "namespace.json").unlink()
        completed, answer = self.bind()
        self.assertEqual(0, completed.returncode, completed.stderr)
        result = answer["result"]
        self.assertTrue(result["created"])
        self.assertEqual(records.parse_namespace(result["namespace"]), result["namespace"])
        self.assertEqual(store.RECORD_FORMAT_VERSION, self.namespace_document()["format"])
        self.assertEqual([], self.namespace_document()["repositories"])

    def test_an_absent_work_root_is_created_with_its_namespace(self):
        shutil.rmtree(self.root)
        completed, answer = self.bind()
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertTrue(answer["result"]["created"])
        self.assertTrue((self.root / "namespace.json").is_file())

    def test_a_second_call_never_reallocates_the_namespace(self):
        before = self.namespace_document()
        completed, answer = self.bind()
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertFalse(answer["result"]["created"])
        self.assertFalse(answer["result"]["changed"])
        self.assertEqual(before, self.namespace_document())

    def test_a_repository_binding_is_added_once(self):
        (self.project / "sibling").mkdir()
        existing = self.namespace_document()["repositories"]
        binding = {"repository": {"name": "sibling", "path": "../../sibling"}}
        _, first = self.bind(binding)
        self.assertTrue(first["result"]["changed"])
        self.assertEqual(existing + [binding["repository"]], self.namespace_document()["repositories"])
        _, second = self.bind(binding)
        self.assertFalse(second["result"]["changed"])
        self.assertEqual(existing + [binding["repository"]], self.namespace_document()["repositories"])

    def test_a_binding_that_is_not_a_directory_is_refused_before_writing(self):
        error = self.assert_fails_without_writing(
            "bind-namespace", {"repository": {"name": "gone", "path": "../../gone"}}, "invalid-identity"
        )
        self.assertIn("not a directory", error["message"])

    def test_a_name_already_bound_elsewhere_is_a_conflict_rather_than_an_overwrite(self):
        (self.project / "sibling").mkdir()
        (self.project / "other").mkdir()
        self.bind({"repository": {"name": "sibling", "path": "../../sibling"}})
        error = self.assert_fails_without_writing(
            "bind-namespace", {"repository": {"name": "sibling", "path": "../../other"}}, "invalid-identity"
        )
        self.assertIn("already bound", error["message"])

    def test_a_locked_root_refuses_to_bind(self):
        self.install_owner("live-owner.json", pid=os.getpid())
        self.assert_fails_without_writing("bind-namespace", None, "root-busy")


class DoctorStorageTest(StoreCase):
    """`doctor` reports the work root's recovery and versioning state as limitations."""

    def storage(self) -> dict:
        completed, answer = self.run_cli("doctor")
        self.assertEqual(0, completed.returncode, completed.stderr)
        return answer["result"]["storage"]

    def assert_limitation(self, storage: dict, fragment: str) -> None:
        self.assertTrue(
            any(fragment in limitation for limitation in storage["limitations"]),
            storage["limitations"],
        )

    def test_an_unversioned_work_root_is_named_as_a_limitation(self):
        storage = self.storage()
        self.assertFalse(storage["versioned"])
        self.assert_limitation(storage, "backup and restore are unavailable")
        self.assert_limitation(storage, "init -b main")

    @unittest.skipUnless(GIT_AVAILABLE, NEEDS_GIT)
    def test_a_versioned_root_without_a_remote_names_that_limitation(self):
        initialize_repository(self.root)
        storage = self.storage()
        self.assertTrue(storage["versioned"])
        self.assertEqual("main", storage["branch"])
        self.assertEqual([], storage["remotes"])
        self.assert_limitation(storage, "no Git remote")

    @unittest.skipUnless(GIT_AVAILABLE, NEEDS_GIT)
    def test_a_versioned_root_with_a_remote_reports_no_versioning_limitation(self):
        initialize_repository(self.root)
        git(self.root, "remote", "add", "origin", str(self.project / "records.git"))
        storage = self.storage()
        self.assertEqual(["origin"], storage["remotes"])
        self.assertEqual(
            [], [line for line in storage["limitations"] if "backup" in line or "remote" in line]
        )

    def test_doctor_reports_pending_operations_and_unwritten_reservations(self):
        operation = self.install_prepared_operation()
        storage = self.storage()
        self.assertEqual([operation], storage["pending_operations"])
        self.assertEqual(["SEQ-002"], storage["reserved"])

    def test_an_unreadable_namespace_is_a_limitation_rather_than_a_crash(self):
        (self.root / "namespace.json").write_text("{ this is not JSON", encoding="utf-8")
        completed, answer = self.run_cli("doctor")
        self.assertEqual(0, completed.returncode, completed.stderr)
        storage = answer["result"]["storage"]
        self.assertIsNone(storage["namespace"])
        self.assert_limitation(storage, "namespace.json")

    def test_an_absent_work_root_is_named_rather_than_created(self):
        shutil.rmtree(self.root)
        storage = self.storage()
        self.assertFalse(storage["versioned"])
        self.assert_limitation(storage, "session-init")
        self.assertFalse(self.root.exists())

    def test_doctor_reports_the_lock_state_of_the_work_root(self):
        self.assertFalse(self.storage()["locked"])
        ownership = store.acquire_lock(self.root, "session-next")
        self.addCleanup(store.release_lock, self.root, ownership)
        self.assertTrue(self.storage()["locked"])


class UnversionedRootTest(StoreCase):
    """Without Git there is no backup and no restore, and the runtime says so."""

    def test_backup_on_an_unversioned_root_is_refused(self):
        completed, answer = self.run_cli("backup")
        self.assertEqual(1, completed.returncode)
        self.assertEqual("invalid-identity", answer["error"]["code"])
        self.assertIn("backup is unavailable", answer["error"]["message"])

    def test_reconcile_reports_that_an_unversioned_recovery_was_not_committed(self):
        answer = store.reconcile(self.request("reconcile"))
        self.assertFalse(answer["commit"]["committed"])
        self.assertIn("backup and restore are unavailable", answer["commit"]["reason"])


if __name__ == "__main__":
    unittest.main()
