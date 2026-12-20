"""Which source workspaces exist and who holds them (`workspaces`), and whether one may go (`retire`).

Both commands are read-only. `workspaces` joins `git worktree list --porcelain` for each assigned
repository with the records whose `assignment` names a checkout, their live claims and their
recorded results. `retire` is a dry run: it reports one verdict per gate and the exact commands an
authorised holder would run, and never removes a worktree or a branch itself. Branch deletion is
reported as compare-and-swap, `git update-ref -d refs/heads/<branch> <recorded-sha>`, so a branch
that moved after the report is kept.

The status columns follow worktrunk's `wt list` and the gates its `remove` (MIT OR Apache-2.0);
only the ideas are used, no code.
"""

from __future__ import annotations

import os
import shlex
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from . import InvalidRequestError, claims, records, store
from . import assignment as assignments
from .integration import check_integration, first_line, git_value, recorded_revision, run_source_git

if TYPE_CHECKING:
    from typing import TypedDict

    from session_flow._types import Assignment, Identity, JSONObject, Request, ResultObject

    class AssignedRecord(TypedDict):
        """A record with a valid assignment, as `assigned_records` joins it."""

        record: str
        identity: Identity
        metadata: JSONObject
        assignment: Assignment
        claim: JSONObject | None

WORKSPACES_KEYS = frozenset({"repositories", "target"})
RETIRE_KEYS = frozenset({"checkout", "target", "actor", "dry_run"})
EXECUTING_KEYS = ("execute", "apply", "force", "remove", "delete")
IN_PROGRESS = {
    "MERGE_HEAD": "a merge",
    "rebase-merge": "a rebase",
    "rebase-apply": "a rebase or am",
    "CHERRY_PICK_HEAD": "a cherry-pick",
    "REVERT_HEAD": "a revert",
}
NO_AUTHORITY = (
    "This report grants no authority. The runtime never removes a workspace or a branch; cleanup "
    "needs its own applicable authority, and the holder runs the commands under it."
)
NOT_NEEDED_MATCHES = ("same-commit", "ancestor")

PASS = "pass"
REFUSE = "refuse"
UNKNOWN = "unknown"


# Reading the work root


payload_of = records.optional_payload


def assigned_records(work_root: Path) -> list[AssignedRecord]:
    """Every record carrying a valid assignment, with its name, metadata and live claim."""
    found: list[AssignedRecord] = []
    for path in store.stored_record_paths(work_root):
        record = records.read_record(path)
        assigned = assignments.read_assignment(record["metadata"])
        if assigned is None:
            continue
        found.append(
            {
                "record": records.record_name(record["identity"]),
                "identity": record["identity"],
                "metadata": record["metadata"],
                "assignment": assigned,
                "claim": store.live_claim(record),
            }
        )
    return found


def unstructured_records(work_root: Path) -> list[str]:
    report = assignments.assignment_report(store.stored_record_paths(work_root), records.read_record, records.record_name)
    return list(report["assignments"]["unstructured"])


def naming(entries: list[AssignedRecord], checkout: str) -> list[AssignedRecord]:
    """The records whose assignment names one checkout."""
    return [entry for entry in entries if assignments.same_path(entry["assignment"]["checkout"], checkout)]


def chosen(entries: list[AssignedRecord]) -> tuple[AssignedRecord | None, list[str]]:
    """The record a checkout belongs to: the one with a live claim, else the latest assignment."""
    if not entries:
        return None, []
    live = [entry for entry in entries if entry["claim"] is not None]
    pool = live or sorted(entries, key=lambda entry: str(entry["assignment"].get("assigned_at", "")), reverse=True)
    first = pool[0]
    return first, [entry["record"] for entry in entries if entry is not first]


# Reading Git


