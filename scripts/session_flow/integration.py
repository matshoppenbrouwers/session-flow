"""Read-only proof that a tested commit landed in a target branch: the `integrated` command.

`git-workflow.md` makes the integrated canonical result the completion reference after a squash
or rebase, where reachability of the source head is no valid test. This module answers the
question with a ladder of Git checks, cheapest first, and reports the first that matches:

1. `same-commit`        the revision is the target.
2. `ancestor`           the revision is an ancestor of the target.
3. `no-added-changes`   the revision adds nothing to its merge base with the target.
4. `trees-match`        the revision's tree is the target's tree.
5. `merge-adds-nothing` merging the revision into the target leaves the target's tree
                        (`git merge-tree --write-tree`, git 2.38 or newer; skipped before).
6. `squash-patch-id`    the revision's whole diff from the merge base has the patch-id of one
                        target commit since the merge base. The walk is capped; past the cap
                        the answer is unknown, never false.

The idea of the ladder comes from worktrunk (MIT OR Apache-2.0); no code is taken from it.

Nothing here fetches, writes a ref, the index or the configuration, or runs a shell. The one
Git command that writes objects, `merge-tree --write-tree`, writes them into a temporary object
directory that is removed afterwards, so the source repository is left byte-for-byte unchanged.
Caller-supplied revisions are checked against a pattern that cannot start with `-` and are
resolved once to full SHAs; every later Git call sees only those SHAs.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from . import InvalidRequestError, records, store
from . import assignment as assignments

if TYPE_CHECKING:
    from session_flow._types import JSONObject, JSONValue, Record, Request, ResultObject

GIT_TIMEOUT = 120
PATCH_ID_WALK_CAP = 500
MERGE_TREE_MINIMUM = (2, 38, 0)
DIFF_OPTIONS = ("--no-ext-diff", "--no-textconv", "--no-color")
REDIRECTING_ENVIRONMENT = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_NAMESPACE",
)
VERSION_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")
INTEGRATED_KEYS = frozenset({"repository", "revision", "target"})

SAME_COMMIT = "same-commit"
ANCESTOR = "ancestor"
NO_ADDED_CHANGES = "no-added-changes"
TREES_MATCH = "trees-match"
MERGE_ADDS_NOTHING = "merge-adds-nothing"
SQUASH_PATCH_ID = "squash-patch-id"
LADDER = (SAME_COMMIT, ANCESTOR, NO_ADDED_CHANGES, TREES_MATCH, MERGE_ADDS_NOTHING, SQUASH_PATCH_ID)

MATCHED = "matched"
NOT_MATCHED = "not-matched"
SKIPPED = "skipped"
UNKNOWN = "unknown"
ERROR = "error"


def git_environment(extra: dict[str, str] | None = None) -> dict[str, str]:
    """The inherited environment, without anything that would point Git at another repository.

    `GIT_OPTIONAL_LOCKS=0` keeps `git status` from refreshing and rewriting the index.
    """
    environment = {key: value for key, value in os.environ.items() if key not in REDIRECTING_ENVIRONMENT}
    environment.update({"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"})
    environment.update(extra or {})
    return environment


def run_source_git(
    repository: Path | str,
    arguments: list[str],
    *,
    input_text: str | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run one read-only Git command in a source repository, never through a shell."""
    command = ["git", "-C", str(repository), "-c", "core.fsmonitor=false", *arguments]
    try:
        return subprocess.run(
            command,
            input=input_text,
            capture_output=True,
            text=True,
            check=False,
            timeout=GIT_TIMEOUT,
            env=git_environment(env),
        )
    except FileNotFoundError as missing:
        raise InvalidRequestError("git is not installed or not on PATH; the source checks need it") from missing
    except subprocess.TimeoutExpired as slow:
        raise InvalidRequestError(
            f"git {' '.join(arguments[:2])} did not answer within {GIT_TIMEOUT} s in {repository}",
            repository=str(repository),
        ) from slow


def first_line(text: str) -> str:
    lines = text.strip().splitlines()
    return lines[0] if lines else ""


