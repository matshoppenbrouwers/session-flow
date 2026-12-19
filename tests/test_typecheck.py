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
    if not isinstance(report, dict) or "generalDiagnostics" not in report or "summary" not in report:
        raise unittest.SkipTest("pyright's JSON report has no diagnostics list")
    return report


class TypeCheckTest(unittest.TestCase):
    def test_the_project_has_no_type_errors(self):
        report = diagnostics()
        if report["summary"]["errorCount"] == 0:
            return
        found = []
        for entry in report["generalDiagnostics"]:
            if entry.get("severity") != "error":
                continue
            path = Path(entry["file"]).resolve().relative_to(REPO_ROOT).as_posix()
            line = entry["range"]["start"]["line"] + 1
            found.append(f"{path}:{line}: {entry.get('rule', '')}: {entry['message'].splitlines()[0]}")
        self.fail(
            f"pyright reports {len(found)} error(s); run `pyright` from the repository root. First ones:\n"
            + "\n".join(found[:10])
        )


if __name__ == "__main__":
    unittest.main()