def parse_worktrees(text: str) -> list[ResultObject]:
    """`git worktree list --porcelain` as one dict per worktree; the first is the primary."""
    worktrees: list[ResultObject] = []
    current: ResultObject | None = None
    for line in text.splitlines():
        if not line:
            current = None
            continue
        key, _, value = line.partition(" ")
        if key == "worktree":
            current = {"path": value, "head": None, "branch": None, "bare": False, "detached": False,
                       "locked": False, "prunable": False}
            worktrees.append(current)
        elif current is None:
            continue
        elif key == "HEAD":
            current["head"] = value
        elif key == "branch":
            current["branch"] = value[len("refs/heads/"):] if value.startswith("refs/heads/") else value
        elif key in ("bare", "detached"):
            current[key] = True
        elif key in ("locked", "prunable"):
            current[key] = value or True
    for index, worktree in enumerate(worktrees):
        worktree["primary"] = index == 0
    return worktrees


def list_worktrees(repository: str) -> list[ResultObject]:
    completed = run_source_git(repository, ["worktree", "list", "--porcelain"])
    if completed.returncode != 0:
        raise InvalidRequestError(
            f"cannot list the worktrees of {repository}: {first_line(completed.stderr)}", repository=repository
        )
    return parse_worktrees(completed.stdout)


def common_dir(path: str) -> str | None:
    """The repository a checkout belongs to, as the real path of its common Git directory."""
    if not os.path.isdir(path):
        return None
    located = git_value(path, ["rev-parse", "--git-common-dir"])
    if not located:
        return None
    candidate = Path(located)
    return os.path.realpath(candidate if candidate.is_absolute() else Path(path) / candidate)


def status_entries(checkout: str) -> list[str] | None:
    """Staged, unstaged and untracked entries; ignored files are not counted. None when unreadable."""
    completed = run_source_git(checkout, ["status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=none"])
    if completed.returncode != 0:
        return None
    return [entry for entry in completed.stdout.split("\0") if entry]


def operations_in_progress(checkout: str) -> list[str]:
    found: list[str] = []
    for name, description in IN_PROGRESS.items():
        located = git_value(checkout, ["rev-parse", "--git-path", name])
        if not located:
            continue
        path = Path(located)
        if (path if path.is_absolute() else Path(checkout) / path).exists():
            found.append(description)
    return found


def resolve_sha(repository: str, revision: str | None) -> str | None:
    if not revision or not store.REVISION_RE.match(revision):
        return None
    return git_value(repository, ["rev-parse", "--verify", "--quiet", revision + "^{commit}"])


def ahead_behind(repository: str, target: str, head: str) -> tuple[int, int] | None:
    counted = git_value(repository, ["rev-list", "--left-right", "--count", f"{target}...{head}"])
    parts = (counted or "").split()
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        return None
    return int(parts[1]), int(parts[0])


def target_branches(target: str) -> set[str]:
    """The local branches a target may name. `origin/main` names `main`; `release/1.0` is read both
    as that local branch and as branch `1.0` of a remote, because the name alone does not say which."""
    if target.startswith("refs/heads/"):
        return {target[len("refs/heads/"):]}
    if target.startswith("refs/remotes/"):
        return {target[len("refs/remotes/"):].partition("/")[2]}
    return {target, target.partition("/")[2]} - {""}


def inside(path: str, directory: str) -> bool:
    child, parent = os.path.realpath(path), os.path.realpath(directory)
    return child != parent and child.startswith(parent.rstrip(os.sep) + os.sep)


def integration_answer(repository: str, revision: str | None, target: str | None) -> ResultObject | None:
    if not revision or not target:
        return None
    try:
        return check_integration(repository, revision, target)
    except InvalidRequestError as problem:
        return {"status": UNKNOWN, "integrated": None, "matched": None, "error": str(problem)}


# The overview


