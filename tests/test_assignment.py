"""The structured `assignment` on task records: validation, history, ownership and doctor."""

import json
import subprocess
import sys
import unittest

import test_store as fixtures
from session_flow import assignment, records, store

BASE = "0123456789abcdef0123456789abcdef01234567"


def valid(**overrides) -> dict:
    value = {
        "actor": fixtures.FIXTURE_COORDINATOR,
        "repository": "git@example.com:org/app.git",
        "target": "origin/main",
        "checkout": "/srv/worktrees/task-a1",
        "branch": "task-a1",
        "base": BASE,
        "project_root": "/srv/project",
        "work_root": "/srv/project/_devdocs/work",
        "namespace": fixtures.NAMESPACE,
    }
    value.update(overrides)
    return {key: item for key, item in value.items() if item is not None}


class AssignmentRecordTest(fixtures.StoreCase):
    def setUp(self):
        super().setUp()
        self.seed_claim(task="A1")

    def stored(self) -> dict:
        return self.record_metadata(task="A1")

    def revise(self, metadata: dict, ok: bool = True, **extra) -> dict:
        document = dict({"expect_revision": self.stored()["revision"], "metadata": metadata}, **extra)
        completed, answer = self.run_cli("revise", document, "--seq", "SEQ-001", "--task", "A1")
        self.assertEqual(ok, answer["ok"], answer)
        return answer

    def test_a_valid_assignment_is_normalized_and_stamped(self):
        self.revise({"assignment": valid(checkout="/srv/worktrees/./task-a1/", base=BASE.upper())})
        stored = self.stored()["assignment"]
        self.assertEqual("/srv/worktrees/task-a1", stored["checkout"])
        self.assertEqual(BASE, stored["base"])
        self.assertIn("assigned_at", stored)
        self.assertNotIn("assignment_history", self.stored())

    def test_revising_keeps_the_previous_assignment_as_history(self):
        self.revise({"assignment": valid()})
        first = self.stored()["assignment"]
        self.revise({"assignment": valid(branch="task-a1-retry")})
        metadata = self.stored()
        self.assertEqual("task-a1-retry", metadata["assignment"]["branch"])
        self.assertEqual(1, len(metadata["assignment_history"]))
        self.assertEqual(first["branch"], metadata["assignment_history"][0]["branch"])
        self.assertIn("replaced_at", metadata["assignment_history"][0])
        self.revise({"assignment": None})
        metadata = self.stored()
        self.assertNotIn("assignment", metadata)
        self.assertEqual(2, len(metadata["assignment_history"]))

    def test_sending_the_stored_assignment_back_is_a_no_op(self):
        self.revise({"assignment": valid()})
        stored = self.stored()
        self.revise({"assignment": valid()})
        self.revise({"assignment": stored["assignment"]})
        after = self.stored()
        self.assertEqual(stored["assignment"], after["assignment"])
        self.assertNotIn("assignment_history", after)

    def test_invalid_assignments_are_refused_without_writing(self):
        cases = [
            "not an object",
            valid(checkout="relative/path"),
            valid(base="abc123"),
            valid(branch="refs/heads/task"),
            valid(branch="-x"),
            valid(branch="a..b"),
            valid(target="--all"),
            valid(namespace="0b0e7c51-93b6-4f6e-8a55-5d1f2a6c9e10"),
            valid(actor="someone-else"),
            valid(branch=None),
            dict(valid(), note="free text"),
            valid(prerequisites="main"),
            valid(integrated_as=["short"]),
        ]
        for value in cases:
            with self.subTest(value=value):
                document = {"expect_revision": self.stored()["revision"], "metadata": {"assignment": value}}
                self.assert_fails_without_writing_task(document)

    def assert_fails_without_writing_task(self, document: dict) -> None:
        before = fixtures.snapshot(self.root)
        completed, answer = self.run_cli("revise", document, "--seq", "SEQ-001", "--task", "A1")
        self.assertEqual(1, completed.returncode, completed.stdout)
        self.assertEqual("invalid-request", answer["error"]["code"], answer["error"]["message"])
        self.assertEqual(before, fixtures.snapshot(self.root))

    def test_history_is_runtime_owned(self):
        self.revise({"assignment": valid()})
        self.revise({"assignment": valid(branch="other")})
        document = {"expect_revision": self.stored()["revision"], "metadata": {"assignment_history": []}}
        self.assert_fails_without_writing_task(document)

    def test_transition_cannot_write_an_assignment(self):
        change = {"seq": "SEQ-001", "task": "A1", "expect_revision": self.stored()["revision"],
                  "metadata": {"assignment": valid()}}
        completed, answer = self.run_cli("transition", {"actor": fixtures.FIXTURE_COORDINATOR, "changes": [change]})
        self.assertFalse(answer["ok"], answer)
        self.assertEqual("invalid-request", answer["error"]["code"])
        self.assertIn("revise", answer["error"]["message"])

    def test_an_assignment_never_invalidates_acceptance(self):
        before = records.scope_fingerprint(records.read_record(store.record_path(self.root, "SEQ-001", "A1")))
        self.revise({"assignment": valid()})
        after = records.scope_fingerprint(records.read_record(store.record_path(self.root, "SEQ-001", "A1")))
        self.assertEqual(before, after)

    def test_a_new_record_drops_assignment_and_history(self):
        metadata = records.new_record_metadata({"assignment": valid(), "assignment_history": [], "title": "t"})
        self.assertNotIn("assignment", metadata)
        self.assertNotIn("assignment_history", metadata)

    def test_schema_revise_describes_the_assignment(self):
        # The name follows `schema` directly: argparse before Python 3.12 does not match an
        # optional positional once an option has come between it and the command.
        completed = subprocess.run(
            [sys.executable, "-B", str(fixtures.ENTRYPOINT), "--project-root", str(self.project), "schema", "revise"],
            capture_output=True,
            text=True,
            check=False,
        )
        described = json.loads(completed.stdout)["result"]["assignment"]
        self.assertEqual(list(assignment.REQUIRED_FIELDS), described["required"])
        self.assertIn("integrated_as", described["optional"])
        self.assertIn("assignment", described["example"]["metadata"])

    def test_doctor_reports_structured_note_only_and_invalid_records(self):
        note = "Assignment: checkout /srv/worktrees/task-a1, branch task-a1"
        current = self.stored()
        self.revise({}, body=note)
        report = self.doctor()["assignments"]
        self.assertIn("SEQ-001/A1", report["unstructured"])
        self.assertEqual([], report["invalid"])
        self.revise({"assignment": valid()})
        report = self.doctor()["assignments"]
        self.assertEqual(["SEQ-001/A1"], report["structured"])
        self.assertNotIn("SEQ-001/A1", report["unstructured"])
        self.patch_record({"assignment": dict(current.get("assignment") or valid(), base="HEAD")}, task="A1")
        storage = self.doctor()
        self.assertEqual("SEQ-001/A1", storage["assignments"]["invalid"][0]["record"])
        self.assertTrue(any("assignment" in line for line in storage["limitations"]))

    def doctor(self) -> dict:
        completed, answer = self.run_cli("doctor")
        self.assertEqual(0, completed.returncode, completed.stdout)
        return answer["result"]["storage"]


class OlderRuntimeTest(unittest.TestCase):
    """A record carrying an assignment stays readable as ordinary metadata."""

    def test_the_record_format_is_unchanged(self):
        from session_flow import RECORD_FORMAT_VERSION

        self.assertEqual(1, RECORD_FORMAT_VERSION)

    def test_an_assignment_round_trips_through_the_envelope(self):
        metadata = {"format": 1, "namespace": fixtures.NAMESPACE, "seq": "SEQ-001", "task": "A1",
                    "revision": 2, "assignment": valid()}
        text = records.render_record(metadata, "Scope.", "")
        self.assertEqual(valid(), records.parse_record(text)["metadata"]["assignment"])
        self.assertIn(json.dumps("assignment"), text)


if __name__ == "__main__":
    unittest.main()
