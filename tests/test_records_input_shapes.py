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

    def test_a_body_that_is_not_text_is_ignored_like_revise_does(self):
        import tempfile

        for body in (5, ["x"], {"a": 1}):
            with self.subTest(body=body):
                with tempfile.TemporaryDirectory() as root:
                    result = records.capture(
                        request(work_root=root, input={"scope": "do it", "body": body})
                    )
                    written = records.read_record(Path(result["path"]))
                    self.assertEqual("", written["body"])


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
