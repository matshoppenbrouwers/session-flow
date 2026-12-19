"""The structured `assignment` a task record carries: where its work happens and who does it.

`revise` is the only command that writes it. A changed assignment keeps the previous one in
`assignment_history`, as the free-text body note did before. Readers such as `integrated`,
`workspaces` and `retire` read the checkout, branch, base and target from here instead of
taking every value as an argument.

The field is ordinary metadata to a runtime that predates it: it is kept on every write, never
validated, and stays outside the scope fingerprint, so a revised assignment never invalidates
acceptance.
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Callable, cast

from . import InvalidRequestError

if TYPE_CHECKING:
    from ._types import Assignment, Identity, JSONObject, JSONValue, Record, ResultObject

ASSIGNMENT_FIELD = "assignment"
HISTORY_FIELD = "assignment_history"
STAMP_FIELD = "assigned_at"
REPLACED_FIELD = "replaced_at"

REQUIRED_FIELDS = ("actor", "repository", "target", "checkout", "branch", "base", "project_root", "work_root", "namespace")
OPTIONAL_FIELDS = ("worker", "prerequisites", "integrated_as", STAMP_FIELD)
PATH_FIELDS = ("checkout", "project_root", "work_root")

SHA_RE = re.compile(r"^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$")
TARGET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@^~-]{0,199}$")
BRANCH_FORBIDDEN_RE = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]")

EXAMPLE: JSONObject = {
    "actor": "agent:A1",
    "worker": "session:worker-1",
    "repository": "git@example.com:org/app.git",
    "target": "origin/main",
    "checkout": "/abs/path/to/worktrees/task-a1",
    "branch": "task-a1",
    "base": "0123456789abcdef0123456789abcdef01234567",
    "project_root": "/abs/path/to/project",
    "work_root": "/abs/path/to/project/_devdocs/work",
    "namespace": "8f14e45f-ceea-467a-9ba4-1e6f2b1c9a70",
    "prerequisites": [],
}


def now_stamp() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def branch_problem(value: object) -> str | None:
    """Why a value is not a short branch name, or None when it is one."""
    if not isinstance(value, str) or not value:
        return "must be a non-empty branch name"
    if value.startswith("refs/"):
        return "must be the short branch name; drop the leading `refs/heads/`"
    if value.startswith(("-", "/")) or value.endswith(("/", ".", ".lock")):
        return "must not start with `-` or `/`, or end with `/`, `.` or `.lock`"
    if ".." in value or "@{" in value or "//" in value or value == "@":
        return "must not contain `..`, `@{` or `//`"
    if BRANCH_FORBIDDEN_RE.search(value):
        return "must not contain whitespace, control characters or any of ~^:?*[\\"
    if any(part.startswith(".") for part in value.split("/")):
        return "must not have a path component starting with `.`"
    return None


def text_problem(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return "must be a non-empty string"
    return None


def require(problem: str | None, key: str) -> None:
    if problem is not None:
        raise InvalidRequestError(f"`assignment.{key}` {problem}", field=key)


def normalized_path(value: object, key: str) -> str:
    require(text_problem(value), key)
    text = str(value)
    if not os.path.isabs(text):
        raise InvalidRequestError(
            f"`assignment.{key}` must be an absolute path; {text!r} is relative", field=key, value=text
        )
    return os.path.normpath(text)


def full_sha(value: object, key: str) -> str:
    if not isinstance(value, str) or not SHA_RE.match(value):
        raise InvalidRequestError(
            f"`assignment.{key}` must be a full commit SHA (40 or 64 hex digits), not a branch "
            "name or an abbreviation",
            field=key,
        )
    return value.lower()


def string_list(value: JSONValue, key: str) -> list[JSONValue]:
    if not isinstance(value, list):
        raise InvalidRequestError(f"`assignment.{key}` must be a list", field=key)
    return list(value)


def validate(value: JSONValue, metadata: JSONObject) -> JSONObject:
    """Return the normalized assignment, or raise `invalid-request` naming the first problem.

    `metadata` is the record the assignment is written to: its namespace must match, and a
    claim on it must be held by the assignment's actor.
    """
    if not isinstance(value, dict):
        raise InvalidRequestError("`assignment` must be an object; see `schema revise` for its fields")
    unknown = sorted(set(value) - set(REQUIRED_FIELDS) - set(OPTIONAL_FIELDS))
    if unknown:
        raise InvalidRequestError(
            f"`assignment` does not take {', '.join(unknown)}; keep other notes in the record body",
            unknown=unknown,
        )
    missing = [key for key in REQUIRED_FIELDS if key not in value]
    if missing:
        raise InvalidRequestError(f"`assignment` needs {', '.join(missing)}", missing=missing)
    result: JSONObject = {}
    for key in ("actor", "repository"):
        require(text_problem(value[key]), key)
        result[key] = value[key]
    if str(value["repository"]).startswith("-"):
        raise InvalidRequestError("`assignment.repository` must not start with `-`", field="repository")
    if not isinstance(value["target"], str) or not TARGET_RE.match(value["target"]):
        raise InvalidRequestError(
            "`assignment.target` must name the branch the work integrates into, such as "
            "`origin/main`, and must not start with `-`",
            field="target",
        )
    result["target"] = value["target"]
    for key in PATH_FIELDS:
        result[key] = normalized_path(value[key], key)
    require(branch_problem(value["branch"]), "branch")
    result["branch"] = value["branch"]
    result["base"] = full_sha(value["base"], "base")
    namespace = value["namespace"]
    stored = metadata.get("namespace")
    if not isinstance(namespace, str) or not isinstance(stored, str) or namespace.lower() != stored.lower():
        raise InvalidRequestError(
            f"`assignment.namespace` must be the record's own namespace {stored}; resolve the "
            "work root again and correct the assignment",
            field="namespace",
            expected=stored,
        )
    result["namespace"] = namespace.lower()
    if "worker" in value:
        require(text_problem(value["worker"]), "worker")
        result["worker"] = value["worker"]
    if "prerequisites" in value:
        branches = string_list(value["prerequisites"], "prerequisites")
        for branch in branches:
            require(branch_problem(branch), "prerequisites")
        result["prerequisites"] = branches
    if "integrated_as" in value:
        result["integrated_as"] = [full_sha(sha, "integrated_as") for sha in string_list(value["integrated_as"], "integrated_as")]
    if STAMP_FIELD in value:
        require(text_problem(value[STAMP_FIELD]), STAMP_FIELD)
        result[STAMP_FIELD] = value[STAMP_FIELD]
    claim = metadata.get("claim")
    if isinstance(claim, dict) and claim.get("actor") != result["actor"]:
        raise InvalidRequestError(
            f"`assignment.actor` is {result['actor']} but the record is claimed by "
            f"{claim.get('actor')}; name the claim holder, or reassign the claim first",
            actor=result["actor"],
            holder=claim.get("actor"),
        )
    return result


def without_stamp(value: JSONObject) -> JSONObject:
    return {key: item for key, item in value.items() if key != STAMP_FIELD}


def revised_metadata(current: JSONObject, edits: JSONObject, metadata: JSONObject) -> None:
    """Apply a `revise` edit of `assignment` onto `metadata`, keeping the replaced one as history.

    `current` is the stored metadata and `edits` the requested patch. An edit equal to the stored
    value after normalization, ignoring an omitted `assigned_at`, changes nothing.
    """
    if ASSIGNMENT_FIELD not in edits:
        return
    stored = current.get(ASSIGNMENT_FIELD)
    sent = edits[ASSIGNMENT_FIELD]
    if sent is None:
        if stored is None:
            metadata.pop(ASSIGNMENT_FIELD, None)
            return
        replaced = None
    else:
        replaced = validate(sent, metadata)
        if isinstance(stored, dict):
            same = replaced == stored if STAMP_FIELD in replaced else replaced == without_stamp(stored)
            if same:
                metadata[ASSIGNMENT_FIELD] = stored
                return
        replaced.setdefault(STAMP_FIELD, now_stamp())
    if stored is not None:
        kept = current.get(HISTORY_FIELD) or []
        # A history that is not a list (only a hand edit writes one) is kept as one entry.
        history: list[JSONValue] = list(kept) if isinstance(kept, list) else [kept]
        entry: JSONObject = dict(stored) if isinstance(stored, dict) else {"value": stored}
        entry[REPLACED_FIELD] = now_stamp()
        metadata[HISTORY_FIELD] = history + [entry]
    if replaced is None:
        metadata.pop(ASSIGNMENT_FIELD, None)
    else:
        metadata[ASSIGNMENT_FIELD] = replaced


def check_transition_patch(current: JSONObject, patch: JSONObject) -> None:
    """`transition` never writes an assignment: only `revise` validates it and keeps its history."""
    if ASSIGNMENT_FIELD in patch and patch[ASSIGNMENT_FIELD] != current.get(ASSIGNMENT_FIELD):
        raise InvalidRequestError(
            "`assignment` is written through `revise`, which validates it and keeps the previous "
            "one as history; send it in a `revise` metadata edit instead"
        )


def assignment_problems(metadata: JSONObject) -> list[str]:
    """Why a stored assignment would be refused today, or [] when it is valid or absent."""
    stored = metadata.get(ASSIGNMENT_FIELD)
    if stored is None:
        return []
    try:
        validate(stored, metadata)
    except InvalidRequestError as problem:
        return [str(problem)]
    return []


def read_assignment(metadata: JSONObject) -> Assignment | None:
    """The stored assignment when it is valid, else None."""
    stored = metadata.get(ASSIGNMENT_FIELD)
    if not isinstance(stored, dict) or assignment_problems(metadata):
        return None
    # `validate` accepted it just now, so every field has the type `Assignment` names.
    return cast("Assignment", dict(stored))


def same_path(one: str, other: str) -> bool:
    """Two checkout paths name one directory: compared after resolving symbolic links."""
    return os.path.realpath(one) == os.path.realpath(other)


def assignment_report(
    record_paths: list[Path],
    read_record: Callable[[Path], Record],
    record_name: Callable[[Identity], str],
) -> ResultObject:
    """doctor's view of assignments: structured, note-only (unstructured), and invalid ones."""
    structured: list[str] = []
    unstructured: list[str] = []
    invalid: list[ResultObject] = []
    for path in record_paths:
        try:
            record = read_record(path)
        except Exception:  # doctor reports; an unreadable record is reported elsewhere
            continue
        metadata = record["metadata"]
        name = record_name(record["identity"])
        if metadata.get(ASSIGNMENT_FIELD) is not None:
            problems = assignment_problems(metadata)
            if problems:
                invalid.append({"record": name, "problems": problems})
            else:
                structured.append(name)
        elif record["identity"].get("task") and (metadata.get("claim") is not None or metadata.get("result") is not None):
            unstructured.append(name)
    report: ResultObject = {
        "assignments": {"structured": structured, "unstructured": unstructured, "invalid": invalid}
    }
    if invalid:
        report["limitations"] = [
            f"{len(invalid)} record(s) carry an assignment this runtime would refuse "
            f"({', '.join(str(entry['record']) for entry in invalid)}); correct each through `revise`"
        ]
    return report
