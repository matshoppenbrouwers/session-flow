"""Inputs of the wrong shape reach the store as named errors or documented defaults, never crashes.

Each case here was an unhandled exception before the store was typed for strict checking:
a change whose `scope` or `body` is not text, and stored metadata or journal fields that only a
hand edit could make the wrong shape.
"""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, cast

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_ROOT = REPO_ROOT / "scripts"
ENTRYPOINT = SCRIPTS_ROOT / "session-flow.py"
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "lifecycle" / "store"

if str(SCRIPTS_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT))

from session_flow import records, store  # noqa: E402
from session_flow._types import ImportPlan, JSONObject, Request  # noqa: E402


def snapshot(root: Path) -> dict:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


class ShapeCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.mkdtemp(prefix="session-flow-shapes-")
        self.addCleanup(shutil.rmtree, directory, True)
        self.project = Path(directory)
        self.root = self.project / "_devdocs" / "work"
        shutil.copytree(FIXTURES / "root", self.root)

    def transition(self, fixture: str, **change):
        document = json.loads((FIXTURES / "payloads" / fixture).read_text(encoding="utf-8"))
        document["changes"][0].update(change)
        path = self.project / "payload.json"
        path.write_text(json.dumps(document), encoding="utf-8")
        completed = subprocess.run(
            [
                sys.executable,
                "-B",
                str(ENTRYPOINT),
                "transition",
                "--project-root",
                str(self.project),
                "--input",
                str(path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        return json.loads(completed.stdout)

    def assert_refused(self, answer: dict, field: str) -> None:
        self.assertFalse(answer["ok"], answer)
        self.assertEqual("invalid-request", answer["error"]["code"], answer["error"]["message"])
        self.assertEqual(field, answer["error"]["detail"]["field"])


class ChangeTextTests(ShapeCase):
    def test_existing_record_refuses_a_scope_that_is_not_text(self):
        before = snapshot(self.root)
        answer = self.transition("lifecycle-change.json", metadata=None, scope=5)
        self.assert_refused(answer, "scope")
        self.assertEqual(before, snapshot(self.root))

    def test_existing_record_refuses_a_body_that_is_not_text(self):
        before = snapshot(self.root)
        answer = self.transition("lifecycle-change.json", metadata=None, body=["not", "text"])
        self.assert_refused(answer, "body")
        self.assertEqual(before, snapshot(self.root))

    def test_new_record_refuses_a_body_that_is_not_text_before_reserving_an_identity(self):
        before = snapshot(self.root)
        answer = self.transition("new-item.json", body=5)
        self.assert_refused(answer, "body")
        self.assertEqual(before, snapshot(self.root))

    def test_a_null_body_keeps_the_stored_body(self):
        before = records.read_record(store.record_path(self.root, "SEQ-001"))["body"]
        answer = self.transition("lifecycle-change.json", metadata=None, body=None)
        self.assertTrue(answer["ok"], answer)
        record = records.read_record(store.record_path(self.root, "SEQ-001"))
        self.assertEqual(before, record["body"])

    def test_text_scope_and_body_still_apply(self):
        answer = self.transition(
            "lifecycle-change.json", metadata=None, scope="A narrower scope.", body="New body."
        )
        self.assertTrue(answer["ok"], answer)
        record = records.read_record(store.record_path(self.root, "SEQ-001"))
        self.assertEqual("A narrower scope.", record["scope"])
        self.assertEqual("New body.", record["body"])


class StoredShapeTests(ShapeCase):
    def test_a_correction_list_that_is_text_is_kept_whole(self):
        metadata = cast("JSONObject", {"corrections": "earlier-note"})
        store.record_correction(metadata, {"reason": "fix"})
        self.assertEqual(["earlier-note", {"reason": "fix"}], metadata["corrections"])

    def test_a_correction_list_is_extended(self):
        metadata = cast("JSONObject", {"corrections": [{"reason": "first"}]})
        store.record_correction(metadata, {"reason": "second"})
        self.assertEqual([{"reason": "first"}, {"reason": "second"}], metadata["corrections"])

    def test_evidence_recorded_as_text_is_kept_whole(self):
        current = records.read_record(store.record_path(self.root, "SEQ-001"))
        current["metadata"][records.EVIDENCE_KEY] = "hand-written"
        patch = cast("JSONObject", {
            store.RESULT_FIELD: {
                "outcome": "passed",
                "recorded_at": "2026-09-07T11:00:00Z",
                "evidence": {"criteria": "one effective writer"},
            }
        })
        merged = store.with_result_evidence(current, patch, "agent:fixture")
        entries = cast("Any", merged[records.EVIDENCE_KEY])
        self.assertEqual(2, len(entries))
        self.assertEqual("hand-written", entries[0])
        self.assertEqual("one effective writer", entries[1]["criteria"])

    def test_a_registry_that_is_not_an_object_counts_as_unregistered(self):
        store.write_json(
            store.tombstones_path(self.root),
            {
                "format": 1,
                "entries": [{"seq": "SEQ-050", "state": "reserved", "registry": "origin"}],
            },
        )
        self.assertIsNone(store.registry_reservation(self.root, "SEQ-050"))
        result = store.with_registrations(self.root, {"reserved": ["SEQ-050"]})
        self.assertEqual({"reserved": ["SEQ-050"]}, result)

    def test_a_registry_object_is_still_reported(self):
        registry = {"remote": "origin", "ref": "refs/x", "commit": "abc", "attempts": 1}
        store.write_json(
            store.tombstones_path(self.root),
            {"format": 1, "entries": [{"seq": "SEQ-050", "state": "reserved", "registry": registry}]},
        )
        result = store.with_registrations(self.root, {"reserved": ["SEQ-050"]})
        self.assertEqual([dict(registry, seq="SEQ-050")], result["allocation"])

    def test_a_journaled_result_that_is_text_replays_as_empty(self):
        document = {
            "format": 1,
            "operation": "op-shape-0001",
            "state": store.APPLIED,
            "payload_fingerprint": "sha256:abc",
            "result": "applied",
        }
        store.write_json(store.operation_path(self.root, "op-shape-0001"), document)
        replayed = store.replayed_result(self.root, "op-shape-0001", "sha256:abc")
        self.assertEqual({"replayed": True}, replayed)

    def test_an_applied_import_whose_journaled_result_is_text_replays_as_empty(self):
        def git(*arguments):
            subprocess.run(
                ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *arguments],
                cwd=self.project,
                check=True,
                capture_output=True,
            )

        payload = {"operation": "op-shape-import", "coordinator": "session-next"}
        store.write_json(
            store.operation_path(self.root, "op-shape-import"),
            {
                "format": 1,
                "operation": "op-shape-import",
                "state": store.APPLIED,
                "payload_fingerprint": records.digest(payload),
                "result": "applied",
            },
        )
        namespace = store.read_namespace(self.root)["namespace"]
        git("init", "-q", "-b", "main")
        git("add", "-A")
        git("commit", "-q", "-m", "fixture")
        request = {
            "protocol": 1,
            "command": "import",
            "project_root": str(self.project),
            "work_root": str(self.root),
            "sequence_path": str(self.project / "_devdocs" / "SEQUENCE.md"),
            "namespace": namespace,
            "seq": None,
            "task": None,
            "input": payload,
            "config": {},
        }
        replayed = store.apply_import(cast("Request", request), cast("JSONObject", payload), cast("ImportPlan", {}))
        self.assertEqual({"replayed": True, "changed": False}, replayed)


if __name__ == "__main__":
    unittest.main()