def describe_worktree(
    worktree: ResultObject, entries: list[AssignedRecord], target_override: str | None, work_root: Path,
    project_root: str,
) -> ResultObject:
    path = worktree["path"]
    record, others = chosen(naming(entries, path))
    assigned = record["assignment"] if record else None
    target = target_override or (assigned["target"] if assigned else None)
    described: ResultObject = dict(worktree)
    described.update({"record": record["record"] if record else None, "other_records": others})
    dirty: bool | None = None
    if not worktree["bare"] and os.path.isdir(path):
        status = status_entries(path)
        dirty = None if status is None else bool(status)
    described["dirty"] = dirty
    target_sha = resolve_sha(path, target) if target and os.path.isdir(path) else None
    described["target"] = {"ref": target, "sha": target_sha}
    counts = ahead_behind(path, target_sha, worktree["head"]) if target_sha and worktree["head"] else None
    described["ahead"], described["behind"] = counts if counts else (None, None)
    claim = record["claim"] if record else None
    described["claim"] = claim
    described["claim_holder"] = claim.get("actor") if isinstance(claim, dict) else None
    revision = recorded_revision(record["metadata"]) if record else None
    described["result_revision"] = revision
    described["head_matches_result"] = None if revision is None else worktree["head"] == revision.lower()
    answer = integration_answer(path, revision, target) if record and os.path.isdir(path) else None
    described["integration"] = (
        {key: answer.get(key) for key in ("status", "matched", "target")} if answer else None
    )
    flags: list[str] = []
    if record is None and not worktree["primary"] and not worktree["bare"]:
        flags.append("unassigned")
    if described["head_matches_result"] is False:
        flags.append("head-moved-after-result")
    if assigned and worktree["branch"] != assigned["branch"]:
        flags.append("branch-mismatch")
    if answer and answer.get("status") == "integrated":
        flags.append("integrated")
    if record is not None and not worktree["primary"]:
        report = evaluate_retirement(record, path, target, None, work_root, project_root, answer, entries)
        if report["verdict"] == "ready":
            flags.append("ready-to-retire")
    described["flags"] = flags
    return described


def workspaces(request: Request) -> ResultObject:
    """The `workspaces` command: every worktree of the assigned repositories, joined with the records."""
    payload = payload_of(request, "workspaces", WORKSPACES_KEYS)
    supplied = payload.get("repositories", [])
    if not isinstance(supplied, list) or any(not isinstance(path, str) or not os.path.isabs(path) for path in supplied):
        raise InvalidRequestError("`repositories` must be a list of absolute paths", field="repositories")
    extra = cast("list[str]", supplied)  # every entry was checked to be an absolute path string
    target_override = payload.get("target")
    if target_override is not None and (not isinstance(target_override, str) or not store.REVISION_RE.match(target_override)):
        raise InvalidRequestError("`target` must be a branch or ref name that does not start with `-`", field="target")
    work_root = store.resolved_work_root(request)
    entries = assigned_records(work_root)
    groups: dict[str, str] = {}
    missing: list[ResultObject] = []
    for entry in entries:
        checkout = entry["assignment"]["checkout"]
        located = common_dir(checkout)
        if located is None:
            missing.append({"record": entry["record"], "checkout": checkout, "flags": ["assignment-without-worktree"]})
        else:
            groups.setdefault(located, checkout)
    for path in extra:
        located = common_dir(path)
        if located is None:
            raise InvalidRequestError(f"{path} is not a Git checkout", repository=path)
        groups.setdefault(located, path)
    repositories: list[ResultObject] = []
    listed_paths: list[str] = []
    for located, path in sorted(groups.items()):
        try:
            worktrees = list_worktrees(path)
        except InvalidRequestError as problem:
            repositories.append({"common_dir": located, "error": str(problem), "worktrees": []})
            continue
        listed_paths.extend(worktree["path"] for worktree in worktrees)
        repositories.append(
            {
                "common_dir": located,
                "worktrees": [
                    describe_worktree(worktree, entries, target_override, work_root, request["project_root"])
                    for worktree in worktrees
                ],
            }
        )
    for entry in entries:
        checkout = entry["assignment"]["checkout"]
        known = any(item["record"] == entry["record"] for item in missing)
        if not known and common_dir(checkout) is not None and not any(
            assignments.same_path(checkout, path) for path in listed_paths
        ):
            missing.append({"record": entry["record"], "checkout": checkout, "flags": ["assignment-without-worktree"]})
    return {
        "work_root": str(work_root),
        "repositories": repositories,
        "missing": missing,
        "unstructured": unstructured_records(work_root),
    }