def git_value(repository: Path | str, arguments: list[str]) -> str | None:
    completed = run_source_git(repository, arguments)
    return completed.stdout.strip() if completed.returncode == 0 else None


def git_version() -> tuple[int, int, int]:
    """The installed Git version; `2.39.3 (Apple Git-146)` and `2.43.0.windows.1` parse too."""
    completed = run_source_git(".", ["version"])
    match = VERSION_RE.search(completed.stdout)
    if completed.returncode != 0 or match is None:
        raise InvalidRequestError(f"cannot read the git version from {completed.stdout.strip()!r}")
    return (int(match.group(1)), int(match.group(2)), int(match.group(3) or 0))


def version_text(version: tuple[int, int, int]) -> str:
    return ".".join(str(part) for part in version)


def require_repository(repository: Path | str) -> Path:
    path = Path(repository)
    if not path.is_dir():
        raise InvalidRequestError(f"no directory at {path}; name an existing checkout", repository=str(path))
    if git_value(path, ["rev-parse", "--git-dir"]) is None:
        raise InvalidRequestError(f"{path} is not a Git repository or checkout", repository=str(path))
    return path


def resolve_commit(repository: Path, revision: object, role: str) -> str:
    """Resolve a caller-supplied revision to a full commit SHA, refusing anything option-like."""
    if not isinstance(revision, str) or not store.REVISION_RE.match(revision):
        raise InvalidRequestError(
            f"`{role}` must be a commit, branch or ref name that does not start with `-`; got {revision!r}",
            field=role,
        )
    resolved = git_value(repository, ["rev-parse", "--verify", "--quiet", revision + "^{commit}"])
    if not resolved:
        raise InvalidRequestError(
            f"`{role}` {revision!r} does not name a commit in {repository}; fetch it first",
            field=role,
            value=revision,
        )
    return resolved


def objects_directory(repository: Path) -> str:
    """The absolute object directory the repository reads, for use as an alternate."""
    located = git_value(repository, ["rev-parse", "--git-path", "objects"])
    if not located:
        raise InvalidRequestError(f"cannot locate the object directory of {repository}")
    path = Path(located)
    return str(path if path.is_absolute() else (repository / path).resolve())


def check(name: str, outcome: str, reason: str, **extra: Any) -> ResultObject:
    return dict({"name": name, "outcome": outcome, "reason": reason}, **extra)


def ancestor_check(repository: Path, revision: str, target: str) -> ResultObject:
    completed = run_source_git(repository, ["merge-base", "--is-ancestor", revision, target])
    if completed.returncode == 0:
        return check(ANCESTOR, MATCHED, "the revision is an ancestor of the target")
    if completed.returncode == 1:
        return check(ANCESTOR, NOT_MATCHED, "the revision is not an ancestor of the target")
    return check(ANCESTOR, ERROR, first_line(completed.stderr) or "git merge-base failed")


def no_added_changes_check(repository: Path, base: str, revision: str) -> ResultObject:
    completed = run_source_git(repository, ["diff", "--quiet", *DIFF_OPTIONS, base, revision])
    if completed.returncode == 0:
        return check(NO_ADDED_CHANGES, MATCHED, "the revision adds no changes to its merge base with the target")
    if completed.returncode == 1:
        return check(NO_ADDED_CHANGES, NOT_MATCHED, "the revision changes files since the merge base")
    return check(NO_ADDED_CHANGES, ERROR, first_line(completed.stderr) or "git diff failed")


def tree_of(repository: Path, commit: str) -> str | None:
    return git_value(repository, ["rev-parse", "--verify", "--quiet", commit + "^{tree}"])


def merge_adds_nothing_check(repository: Path, revision: str, target: str, target_tree: str | None) -> ResultObject:
    """`git merge-tree --write-tree`, with every object it writes kept out of the repository."""
    scratch = tempfile.mkdtemp(prefix="session-flow-merge-tree-")
    try:
        environment = {
            "GIT_OBJECT_DIRECTORY": scratch,
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": objects_directory(repository),
        }
        completed = run_source_git(repository, ["merge-tree", "--write-tree", target, revision], env=environment)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    if completed.returncode == 0:
        if first_line(completed.stdout) == target_tree:
            return check(MERGE_ADDS_NOTHING, MATCHED, "merging the revision into the target leaves the target's tree")
        return check(MERGE_ADDS_NOTHING, NOT_MATCHED, "merging the revision into the target changes its tree")
    if completed.returncode == 1:
        return check(MERGE_ADDS_NOTHING, NOT_MATCHED, "merging the revision into the target conflicts")
    return check(MERGE_ADDS_NOTHING, ERROR, first_line(completed.stderr) or "git merge-tree failed")


