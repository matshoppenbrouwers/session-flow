"""The read commands must not load the write path of the runtime.

Every call starts a fresh interpreter, so what a command imports is paid on every call. These
tests run each read command in its own interpreter and assert only on this package's modules,
whose import graph the runtime controls; the standard library's differs between Python versions.
"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ENTRYPOINT = Path(__file__).resolve().parents[1] / "scripts" / "session-flow.py"

PROBE = """
import contextlib, importlib.util, io, json, sys
spec = importlib.util.spec_from_file_location("session_flow_cli", sys.argv[1])
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)
with contextlib.redirect_stdout(io.StringIO()):
    code = cli.main(sys.argv[2:])
print(json.dumps({"code": code, "modules": sorted(m for m in sys.modules if m.split(".")[0] == "session_flow")}))
"""


class ImportFootprintTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.directory.cleanup)
        cls.project = cls.directory.name
        cls.run_cli("bind-namespace")
        payload = Path(cls.project) / "capture.json"
        payload.write_text(
            json.dumps({"changes": [{"new": True, "scope": "Scope.", "metadata": {"title": "Item"}}]}),
            encoding="utf-8",
        )
        cls.run_cli("transition", "--input", str(payload))

    @classmethod
    def run_cli(cls, *arguments):
        completed = subprocess.run(
            [sys.executable, "-B", str(ENTRYPOINT), "--project-root", cls.project, *arguments],
            capture_output=True,
            text=True,
        )
        if completed.returncode != 0:
            raise AssertionError(f"{arguments} failed: {completed.stdout}{completed.stderr}")
        return completed

    def loaded_modules(self, *arguments):
        completed = subprocess.run(
            [sys.executable, "-B", "-c", PROBE, str(ENTRYPOINT), *arguments, "--project-root", self.project],
            capture_output=True,
            text=True,
        )
        self.assertEqual(0, completed.returncode, completed.stderr)
        report = json.loads(completed.stdout.strip().splitlines()[-1])
        self.assertEqual(0, report["code"], f"{arguments} did not succeed")
        return set(report["modules"])

    def test_schema_describes_payloads_without_loading_the_write_path(self):
        loaded = self.loaded_modules("schema", "capture")
        self.assertNotIn("session_flow.store", loaded)

    def test_select_reads_without_loading_the_write_path(self):
        loaded = self.loaded_modules("select")
        for module in ("store", "policy", "allocation"):
            with self.subTest(module=module):
                self.assertNotIn(f"session_flow.{module}", loaded)

    def test_show_reads_one_record_without_loading_the_write_path(self):
        loaded = self.loaded_modules("show", "--seq", "SEQ-001")
        self.assertNotIn("session_flow.store", loaded)


if __name__ == "__main__":
    unittest.main()