# Retirement


def gate(name: str, verdict: str, reason: str, **extra: Any) -> ResultObject:
    return dict({"name": name, "verdict": verdict, "reason": reason}, **extra)


def integrated_gate(answer: ResultObject | None, revision: str | None) -> ResultObject:
    if revision is None:
        return gate("integrated", REFUSE, "no passed result records a revision for this workspace")
    if answer is None:
        return gate("integrated", UNKNOWN, "no target to check the recorded revision against")
    if "error" in answer:
        return gate("integrated", UNKNOWN, answer["error"])
    if answer["status"] == "integrated":
        return gate("integrated", PASS, f"the recorded revision is in the target ({answer['matched']})",
                    matched=answer["matched"], target=answer.get("target"))
    if answer["status"] == "unknown":
        return gate("integrated", UNKNOWN, "the integration check could not decide within its walk cap")
    return gate("integrated", REFUSE, "the recorded revision is not in the target", skipped=answer.get("skipped", []))


def unchanged_gate(checkout: str, branch: str | None, revision: str | None) -> ResultObject:
    if revision is None or not assignments.SHA_RE.match(revision):
        return gate("unchanged", REFUSE, "no full commit SHA is recorded as the result revision")
    revision = revision.lower()
    if not os.path.isdir(checkout):
        return gate("unchanged", REFUSE, f"the checkout {checkout} does not exist")
    head = git_value(checkout, ["rev-parse", "--verify", "--quiet", "HEAD"])
    tip = git_value(checkout, ["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"]) if branch else None
    moved: list[str] = []
    if head != revision:
        moved.append(f"the checkout HEAD is {head}")
    if tip != revision:
        moved.append(f"branch {branch} is at {tip}" if tip else f"branch {branch} does not exist")
    if moved:
        return gate("unchanged", REFUSE, f"moved after the recorded result {revision}: " + "; ".join(moved))
    return gate("unchanged", PASS, f"the branch and HEAD still equal the recorded revision {revision}")


def clean_gate(checkout: str) -> ResultObject:
    if not os.path.isdir(checkout):
        return gate("clean", REFUSE, f"the checkout {checkout} does not exist")
    status = status_entries(checkout)
    if status is None:
        return gate("clean", UNKNOWN, "git status could not read the checkout")
    problems: list[str] = []
    untracked = [entry[3:] for entry in status if entry.startswith("??")]
    changed = [entry[3:] for entry in status if not entry.startswith("??")]
    if changed:
        problems.append(f"{len(changed)} staged or unstaged change(s)")
    if untracked:
        problems.append(f"{len(untracked)} untracked file(s)")
    problems.extend(f"{operation} in progress" for operation in operations_in_progress(checkout))
    if problems:
        return gate("clean", REFUSE, "; ".join(problems), changed=changed, untracked=untracked)
    return gate("clean", PASS, "no staged, unstaged or untracked files and no operation in progress")


def protected_gate(
    checkout: str, worktree: ResultObject | None, worktrees: list[ResultObject], target: str | None,
    project_root: str, work_root: Path,
) -> ResultObject:
    if worktree is None:
        return gate("not-protected", REFUSE, f"{checkout} is not a worktree of its repository")
    reasons: list[str] = []
    if worktree["primary"]:
        reasons.append("it is the primary checkout")
    if worktree["bare"]:
        reasons.append("it is a bare repository")
    if worktree["locked"]:
        reasons.append("it is locked" + (f" ({worktree['locked']})" if isinstance(worktree["locked"], str) else ""))
    nested = [other["path"] for other in worktrees if inside(other["path"], checkout)]
    if nested:
        reasons.append("it holds another worktree: " + ", ".join(nested))
    for path, description in ((project_root, "the runtime project root"), (str(work_root), "the work root")):
        if assignments.same_path(path, checkout) or inside(path, checkout):
            reasons.append(f"it holds {description}")
    if target and worktree["branch"] in target_branches(target):
        reasons.append(f"its branch {worktree['branch']} is the target's branch")
    if reasons:
        return gate("not-protected", REFUSE, "; ".join(reasons))
    return gate("not-protected", PASS, "not the primary checkout, not locked, and holds nothing else")


