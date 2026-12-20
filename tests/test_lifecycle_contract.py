"""The lifecycle guard checked pair by pair against the transition table in the contract.

The table is parsed out of `references/work-item-contract.md`, so a contract edit that the runtime
does not follow, or a runtime change the contract does not describe, fails here. For every pair the
table lists, the runtime must allow it, refuse it without a claim unless the table names a decision
actor or an acceptance record, and release an existing claim exactly where the table says so. Every
pair the table does not list must be refused before any write.

The cases run the store's handlers in-process against a temporary copy of the synthetic work root.
"""

import re
import sys
import unittest
from pathlib import Path

TESTS_ROOT = Path(__file__).resolve().parent
if str(TESTS_ROOT) not in sys.path:
    sys.path.insert(0, str(TESTS_ROOT))

import test_store as _store_tests  # noqa: E402

from session_flow import SessionFlowError, records, store  # noqa: E402

CONTRACT = TESTS_ROOT.parent / "references" / "work-item-contract.md"
TABLE_HEADER = "| From | To | Requires |"
SECTION = "## Lifecycle states and legal transitions"
HOLDER = "agent:holder"
OTHER = "agent:other"
DECIDER = "user:owner"
COORDINATOR = "session-next"
AUTHORITY = {"source": "user request", "revision": "2026-12-19T10:00:00Z"}
CORRECTION = {"actor": DECIDER, "at": "2026-12-19T10:00:00Z", "reason": "the closure was premature"}

StoreCase = _store_tests.StoreCase
snapshot = _store_tests.snapshot


def contract_table() -> dict:
    """Map each (from, to) pair of the contract's transition table to its `Requires` text."""
    section = CONTRACT.read_text(encoding="utf-8").split(SECTION, 1)[1].split("\n## ", 1)[0]
    lines = section.splitlines()
    start = lines.index(TABLE_HEADER)
    pairs = {}
    for line in lines[start + 2:]:
        if not line.startswith("|"):
            break
        source, targets, requires = [cell.strip() for cell in line.strip().strip("|").split("|")]
        for held in re.findall(r"`([a-z]+)`", source):
            for target in re.findall(r"`([a-z]+)`", targets):
                if (held, target) in pairs:
                    raise AssertionError("the contract lists %s -> %s twice" % (held, target))
                pairs[(held, target)] = requires
    return pairs


def claim_free(requires: str) -> bool:
    """The pairs the claim guard exempts: an acceptance record, or a decision actor instead of a claim."""
    text = requires.lower()
    return "decision actor" in text or "acceptance record" in text


def needs_decision_actor(requires: str) -> bool:
    return "decision actor" in requires.lower()


def releases_claim(requires: str) -> bool:
    return "claim is released" in requires.lower()


def needs_correction(requires: str) -> bool:
    return "correction record" in requires.lower()


TABLE = contract_table()


class ContractTableTest(unittest.TestCase):
    def test_the_table_is_parsed(self):
        self.assertGreaterEqual(len(TABLE), 15, TABLE)

    def test_the_runtime_allows_exactly_the_pairs_the_table_lists(self):
        legal = {(held, target) for held, targets in records.LEGAL_TRANSITIONS.items() for target in targets}
        self.assertEqual(set(TABLE), legal)

    def test_every_state_named_in_the_table_is_a_runtime_lifecycle(self):
        named = {state for pair in TABLE for state in pair}
        self.assertEqual(set(records.LIFECYCLE_STATES), named)


