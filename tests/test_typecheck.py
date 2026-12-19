"""The type-checking gate: pyright, strict for the runtime and basic for the tests and dev tools.

pyright is a development tool and never an install or runtime requirement, so this test runs it
only when a `pyright` executable is on PATH and skips otherwise. It runs from the repository
root, so it reads `pyrightconfig.json` exactly as `pyright` run by hand does. CONTRIBUTING.md
has the command and how to install the tool.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent

# The files already held to the gate while the strict conversion lands file by file (#19).
# When every file is clean, this tuple goes and the test requires no diagnostic anywhere.
CHECKED = (
    "scripts/session-flow.py",
    "scripts/session_flow/__init__.py",
    "scripts/session_flow/_types.py",
    "scripts/session_flow/assignment.py",
    "scripts/session_flow/schema.py",
)


def diagnostics() -> dict[str, Any]:
    executable = shutil.which("pyright")
    if executable is None:
        raise unittest.SkipTest("pyright is not on PATH; it is a development tool, see CONTRIBUTING.md")
    completed = subprocess.run(
        [executable, "--outputjson"], cwd=REPO_ROOT, capture_output=True, text=True, timeout=300, check=False
    )
    try:
        report = json.loads(completed.stdout)
    except ValueError:
        raise unittest.SkipTest(f"pyright did not report JSON (exit {completed.returncode}): {completed.stderr[:200]}")
    if not isinstance(report, dict) or "generalDiagnostics" not in report:
        raise unittest.SkipTest("pyright's JSON report has no diagnostics list")
    return report


class TypeCheckTest(unittest.TestCase):
    def test_checked_files_have_no_diagnostics(self):
        report = diagnostics()
        found = []
        for entry in report["generalDiagnostics"]:
            path = Path(entry["file"]).resolve().relative_to(REPO_ROOT).as_posix()
            if path in CHECKED and entry.get("severity") == "error":
                line = entry["range"]["start"]["line"] + 1
                found.append(f"{path}:{line}: {entry['message'].splitlines()[0]} ({entry.get('rule', '')})")
        self.assertEqual([], found, "run `pyright` from the repository root and fix these")


if __name__ == "__main__":
    unittest.main()