def live_claim_gate(record: AssignedRecord | None, checkout: str, actor: str | None, work_root: Path,
                    entries: list[AssignedRecord], project_root: str) -> ResultObject:
    own = record["record"] if record else None
    forms = sorted({store.normalized_scope(checkout), store.normalized_scope(os.path.realpath(checkout))})
    holders: list[str] = []
    for entry in claims.live_claims(work_root):
        if entry["record"] == own or (actor is not None and entry["actor"] == actor):
            continue
        if store.shared_scopes(claims.held_scopes(entry, os.path.realpath(project_root)), forms):
            holders.append(f"{entry['record']} ({entry['actor']}) claims paths in it")
    for other in entries:
        if other["record"] == own or other["claim"] is None:
            continue
        if actor is not None and other["claim"].get("actor") == actor:
            continue
        if assignments.same_path(other["assignment"]["checkout"], checkout):
            holders.append(f"{other['record']} ({other['claim'].get('actor')}) is assigned to it with a live claim")
    if record is not None and record["claim"] is not None:
        holders.append(f"{own} itself still holds a live claim ({record['claim'].get('actor')}): no result is recorded")
    if holders:
        return gate("no-live-claim", REFUSE, "; ".join(sorted(set(holders))))
    return gate("no-live-claim", PASS, "no live claim of another actor covers the checkout")


def recorded_gate(answer: ResultObject | None, assigned: Assignment | None) -> ResultObject:
    if answer is None or answer.get("status") != "integrated":
        return gate("recorded", UNKNOWN, "integration is not established, so the mapping cannot be judged")
    if answer["matched"] in NOT_NEEDED_MATCHES:
        return gate("recorded", PASS, f"integrated by {answer['matched']}: the source commit itself is in the target")
    mapped = list((assigned or {}).get("integrated_as") or [])
    if not mapped:
        return gate("recorded", REFUSE, f"integrated by {answer['matched']} (squash or rebase), but no canonical result "
                    "mapping is recorded: write it to `assignment.integrated_as` through `revise` first")
    commit = answer.get("commit")
    if commit and commit not in mapped:
        return gate("recorded", REFUSE, f"the target carries the work as {commit}, which `assignment.integrated_as` "
                    "does not name", mapped=mapped)
    return gate("recorded", PASS, "the canonical result mapping is recorded", mapped=mapped)


def command(argv: list[str]) -> ResultObject:
    return {"argv": argv, "display": " ".join(shlex.quote(part) for part in argv)}


