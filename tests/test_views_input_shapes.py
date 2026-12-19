"""Views and import survive record and payload values of the wrong type.

`revise` accepts any value for the display fields of a record (`title`, `priority`,
`annotations`, `links`, `notes`), and `import` reads a free-form `--input`. Each case here used
to end in an internal error, which left the generated views unrenderable. A wrong value now takes
the default a missing field takes, and a malformed import payload is refused by name.
"""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

SCRIPTS_ROOT = Path(__file__).resolve().parent.parent / "scripts"
NAMESPACE = "8c3a1f6e-2d47-4b19-9a05-7e6b1c4d2f80"

if str(SCRIPTS_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT))

from session_flow import InvalidRequestError  # noqa: E402
from session_flow import records, views  # noqa: E402


def request_for(project_root: Any, payload: Any = None) -> Any:
    project_root = Path(project_root)
    return {
        "protocol": 1,
        "command": "import",
        "project_root": str(project_root),
        "work_root": str(project_root / "work"),
        "sequence_path": str(project_root / "SEQUENCE.md"),
        "namespace": NAMESPACE,
        "seq": None,
        "task": None,
        "input": payload,
        "config": {},
    }


def write_item(request, **fields):
    metadata = {
        "format": records.RECORD_FORMAT_VERSION,
        "namespace": NAMESPACE,
        "seq": "SEQ-001",
        "revision": 1,
        "title": "Item",
        "lifecycle": "captured",
        "priority": "P2",
        "order": 1,
    }
    metadata.update(fields)
    path = Path(request["work_root"]) / "seq-001" / records.INTENT_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(records.render_record(metadata, "Scope."), encoding="utf-8")


class ImportPayloadShapes(unittest.TestCase):
    def setUp(self):
        self.project_root = Path(tempfile.mkdtemp(prefix="session-flow-shapes-"))
        self.addCleanup(shutil.rmtree, self.project_root, True)

    def test_a_payload_that_is_not_an_object_is_refused_by_name(self):
        for payload in ([1], "text", 5):
            with self.subTest(payload=payload):
                with self.assertRaises(InvalidRequestError):
                    views.import_sequence(request_for(self.project_root, payload))

    def test_a_source_that_is_not_a_path_is_refused_by_name(self):
        for source in (5, ["a.md"], {"path": "a.md"}):
            with self.subTest(source=source):
                with self.assertRaises(InvalidRequestError):
                    views.import_sequence(request_for(self.project_root, {"source": source}))


class DisplayFieldShapes(unittest.TestCase):
    def setUp(self):
        self.project_root = Path(tempfile.mkdtemp(prefix="session-flow-shapes-"))
        self.addCleanup(shutil.rmtree, self.project_root, True)
        self.request = request_for(self.project_root)

    def test_a_wrong_type_takes_the_default_of_a_missing_field(self):
        fields = views.view_fields(
            {
                "title": ["x"],
                "priority": ["P1"],
                "annotations": 5,
                "links": 5,
                "notes": 5,
            },
            "SEQ-001",
        )
        self.assertEqual(fields["title"], "")
        self.assertEqual(fields["priority"], records.DEFAULT_PRIORITY)
        self.assertEqual(fields["annotations"], [])
        self.assertEqual(fields["links"], {})
        self.assertEqual(fields["notes"], [])

    def test_entries_that_are_not_text_are_dropped_and_the_rest_kept(self):
        fields = views.view_fields(
            {"annotations": ["https://example.invalid/1", 1], "links": {"breakdown": 5, "anchor": "a"}, "notes": [1, "<!-- n -->"]},
            "SEQ-001",
        )
        self.assertEqual(fields["annotations"], ["https://example.invalid/1"])
        self.assertEqual(fields["links"], {"anchor": "a"})
        self.assertEqual(fields["notes"], ["<!-- n -->"])

    def test_a_priority_that_is_not_text_still_orders_the_candidate(self):
        item: Any = {**views.view_fields({"priority": ["P1"]}, "SEQ-001")}
        self.assertEqual(
            views.candidate_order(item),
            (records.PRIORITY_RANK[records.DEFAULT_PRIORITY], 0, records.DEFAULT_ORDER, "SEQ-001"),
        )

    def test_render_and_select_survive_a_bad_record(self):
        for field, value in (
            ("title", ["x"]),
            ("title", 5),
            ("annotations", 5),
            ("annotations", [1]),
            ("links", 5),
            ("links", "ab"),
            ("links", {"breakdown": 5}),
            ("notes", 5),
            ("notes", [1]),
            ("priority", ["P1"]),
        ):
            with self.subTest(field=field, value=value):
                write_item(self.request, **{field: value})
                views.render(self.request)
                self.assertEqual(views.select(self.request)["eligible"], 0)
                self.assertTrue(Path(self.request["sequence_path"]).read_text(encoding="utf-8").startswith("# Task Sequence"))


if __name__ == "__main__":
    unittest.main()