def patch_id(repository: Path, patch: str) -> str | None:
    if not patch.strip():
        return None
    completed = run_source_git(repository, ["patch-id", "--stable"], input_text=patch)
    fields = completed.stdout.split()
    return fields[0] if completed.returncode == 0 and fields else None


def squash_patch_id_check(repository: Path, base: str, revision: str, target: str, cap: int) -> ResultObject:
    diff = run_source_git(repository, ["diff", *DIFF_OPTIONS, "--full-index", "--binary", base, revision])
    if diff.returncode != 0:
        return check(SQUASH_PATCH_ID, ERROR, first_line(diff.stderr) or "git diff failed")
    wanted = patch_id(repository, diff.stdout)
    count_text = git_value(repository, ["rev-list", "--count", "--no-merges", f"{base}..{target}"])
    commits = int(count_text) if count_text and count_text.isdigit() else 0
    walk = {"cap": cap, "commits": commits, "walked": min(commits, cap)}
    if wanted is None:
        return check(SQUASH_PATCH_ID, NOT_MATCHED, "the revision has no diff to match", walk=walk)
    if commits:
        log = run_source_git(
            repository,
            ["log", "-p", "--no-merges", *DIFF_OPTIONS, "--full-index", f"--max-count={cap}",
             "--pretty=format:commit %H", f"{base}..{target}"],
        )
        if log.returncode != 0:
            return check(SQUASH_PATCH_ID, ERROR, first_line(log.stderr) or "git log failed", walk=walk)
        ids = run_source_git(repository, ["patch-id", "--stable"], input_text=log.stdout)
        for line in ids.stdout.splitlines():
            fields = line.split()
            if len(fields) == 2 and fields[0] == wanted:
                return check(
                    SQUASH_PATCH_ID, MATCHED, f"target commit {fields[1]} carries the revision's whole diff",
                    walk=walk, commit=fields[1],
                )
    if commits > cap:
        return check(
            SQUASH_PATCH_ID, UNKNOWN,
            f"no match in the newest {cap} of {commits} target commits since the merge base; the rest were not walked",
            walk=walk,
        )
    return check(SQUASH_PATCH_ID, NOT_MATCHED, "no target commit since the merge base carries the revision's diff", walk=walk)


def run_ladder(repository: Path, revision: str, target: str, cap: int, version: tuple[int, int, int]) -> list[ResultObject]:
    """Every check tried, in order, up to and including the first that matched."""
    tried: list[ResultObject] = []

    def done(entry: ResultObject) -> bool:
        tried.append(entry)
        return entry["outcome"] == MATCHED

    if done(check(SAME_COMMIT, MATCHED if revision == target else NOT_MATCHED,
                  "the revision is the target" if revision == target else "the revision is not the target commit")):
        return tried
    if done(ancestor_check(repository, revision, target)):
        return tried
    base = git_value(repository, ["merge-base", target, revision])
    target_tree = tree_of(repository, target)
    if not base:
        done(check(NO_ADDED_CHANGES, NOT_MATCHED, "the revision and the target share no history"))
    elif done(no_added_changes_check(repository, base, revision)):
        return tried
    same_tree = target_tree is not None and tree_of(repository, revision) == target_tree
    if done(check(TREES_MATCH, MATCHED if same_tree else NOT_MATCHED,
                  "the revision's tree is the target's tree" if same_tree else "the trees differ")):
        return tried
    if version < MERGE_TREE_MINIMUM:
        done(check(MERGE_ADDS_NOTHING, SKIPPED,
                   f"git {version_text(version)} has no `merge-tree --write-tree`; it needs "
                   f"{version_text(MERGE_TREE_MINIMUM)} or newer"))
    elif done(merge_adds_nothing_check(repository, revision, target, target_tree)):
        return tried
    if not base:
        done(check(SQUASH_PATCH_ID, NOT_MATCHED, "the revision and the target share no history"))
    else:
        done(squash_patch_id_check(repository, base, revision, target, cap))
    return tried