class LifecycleGuardTest(StoreCase):
    """Each pair is driven on SEQ-001/A1, set up in the pair's source state."""

    def prepare(self, held: str, target: str, claim_actor=None) -> None:
        self.drop_claim(task="A1")
        self.patch_record({"lifecycle": held}, task="A1")
        if target == records.LIFECYCLE_DONE:
            self.accept_fixture(task="A1")
            fingerprint = records.scope_fingerprint(records.read_record(store.record_path(self.root, "SEQ-001", "A1")))
            self.patch_record({"evidence": [{"criteria": "check", "fingerprint": fingerprint, "result": "pass"}]}, task="A1")
        if claim_actor is not None:
            self.seed_claim(actor=claim_actor, task="A1")

    def document(self, held: str, target: str, actor) -> tuple:
        """The command and payload that ask for the pair, as a caller following the table sends them."""
        requires = TABLE[(held, target)]
        revision = self.record_metadata(task="A1")["revision"]
        document = {"coordinator": COORDINATOR, "provenance": {"reason": "contract table check"}}
        if actor is not None:
            document["actor"] = actor
        if needs_correction(requires):
            document["correction"] = CORRECTION
        if target == records.LIFECYCLE_ACCEPTED:
            document.pop("provenance")
            document.update(authority=AUTHORITY, scope=["implement"], expect_revision=revision)
            return "accept", document
        document["changes"] = [
            {"seq": "SEQ-001", "task": "A1", "expect_revision": revision, "metadata": {"lifecycle": target}}
        ]
        return "transition", document

    def run_command(self, command: str, document: dict) -> dict:
        handler = store.accept if command == "accept" else store.transition
        return handler(self.request(command, document, seq="SEQ-001", task="A1"))

    def assert_refused(self, command: str, document: dict, code: str) -> SessionFlowError:
        before = snapshot(self.root)
        with self.assertRaises(SessionFlowError) as raised:
            self.run_command(command, document)
        self.assertEqual(code, raised.exception.code, str(raised.exception))
        self.assertEqual(before, snapshot(self.root), "a refused change must not write")
        return raised.exception

    def assert_moved(self, command: str, document: dict, target: str) -> dict:
        self.run_command(command, document)
        metadata = self.record_metadata(task="A1")
        self.assertEqual(target, metadata["lifecycle"])
        return metadata

    def test_an_unclaimed_record_moves_only_where_the_table_exempts_the_claim(self):
        for (held, target), requires in sorted(TABLE.items()):
            with self.subTest(pair="%s -> %s" % (held, target), requires=requires):
                self.setUp()
                self.prepare(held, target)
                command, document = self.document(held, target, DECIDER)
                if claim_free(requires):
                    metadata = self.assert_moved(command, document, target)
                    self.assertNotIn("claim", metadata)
                else:
                    self.assert_refused(command, document, "missing-authority")

    def test_a_decision_actor_pair_needs_the_payload_to_name_its_actor(self):
        for (held, target), requires in sorted(TABLE.items()):
            if not needs_decision_actor(requires):
                continue
            with self.subTest(pair="%s -> %s" % (held, target)):
                self.setUp()
                self.prepare(held, target)
                command, document = self.document(held, target, None)
                self.assert_refused(command, document, "missing-authority")

    def test_a_claimed_record_moves_for_its_holder_and_releases_the_claim_where_the_table_says(self):
        for (held, target), requires in sorted(TABLE.items()):
            if claim_free(requires):
                continue
            with self.subTest(pair="%s -> %s" % (held, target), requires=requires):
                self.setUp()
                self.prepare(held, target, claim_actor=HOLDER)
                command, document = self.document(held, target, HOLDER)
                metadata = self.assert_moved(command, document, target)
                if releases_claim(requires):
                    self.assertNotIn("claim", metadata)
                else:
                    self.assertEqual(HOLDER, metadata["claim"]["actor"])

    def test_a_claimed_record_refuses_an_actor_that_does_not_hold_the_claim(self):
        for (held, target), requires in sorted(TABLE.items()):
            if claim_free(requires):
                continue
            with self.subTest(pair="%s -> %s" % (held, target)):
                self.setUp()
                self.prepare(held, target, claim_actor=HOLDER)
                command, document = self.document(held, target, OTHER)
                self.assert_refused(command, document, "missing-authority")

    def test_every_pair_the_table_does_not_list_is_refused_before_any_write(self):
        for held in records.LIFECYCLE_STATES:
            for target in records.LIFECYCLE_STATES:
                if held == target or (held, target) in TABLE:
                    continue
                with self.subTest(pair="%s -> %s" % (held, target)):
                    self.setUp()
                    self.prepare(held, target, claim_actor=HOLDER)
                    revision = self.record_metadata(task="A1")["revision"]
                    document = {
                        "coordinator": COORDINATOR,
                        "actor": HOLDER,
                        "correction": CORRECTION,
                        "changes": [{"seq": "SEQ-001", "task": "A1", "expect_revision": revision,
                                     "metadata": {"lifecycle": target}}],
                    }
                    self.assert_refused("transition", document, "invalid-identity")


