"""Inputs of the wrong shape that used to crash inside records instead of answering with an error."""

import sys
import unittest
from pathlib import Path
from typing import Any, cast

SCRIPTS_ROOT = Path(__file__).resolve().parent.parent / "scripts"
NAMESPACE = "6f1d4a02-3c58-4a1e-9b77-0c2f8d5e4411"

if str(SCRIPTS_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT))

import session_flow  # noqa: E402
from session_flow import records  # noqa: E402
from session_flow._types import Record, Request  # noqa: E402


def request(**fields) -> Request:
    base = {"namespace": NAMESPACE, "seq": "SEQ-001", "task": None, "input": {}}
    base.update(fields)
    return cast("Request", base)


def record(metadata_extra) -> Record:
    metadata = {
        "format": 1,
        "namespace": NAMESPACE,
        "seq": "SEQ-001",
        "revision": 1,
        "repositories": [],
    }
    metadata.update(metadata_extra)
    return cast(
        "Record",
        {"metadata": metadata, "identity": records.validate_identity(metadata), "scope": "s", "body": ""},
    )


class CaptureShapeTest(unittest.TestCase):
    def test_non_object_provenance_is_an_invalid_request(self):
        for provenance in ("user", ["a"], 5, True):
            with self.subTest(provenance=provenance):
                with self.assertRaises(session_flow.InvalidRequestError):
                    records.build_capture_metadata(request(), {"metadata": {"provenance": provenance}})

    def test_falsy_provenance_is_kept_as_supplied(self):
        for provenance in (None, "", 0, [], {}):
            with self.subTest(provenance=provenance):
                metadata = records.build_capture_metadata(request(), {"metadata": {"provenance": provenance}})
                self.assertEqual(provenance, metadata["provenance"])

    def test_object_provenance_is_kept(self):
        metadata = records.build_capture_metadata(request(), {"metadata": {"provenance": {"by": "me"}}, "auto": True})
        self.assertEqual({"by": "me", "auto": True}, metadata["provenance"])

    def test_a_body_that_is_not_text_is_refused_naming_the_field(self):
        import tempfile

        for body in (5, ["x"], {"a": 1}):
            with self.subTest(body=body):
                with tempfile.TemporaryDirectory() as root:
                    with self.assertRaises(session_flow.InvalidRequestError) as raised:
                        records.capture(request(work_root=root, input={"scope": "do it", "body": body}))
                    self.assertEqual("body", raised.exception.detail["field"])
                    self.assertEqual([], [p for p in Path(root).rglob("*") if p.is_file()])


def captured(root: str) -> Path:
    result = records.capture(request(work_root=root, input={"scope": "do it", "body": "kept body"}))
    return Path(result["path"])


class ReviseTextTest(unittest.TestCase):
    def test_scope_and_body_that_are_not_text_are_refused_and_the_record_is_unchanged(self):
        import tempfile

        for field, value in (("scope", 5), ("body", ["x"])):
            with self.subTest(field=field):
                with tempfile.TemporaryDirectory() as root:
                    path = captured(root)
                    before = path.read_bytes()
                    payload = {"expect_revision": 1, field: value}
                    with self.assertRaises(session_flow.InvalidRequestError) as raised:
                        records.revise(request(work_root=root, input=payload))
                    self.assertEqual(field, raised.exception.detail["field"])
                    self.assertEqual(before, path.read_bytes())

    def test_a_null_body_keeps_the_body(self):
        import tempfile

        with tempfile.TemporaryDirectory() as root:
            path = captured(root)
            records.revise(request(work_root=root, command="revise", input={"expect_revision": 1, "body": None}))
            self.assertEqual("kept body", records.read_record(path)["body"])


class StoredListAppendTest(unittest.TestCase):
    def test_a_stored_corrections_that_is_not_a_list_is_kept_as_one_entry(self):
        for stored in ("abc", {"a": 1}):
            with self.subTest(stored=stored):
                correction = {"reason": "fix"}
                metadata = cast("Any", {"corrections": stored})
                updated = records.apply_revision_edits(
                    record(metadata), {"correction": correction}
                )
                self.assertEqual([stored, correction], updated["metadata"]["corrections"])

    def test_a_stored_scope_checks_that_is_not_a_list_is_kept_as_one_entry(self):
        metadata = cast("Any", {"scope_checks": "x"})
        provenance = cast("Any", {"actor": "a", "authority": "u", "scope": "s", "at": "t"})
        check = records.record_scope_check(metadata, "same-meaning", None, "fp", provenance)
        self.assertEqual(["x", check], metadata["scope_checks"])

    def test_a_stored_evidence_that_is_not_a_list_is_kept_as_one_entry(self):
        stored = cast("Any", {"evidence": "abc"})
        self.assertTrue(records.evidence_appends_only(stored, ["abc", {"criteria": "c"}]))
        records.check_evidence_patch(stored, {"evidence": ["abc", {"criteria": "c"}]})


class SortKeyShapeTest(unittest.TestCase):
    def test_an_unhashable_priority_ranks_as_unknown(self):
        unknown = len(records.PRIORITY_RANK)
        for priority in (["P0"], {"a": 1}, 5, None):
            with self.subTest(priority=priority):
                self.assertEqual(unknown, records.sort_key(record({"priority": priority}))[0])

    def test_a_known_priority_still_ranks(self):
        self.assertEqual(0, records.sort_key(record({"priority": "P0"}))[0])


class EvidenceShapeTest(unittest.TestCase):
    def test_a_stored_evidence_that_is_not_a_list_counts_as_no_entries(self):
        for stored in (5, "abc", {"a": 1}):
            with self.subTest(stored=stored):
                content = record({"evidence": stored})
                self.assertEqual([], records.evidence_status(content))
                self.assertEqual({}, records.latest_applicable_evidence(content))


if __name__ == "__main__":
    unittest.main()