def ladder_status(tried: list[ResultObject]) -> str:
    if tried and tried[-1]["outcome"] == MATCHED:
        return "integrated"
    if any(entry["outcome"] == UNKNOWN for entry in tried):
        return "unknown"
    return "not-integrated"


def check_integration(
    repository: Path | str, revision: str, target: str, cap: int = PATCH_ID_WALK_CAP
) -> ResultObject:
    """Run the ladder for one revision against one target and describe the answer."""
    path = require_repository(repository)
    resolved_revision = resolve_commit(path, revision, "revision")
    resolved_target = resolve_commit(path, target, "target")
    version = git_version()
    tried = run_ladder(path, resolved_revision, resolved_target, cap, version)
    status = ladder_status(tried)
    answer: ResultObject = {
        "repository": str(path),
        "revision": resolved_revision,
        "revision_ref": revision,
        "target": resolved_target,
        "target_ref": target,
        "status": status,
        "integrated": {"integrated": True, "not-integrated": False}.get(status),
        "matched": tried[-1]["name"] if status == "integrated" else None,
        "checks": [{key: entry[key] for key in ("name", "outcome", "reason")} for entry in tried],
        "skipped": [entry["name"] for entry in tried if entry["outcome"] == SKIPPED],
        "git_version": version_text(version),
    }
    for entry in tried:
        if "walk" in entry:
            answer["walk"] = entry["walk"]
        if entry["outcome"] == MATCHED and "commit" in entry:
            answer["commit"] = entry["commit"]
    return answer


def recorded_revision(metadata: JSONObject) -> str | None:
    result = metadata.get("result")
    evidence = result.get("evidence") if isinstance(result, dict) else None
    revision = evidence.get("revision") if isinstance(evidence, dict) else None
    return revision if isinstance(revision, str) and revision else None


def integrated(request: Request) -> ResultObject:
    """The `integrated` command: explicit values from `--input`, or a task's assignment and result."""
    supplied: JSONValue = request.get("input")
    payload: JSONValue = {} if supplied is None else supplied
    if not isinstance(payload, dict):
        raise InvalidRequestError("the `integrated` payload must be a JSON object")
    records.check_payload_keys(payload, "integrated", INTEGRATED_KEYS)
    values: JSONObject = {key: payload.get(key) for key in INTEGRATED_KEYS}
    sources = {key: "payload" for key in INTEGRATED_KEYS if values[key] is not None}
    if request.get("seq"):
        record: Record = records.read_record(records.resolve_record_path(request))
        records.check_namespace(record["identity"], request.get("namespace"))
        metadata = record["metadata"]
        assigned = assignments.read_assignment(metadata) or {}
        defaults = {
            "repository": (assigned.get("checkout"), "assignment"),
            "target": (assigned.get("target"), "assignment"),
            "revision": (recorded_revision(metadata), "result"),
        }
        for key, (value, source) in defaults.items():
            if values[key] is None and value is not None:
                values[key], sources[key] = value, source
    missing = sorted(key for key in INTEGRATED_KEYS if values[key] is None)
    if missing:
        raise InvalidRequestError(
            f"`integrated` needs {', '.join(missing)}: send them in the --input payload, or name a "
            "task with --seq/--task whose `assignment` and `result.evidence.revision` supply them",
            missing=missing,
        )
    if not isinstance(values["repository"], str) or not os.path.isabs(values["repository"]):
        raise InvalidRequestError("`repository` must be an absolute path to a checkout", field="repository")
    # `check_integration` resolves the revision and the target through `resolve_commit`, which
    # refuses a value that is not a string.
    answer = check_integration(
        values["repository"], cast("str", values["revision"]), cast("str", values["target"])
    )
    answer["sources"] = sources
    return answer