class ReportedCasesTest(StoreCase):
    """The two cases of the report: cancelling a captured item, and the claim left on a cancelled one."""

    def transition_document(self, target: str, actor, task=None) -> dict:
        change = {"seq": "SEQ-001", "expect_revision": self.record_metadata(task=task)["revision"],
                  "metadata": {"lifecycle": target}}
        if task:
            change["task"] = task
        document = {"coordinator": COORDINATOR, "provenance": {"reason": "the user rejected the scope"},
                    "changes": [change]}
        if actor:
            document["actor"] = actor
        return document

    def test_a_captured_item_is_cancelled_or_deferred_by_a_decision_actor_without_a_claim(self):
        for target in (records.LIFECYCLE_CANCELLED, records.LIFECYCLE_DEFERRED):
            with self.subTest(target=target):
                self.setUp()
                self.drop_claim()
                self.patch_record({"lifecycle": "captured"})
                completed, answer = self.run_cli("transition", self.transition_document(target, DECIDER))
                self.assertEqual(0, completed.returncode, completed.stdout)
                self.assertEqual(target, self.record_metadata()["lifecycle"])
                self.assertNotIn("acceptance", self.record_metadata())

    def test_a_captured_item_is_not_cancelled_without_a_named_actor(self):
        self.drop_claim()
        self.patch_record({"lifecycle": "captured"})
        before = snapshot(self.root)
        completed, answer = self.run_cli("transition", self.transition_document("cancelled", None))
        self.assertEqual(1, completed.returncode, completed.stdout)
        self.assertEqual("missing-authority", answer["error"]["code"])
        self.assertIn("actor", answer["error"]["message"])
        self.assertEqual(before, snapshot(self.root))

    def test_cancelling_an_active_item_drops_its_claim_from_show(self):
        self.patch_record({"lifecycle": "active"})
        self.run_cli("transition", self.transition_document("cancelled", _store_tests.FIXTURE_COORDINATOR))
        completed, answer = self.run_cli("show", None, "--seq", "SEQ-001")
        self.assertEqual(0, completed.returncode, completed.stdout)
        self.assertEqual("cancelled", answer["result"]["metadata"]["lifecycle"])
        self.assertNotIn("claim", answer["result"]["metadata"])

    def test_deferring_through_revise_drops_the_claim_too(self):
        self.patch_record({"lifecycle": "active"})
        revision = self.record_metadata()["revision"]
        store.revise(self.request("revise", {"actor": _store_tests.FIXTURE_COORDINATOR, "expect_revision": revision,
                                             "metadata": {"lifecycle": "deferred"}}, seq="SEQ-001"))
        self.assertEqual("deferred", self.record_metadata()["lifecycle"])
        self.assertNotIn("claim", self.record_metadata())

    def test_revise_cancels_a_captured_item_for_a_decision_actor_only(self):
        self.drop_claim()
        self.patch_record({"lifecycle": "captured"})
        revision = self.record_metadata()["revision"]
        document = {"coordinator": COORDINATOR, "expect_revision": revision, "metadata": {"lifecycle": "cancelled"}}
        with self.assertRaises(SessionFlowError) as raised:
            store.revise(self.request("revise", document, seq="SEQ-001"))
        self.assertEqual("missing-authority", raised.exception.code)
        store.revise(self.request("revise", dict(document, actor=DECIDER), seq="SEQ-001"))
        self.assertEqual("cancelled", self.record_metadata()["lifecycle"])

    def test_a_deferred_record_that_still_carries_a_claim_moves_only_for_its_holder(self):
        self.patch_record({"lifecycle": "deferred"})
        before = snapshot(self.root)
        with self.assertRaises(SessionFlowError) as raised:
            store.transition(self.request("transition", self.transition_document("captured", DECIDER)))
        self.assertEqual("missing-authority", raised.exception.code)
        self.assertEqual(before, snapshot(self.root))
        store.transition(self.request(
            "transition", self.transition_document("captured", _store_tests.FIXTURE_COORDINATOR)))
        self.assertEqual("captured", self.record_metadata()["lifecycle"])

    def applies(self) -> bool:
        return records.acceptance_status(records.read_record(store.record_path(self.root, "SEQ-001", None)))["applies"]

    def test_parked_work_comes_back_without_the_acceptance_it_had(self):
        routes = (
            ("deferred", ("accepted",)),
            ("deferred", ("captured", "accepted")),
            ("cancelled", ("captured", "accepted")),
        )
        for parked, route in routes:
            with self.subTest(parked=parked, route=route):
                self.setUp()
                self.drop_claim()
                self.accept_fixture()
                self.patch_record({"lifecycle": parked})
                self.assertTrue(self.applies())
                for target in route:
                    document = dict(self.transition_document(target, OTHER), correction=CORRECTION)
                    store.transition(self.request("transition", document))
                self.assertEqual("accepted", self.record_metadata()["lifecycle"])
                self.assertNotIn("acceptance", self.record_metadata())
                self.assertFalse(self.applies(), "the old acceptance must not be carried forward")

    def test_revise_does_not_carry_the_acceptance_out_of_deferred_either(self):
        self.drop_claim()
        self.accept_fixture()
        self.patch_record({"lifecycle": "deferred"})
        document = {"actor": OTHER, "expect_revision": self.record_metadata()["revision"],
                    "metadata": {"lifecycle": "accepted"}}
        store.revise(self.request("revise", document, seq="SEQ-001"))
        self.assertFalse(self.applies())

    def test_accept_brings_deferred_work_back_with_a_new_acceptance(self):
        self.drop_claim()
        self.accept_fixture()
        self.patch_record({"lifecycle": "deferred"})
        document = {"actor": DECIDER, "authority": AUTHORITY, "scope": ["implement"],
                    "expect_revision": self.record_metadata()["revision"]}
        store.accept(self.request("accept", document, seq="SEQ-001"))
        metadata = self.record_metadata()
        self.assertEqual("accepted", metadata["lifecycle"])
        self.assertEqual(DECIDER, metadata["acceptance"]["actor"])
        self.assertTrue(self.applies())


if __name__ == "__main__":
    unittest.main()