def evaluate_retirement(
    record: AssignedRecord | None, checkout: str, target: str | None, actor: str | None, work_root: Path,
    project_root: str, answer: ResultObject | None = None, entries: list[AssignedRecord] | None = None,
) -> ResultObject:
    assigned = record["assignment"] if record else None
    revision = recorded_revision(record["metadata"]) if record else None
    result = record["metadata"].get("result") if record else None
    if isinstance(result, dict) and result.get("outcome") != "passed":
        revision = None
    worktrees: list[ResultObject] = []
    worktree: ResultObject | None = None
    if os.path.isdir(checkout):
        try:
            worktrees = list_worktrees(checkout)
        except InvalidRequestError:
            worktrees = []
        worktree = next((item for item in worktrees if assignments.same_path(item["path"], checkout)), None)
    if answer is None and os.path.isdir(checkout):
        answer = integration_answer(checkout, revision, target)
    branch = assigned["branch"] if assigned else (worktree["branch"] if worktree else None)
    gates = [
        integrated_gate(answer, revision),
        unchanged_gate(checkout, branch, revision),
        clean_gate(checkout),
        protected_gate(checkout, worktree, worktrees, target, project_root, work_root),
        live_claim_gate(record, checkout, actor, work_root,
                        entries if entries is not None else assigned_records(work_root), project_root),
        recorded_gate(answer, assigned),
    ]
    verdicts = {entry["verdict"] for entry in gates}
    verdict = "refuse" if REFUSE in verdicts else ("unknown" if UNKNOWN in verdicts else "ready")
    commands: list[ResultObject] = []
    if verdict == "ready" and worktrees and branch and revision:
        primary = worktrees[0]["path"]
        commands = [
            command(["git", "-C", primary, "worktree", "remove", checkout]),
            command(["git", "-C", primary, "update-ref", "-d", f"refs/heads/{branch}", revision.lower()]),
        ]
    return {
        "dry_run": True,
        "executes": False,
        "record": record["record"] if record else None,
        "checkout": checkout,
        "branch": branch,
        "revision": revision,
        "target": target,
        "verdict": verdict,
        "gates": gates,
        "commands": commands,
        "authority": NO_AUTHORITY,
    }


def refuse_execution(payload: JSONObject) -> None:
    """Anything that asks `retire` to act is refused before anything is read."""
    asked = [key for key in EXECUTING_KEYS if key in payload]
    if "dry_run" in payload and payload["dry_run"] is not True:
        asked.append("dry_run")
    if asked:
        raise InvalidRequestError(
            f"`retire` only reports; it refuses {', '.join(asked)}. The runtime never removes a "
            "workspace or a branch, and its report grants no authority: run the reported commands "
            "yourself, under your own cleanup authority, once every gate passes",
            refused=asked,
        )


def retire(request: Request) -> ResultObject:
    """The `retire` command: a dry-run report of the retirement gates for one source workspace."""
    payload = request.get("input")
    if isinstance(payload, dict):
        refuse_execution(payload)
    payload = payload_of(request, "retire", RETIRE_KEYS)
    actor = payload.get("actor")
    if actor is not None and (not isinstance(actor, str) or not actor):
        raise InvalidRequestError("`actor` must name the actor that would retire the workspace", field="actor")
    target = payload.get("target")
    if target is not None and (not isinstance(target, str) or not store.REVISION_RE.match(target)):
        raise InvalidRequestError("`target` must be a branch or ref name that does not start with `-`", field="target")
    work_root = store.resolved_work_root(request)
    entries = assigned_records(work_root)
    record: AssignedRecord | None = None
    if request.get("seq"):
        path = records.resolve_record_path(request)
        stored = records.read_record(path)
        records.check_namespace(stored["identity"], request.get("namespace"))
        name = records.record_name(stored["identity"])
        record = next((entry for entry in entries if entry["record"] == name), None)
        if record is None:
            raise InvalidRequestError(
                f"{name} carries no valid `assignment`, so its checkout is unknown; pass `checkout` "
                "in the payload or record the assignment through `revise`",
                record=name,
            )
    checkout = payload.get("checkout")
    if checkout is not None:
        if not isinstance(checkout, str) or not os.path.isabs(checkout):
            raise InvalidRequestError("`checkout` must be an absolute path", field="checkout")
        checkout = os.path.normpath(checkout)
        if record is None:
            record, _ = chosen(naming(entries, checkout))
        elif not assignments.same_path(record["assignment"]["checkout"], checkout):
            raise InvalidRequestError(
                f"{record['record']} is assigned to {record['assignment']['checkout']}, not to {checkout}; "
                "its gates say nothing about another workspace, so leave `checkout` out or name the record's own",
                field="checkout",
            )
    elif record is not None:
        checkout = record["assignment"]["checkout"]
    else:
        raise InvalidRequestError("`retire` needs a task identity (--seq/--task) or `checkout` in the payload")
    if target is None and record is not None:
        target = record["assignment"]["target"]
    return evaluate_retirement(record, checkout, target, actor, work_root, request["project_root"], entries=entries)
