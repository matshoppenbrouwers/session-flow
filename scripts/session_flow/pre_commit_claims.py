#!/usr/bin/env python3
"""Sample Git pre-commit hook: warn, or block, when staged files fall inside another actor's live claim.

Never installed automatically. To use it in one checkout, write `.git/hooks/pre-commit` (or the
file under `core.hooksPath`) as an executable script such as:

    #!/bin/sh
    exec python3 /abs/path/to/scripts/session_flow/pre_commit_claims.py \\
        --project-root /abs/path/to/runtime/project

It asks the runtime's read-only `claims` command, so the overlap rule keeps one implementation;
it does not import the runtime package.

- Actor: `SESSION_FLOW_ACTOR` names the committing session's claim actor. Unset, every live claim
  counts as another actor's, and the message says so.
- Mode: warns (exit 0) by default. `--block` or `SESSION_FLOW_CLAIMS_HOOK=block` makes an overlap
  stop the commit (exit 1). `SESSION_FLOW_ALLOW_CLAIMED=1` overrides one blocked commit back to a
  warning; `git commit --no-verify` skips every hook.
- It blocks only on a confirmed overlap: when the runtime cannot answer, it warns and lets the
  commit through.

Limits: it covers only commits from a checkout with the hook installed; the actor is
self-declared; and shared files that sit outside every `allowed_paths` are never fenced.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, cast

ENTRYPOINT = Path(__file__).resolve().parent.parent / "session-flow.py"
ACTOR_VARIABLE = "SESSION_FLOW_ACTOR"
MODE_VARIABLE = "SESSION_FLOW_CLAIMS_HOOK"
OVERRIDE_VARIABLE = "SESSION_FLOW_ALLOW_CLAIMED"
HOOK_GIT_VARIABLES = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_PREFIX")
PREFIX = "session-flow pre-commit: "


def say(message: str) -> None:
    sys.stderr.write(PREFIX + message + "\n")


def git(arguments: list[str]) -> subprocess.CompletedProcess[str]:
    """Git in this commit's repository, with the hook's own environment so it reads this index."""
    return subprocess.run(["git"] + arguments, capture_output=True, text=True, check=False)


def staged_paths() -> list[str] | None:
    completed = git(["diff", "--cached", "--name-only", "-z", "--no-renames"])
    if completed.returncode != 0:
        return None
    return [path for path in completed.stdout.split("\0") if path]


def runtime_environment() -> dict[str, str]:
    """The runtime runs its own Git against the work root, so the hook's Git variables are dropped."""
    return {key: value for key, value in os.environ.items() if key not in HOOK_GIT_VARIABLES}


def ask_runtime(project_root: str, document: dict[str, Any]) -> dict[str, Any] | str:
    """The `claims` answer as a dict, or a string naming why there is none."""
    if not ENTRYPOINT.is_file():
        return "the runtime entrypoint %s is missing" % ENTRYPOINT
    handle, path = tempfile.mkstemp(prefix="session-flow-claims-", suffix=".json")
    try:
        with os.fdopen(handle, "w") as payload:
            json.dump(document, payload)
        command = [sys.executable, str(ENTRYPOINT), "claims", "--project-root", project_root, "--input", path]
        completed = subprocess.run(
            command, capture_output=True, text=True, check=False, env=runtime_environment()
        )
    finally:
        os.unlink(path)
    try:
        answer: Any = json.loads(completed.stdout)
    except ValueError:
        return "the runtime did not answer in JSON (%s)" % (completed.stderr.strip() or "no diagnostic")
    if not isinstance(answer, dict) or not cast("dict[str, Any]", answer).get("ok"):
        error: Any = cast("dict[str, Any]", answer).get("error", {}) if isinstance(answer, dict) else {}
        message: Any = (
            cast("dict[str, Any]", error).get("message", "unknown error") if isinstance(error, dict) else "unknown error"
        )
        return "the runtime refused the check: %s" % message
    result: dict[str, Any] = cast("dict[str, Any]", answer)["result"]
    return result


def parse_arguments(arguments: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Check staged files against other actors' live claims.")
    parser.add_argument("--project-root", required=True, help="the canonical runtime project root")
    parser.add_argument("--block", action="store_true", help="stop the commit on an overlap")
    return parser.parse_args(arguments)


def main(arguments: list[str] | None = None) -> int:
    args = parse_arguments(sys.argv[1:] if arguments is None else arguments)
    paths = staged_paths()
    if paths is None:
        say("could not list the staged files; the claims check did not run")
        return 0
    if not paths:
        return 0
    toplevel = git(["rev-parse", "--show-toplevel"]).stdout.strip()
    actor = os.environ.get(ACTOR_VARIABLE) or None
    document: dict[str, Any] = {"actor": actor, "paths": paths}
    if toplevel:
        document["root"] = toplevel
    answer = ask_runtime(os.path.abspath(args.project_root), document)
    if not isinstance(answer, dict):
        say("the claims check did not run, so the commit goes ahead: " + answer)
        return 0
    found: list[dict[str, Any]] = answer.get("conflicts") or []
    if not found:
        return 0
    blocking = args.block or os.environ.get(MODE_VARIABLE) == "block"
    overridden = blocking and os.environ.get(OVERRIDE_VARIABLE) == "1"
    say("staged files fall inside another actor's live claim:")
    for conflict in found:
        sys.stderr.write("  %s: %s, claimed by %s\n" % (conflict["path"], conflict["record"], conflict["holder"]))
    if actor is None:
        say("%s is unset, so your own claims were counted too; set it to your claim actor" % ACTOR_VARIABLE)
    if overridden:
        say("%s=1 overrides the block for this commit" % OVERRIDE_VARIABLE)
        return 0
    if blocking:
        say("commit stopped; wait for that claim's result, or set %s=1 to commit anyway" % OVERRIDE_VARIABLE)
        return 1
    say("warning only; set %s=block or pass --block to stop such commits" % MODE_VARIABLE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
