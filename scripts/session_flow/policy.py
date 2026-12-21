"""The `continuation` policy's autonomy setting, and what the runtime enforces in goal mode.

`.session-flow.json` may hold a `continuation` policy. In guided mode, the default, the runtime
never reads it: the skills judge it, as they always have, and every command answers exactly as it
did before goal mode existed. In goal mode (`"autonomy": "goal"`) the runtime validates the whole
policy and enforces the two bounds it can observe from the records: the path envelope inside which
`allowed_paths` may be widened without the user, and the item and task capacity of the run. Turns
cannot be observed here; they bound the run through the generated `/goal` condition instead.

A work item may carry its own goal policy, set at acceptance: the `continuation` field of the
`accept` payload is stored inside the acceptance object. It lives and dies with that acceptance, so
it applies only while the acceptance names the item's current scope, and it wins over the
repository's policy for that item.

The policy authorizes work. It never authorizes an acceptance, a same-meaning decision, a takeover
or a delivery: those stay with the user, and `records.require_authority` refuses the policy as
their source.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, cast

from session_flow import (
    InvalidPolicyError,
    MissingAuthorityError,
    SessionFlowError,
    records,
)

if TYPE_CHECKING:
    from typing import Literal, TypedDict

    from session_flow._types import (
        GoalPolicy,
        GoalScope,
        Identity,
        JSONObject,
        JSONValue,
        Record,
        RecordContent,
        Request,
        ResultObject,
    )

    class _Spent(TypedDict):
        """What `spent` counts from the records: claimed items, tasks and their names."""

        items: int
        tasks: int
        identities: list[str]

POLICY_KEY = "continuation"
AUTONOMY_KEY = "autonomy"
AUTONOMY_GUIDED = "guided"
AUTONOMY_GOAL = "goal"
AUTONOMY_VALUES = (AUTONOMY_GUIDED, AUTONOMY_GOAL)
POLICY_AUTHORITY_SOURCE = records.POLICY_AUTHORITY_SOURCE
ITEM_AUTHORITY_SOURCE = "item-acceptance"
ITEM_KEYS = frozenset({"actions", "capacity", "envelope", "stop_conditions", "hard_stops"})
SOURCE_ITEM, SOURCE_REPO, SOURCE_NONE = "item", "repo", "none"
SCOPE_ALL_ACCEPTED = "accepted"
GOAL_ACTIONS = ("implement", "test", "refine", "verify", "commit")
USER_ACTIONS = ("accept", "push", "merge", "deploy", "publish", "tag", "release", "announce", "rollback")
CAPACITY_KEYS = ("items", "tasks", "turns")
STOP_CONDITIONS = ("result-not-passed", "delivery-outstanding")
HARD_STOPS = (
    "scope-change",
    "outside-envelope",
    "push-default-branch",
    "deploy",
    "live-data-write",
    "release-action",
    "verify-failed-after-repairs",
)
REPAIR_ATTEMPTS = 2
GOAL_KEYS = frozenset(
    {AUTONOMY_KEY, "authority", "scope", "capacity", "envelope", "stop_conditions", "hard_stops"}
)
PROTECTED_PATHS = (".git", ".github", ".claude", ".codex", ".session-flow.json", "CLAUDE.md", "AGENTS.md")
GLOB_CHARACTERS = re.compile(r"[*?\[]")
DRIVE_PREFIX = re.compile(r"^[A-Za-z]:")
CAPACITY_STOP = "capacity-exhausted"
SCOPE_STOP = "scope-change"
ENVELOPE_STOP = "outside-envelope"
ALLOWED_PATHS_FIELD = records.ALLOWED_PATHS_FIELD
CLAIM_FIELD = "claim"
CLAIM_POLICY_FIELD = "policy"
FIX = "edit the `continuation` policy in .session-flow.json"
ITEM_FIX = "re-accept the item with a corrected `continuation`"


normalized_path = records.normalized_scope
inside = records.scope_inside
overlaps = records.scopes_overlap


def refuse(field: str, message: str, **detail: object) -> InvalidPolicyError:
    return InvalidPolicyError(f"the continuation policy's {message}; {FIX}", field=field, **detail)


def configured_policy(request: Request) -> JSONValue:
    config = request.get("config")
    # defensive: library callers and tests pass a request whose config is not an object
    return config.get(POLICY_KEY) if isinstance(config, dict) else None  # pyright: ignore[reportUnnecessaryIsInstance]


def autonomy_of(policy: JSONValue) -> str:
    """The mode a stored policy asks for. Absent autonomy is guided; anything unknown is refused."""
    if not isinstance(policy, dict) or AUTONOMY_KEY not in policy:
        return AUTONOMY_GUIDED
    autonomy = policy[AUTONOMY_KEY]
    if autonomy not in AUTONOMY_VALUES:
        raise refuse(
            AUTONOMY_KEY,
            f"`autonomy` is {autonomy!r}, which is not a mode: set it to `guided` (the default) or "
            "`goal`, or remove the key",
            autonomy=autonomy,
        )
    return str(autonomy)


def checked_authority(policy: JSONObject) -> dict[str, str]:
    authority = policy.get("authority")
    if not isinstance(authority, dict):
        raise refuse("authority", "`authority` must be an object naming a `source` and its `revision`")
    source, revision = authority.get("source"), authority.get("revision")
    if not (isinstance(source, str) and source.strip()):
        raise refuse("authority", "`authority.source` must name who set this policy")
    if not (isinstance(revision, str) and revision.strip()):
        raise refuse("authority", "`authority.revision` must be a non-empty string, such as a timestamp")
    lowered = source.strip().lower()
    if lowered in records.PROVENANCE_SOURCES or lowered in (POLICY_AUTHORITY_SOURCE, ITEM_AUTHORITY_SOURCE):
        raise refuse(
            "authority",
            f"`authority.source` is `{source}`, which is provenance rather than a person or a standing "
            "decision; name the maintainer or the decision that set the policy",
        )
    return {"source": source.strip(), "revision": revision.strip()}


def checked_seq(value: JSONValue) -> str | list[str]:
    if value == SCOPE_ALL_ACCEPTED:
        return SCOPE_ALL_ACCEPTED
    if not isinstance(value, list) or not value:
        raise refuse(
            "scope.seq",
            "`scope.seq` must list the SEQ-NNN identities the run may take, or be `accepted` for every "
            "item whose acceptance applies",
        )
    try:
        return sorted({records.parse_item_id(entry) for entry in value})
    except SessionFlowError as error:
        raise refuse("scope.seq", f"`scope.seq` holds an entry that is not an identity ({error})") from error


def checked_actions(value: JSONValue, field: str = "scope.actions") -> list[str]:
    if not isinstance(value, list) or not value or any(not isinstance(entry, str) for entry in value):
        raise refuse(
            field,
            f"`{field}` must list the actions the run may take, from {', '.join(GOAL_ACTIONS)}",
        )
    for action in value:
        if action in USER_ACTIONS:
            raise refuse(
                field,
                f"`{field}` names `{action}`, which goal mode never performs: it stays the user's "
                f"own decision. Remove it; the run may take only {', '.join(GOAL_ACTIONS)}",
                action=action,
            )
        if action not in GOAL_ACTIONS:
            raise refuse(
                field,
                f"`{field}` names `{action}`, which is not a goal-mode action; use only "
                f"{', '.join(GOAL_ACTIONS)}",
                action=action,
            )
    return list(dict.fromkeys(cast("list[str]", value)))  # every entry was checked to be a string above


def checked_scope(policy: JSONObject) -> GoalScope:
    scope = policy.get("scope")
    if not isinstance(scope, dict):
        raise refuse("scope", "`scope` must be an object with `seq` and `actions`")
    return {"seq": checked_seq(scope.get("seq")), "actions": checked_actions(scope.get("actions"))}


def positive_count(capacity: JSONObject, key: str) -> int | None:
    value = capacity.get(key)
    if value is None:
        return None
    if type(value) is not int or value < 1:
        raise refuse(f"capacity.{key}", f"`capacity.{key}` must be a whole number of at least 1")
    return value


def checked_capacity(policy: JSONObject) -> dict[str, int | None]:
    capacity = policy.get("capacity")
    if not isinstance(capacity, dict):
        raise refuse("capacity", "`capacity` must be an object with `turns` and `items` or `tasks`")
    for key in capacity:
        if key == "tokens":
            raise refuse(
                "capacity.tokens",
                "`capacity.tokens` cannot be enforced: the runtime never observes token use. Bound the "
                "run by `items`, `tasks` and `turns` instead",
            )
        if key == "units":
            raise refuse(
                "capacity.units",
                "`capacity.units` is the guided-mode count; in goal mode count `tasks` (and `items`)",
            )
        if key not in CAPACITY_KEYS:
            raise refuse(f"capacity.{key}", f"`capacity.{key}` is not a capacity; use {', '.join(CAPACITY_KEYS)}")
    counted = {key: positive_count(capacity, key) for key in CAPACITY_KEYS}
    if counted["turns"] is None:
        raise refuse("capacity.turns", "`capacity.turns` is required: it bounds the `/goal` condition")
    if counted["items"] is None and counted["tasks"] is None:
        raise refuse("capacity", "`capacity` needs `items`, `tasks` or both, so the runtime can stop the run")
    return counted


def relative_to_project(request: Request, key: Literal["work_root", "sequence_path"]) -> str | None:
    """A configured path relative to the project root, or None when it lies outside it."""
    value, root = request.get(key), request.get("project_root")
    # defensive: library callers and tests pass a request without a string project root
    if not (isinstance(value, str) and isinstance(root, str)):  # pyright: ignore[reportUnnecessaryIsInstance]
        return None
    try:
        return Path(value).resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return None


def protected_paths(request: Request) -> list[str]:
    configured = [relative_to_project(request, key) for key in ("work_root", "sequence_path")]
    return list(PROTECTED_PATHS) + [path for path in configured if path and path != "."]


def checked_entry(entry: JSONValue, protected: list[str]) -> str:
    if not isinstance(entry, str) or not entry.strip():
        raise refuse("envelope", "`envelope` entries must be non-empty paths", entry=entry)
    raw = entry.strip().replace("\\", "/")
    if raw.startswith("/") or DRIVE_PREFIX.match(raw):
        raise refuse("envelope", f"`envelope` entry {entry!r} is absolute; write it relative to the project root", entry=entry)
    path = normalized_path(raw)
    if path == ".." or path.startswith("../"):
        raise refuse("envelope", f"`envelope` entry {entry!r} escapes the project root", entry=entry)
    if path == "." or GLOB_CHARACTERS.search(path):
        raise refuse(
            "envelope",
            f"`envelope` entry {entry!r} is too broad: name a file or a directory (`src/feature/**`), "
            "never the whole project or a wildcard pattern",
            entry=entry,
        )
    for guarded in protected:
        if overlaps(path, normalized_path(guarded)):
            raise refuse(
                "envelope",
                f"`envelope` entry {entry!r} covers `{guarded}`, which a goal run never writes: its "
                "policy, its instructions, its records, CI and Git internals stay outside the envelope",
                entry=entry,
                protected=guarded,
            )
    return path


def checked_envelope(request: Request, policy: JSONObject) -> list[str]:
    envelope = policy.get("envelope")
    if not isinstance(envelope, list) or not envelope:
        raise refuse(
            "envelope",
            "`envelope` must list the paths inside which `allowed_paths` may be widened without asking",
        )
    protected = protected_paths(request)
    return list(dict.fromkeys(checked_entry(entry, protected) for entry in envelope))


def checked_stop_conditions(policy: JSONObject) -> list[str]:
    conditions = policy.get("stop_conditions")
    if not isinstance(conditions, list) or any(entry not in STOP_CONDITIONS for entry in conditions):
        raise refuse(
            "stop_conditions",
            f"`stop_conditions` must be a list (it may be empty) holding only {', '.join(STOP_CONDITIONS)}",
        )
    return list(cast("list[str]", conditions))  # every entry is one of STOP_CONDITIONS


def checked_hard_stops(policy: JSONObject) -> list[str]:
    extra = policy.get("hard_stops", [])
    if not isinstance(extra, list) or any(not (isinstance(entry, str) and entry.strip()) for entry in extra):
        raise refuse(
            "hard_stops",
            "`hard_stops` must be a list of names; it adds stops and never removes the fixed ones",
        )
    names = cast("list[str]", extra)  # every entry was checked to be a string above
    return list(dict.fromkeys(list(HARD_STOPS) + [entry.strip() for entry in names]))


def repo_goal_policy(request: Request) -> GoalPolicy | None:
    """The repository policy in goal mode, validated, or None in guided mode."""
    policy = configured_policy(request)
    if autonomy_of(policy) != AUTONOMY_GOAL or not isinstance(policy, dict):
        return None
    unknown = sorted(str(key) for key in policy if key not in GOAL_KEYS)
    if unknown:
        raise refuse(
            unknown[0],
            f"goal policy names {', '.join(unknown)}, which goal mode does not define; remove or correct "
            "it, because a misspelt key would silently drop a constraint",
            unknown=unknown,
        )
    return {
        "authority": checked_authority(policy),
        "scope": checked_scope(policy),
        "capacity": checked_capacity(policy),
        "envelope": checked_envelope(request, policy),
        "stop_conditions": checked_stop_conditions(policy),
        "hard_stops": checked_hard_stops(policy),
        "repair_attempts": REPAIR_ATTEMPTS,
    }


def checked_item_body(request: Request, value: JSONValue) -> JSONObject:
    """An item's `continuation` as the goal policy's own validators read it, or an `invalid-policy` refusal."""
    try:
        if not isinstance(value, dict):
            raise refuse("continuation", "`continuation` must be an object with `actions`, `capacity` and `envelope`")
        unknown = sorted(str(key) for key in value if key not in ITEM_KEYS)
        if unknown:
            raise refuse(
                unknown[0],
                f"`continuation` names {', '.join(unknown)}, which an item's goal mode does not define "
                f"(it takes {', '.join(sorted(ITEM_KEYS))}); a misspelt key would silently drop a constraint",
                unknown=unknown,
            )
        body: JSONObject = {"stop_conditions": [], **value}
        return {
            "actions": checked_actions(body.get("actions"), "actions"),
            "capacity": checked_capacity(body),
            "envelope": checked_envelope(request, body),
            "stop_conditions": checked_stop_conditions(body),
            "hard_stops": checked_hard_stops(body),
        }
    except InvalidPolicyError as error:
        message = str(error).replace("the continuation policy's", "the accepted `continuation`'s", 1)
        raise InvalidPolicyError(message.removesuffix(FIX) + ITEM_FIX, **error.detail) from error


def checked_item_continuation(request: Request, value: JSONValue) -> JSONObject:
    """Validate an `accept` payload's `continuation`; `accept` stores the value as given."""
    checked_item_body(request, value)
    return cast("JSONObject", value)  # checked_item_body refused anything that is not an object


def item_goal_policy(request: Request, seq: str) -> GoalPolicy | None:
    """The goal policy this item's own acceptance carries, or None.

    It exists only while the acceptance names the item's current scope. Its revision names the
    item and the acceptance, so each re-acceptance starts a new count and no other item shares it.
    """
    path = Path(request["work_root"]) / records.item_directory(seq) / records.INTENT_FILE
    if not path.is_file():
        return None
    record = records.read_record(path)
    acceptance = records.acceptance_of(record)
    if acceptance is None or acceptance.get("continuation") is None:
        return None
    if not records.acceptance_status(record)["applies"]:
        return None
    body = checked_item_body(request, acceptance["continuation"])
    return {
        "authority": {"source": ITEM_AUTHORITY_SOURCE, "revision": f"{seq}@{acceptance.get('accepted_at')}"},
        "scope": {"seq": [seq], "actions": cast("list[str]", body["actions"])},
        "capacity": cast("dict[str, int | None]", body["capacity"]),
        "envelope": cast("list[str]", body["envelope"]),
        "stop_conditions": cast("list[str]", body["stop_conditions"]),
        "hard_stops": cast("list[str]", body["hard_stops"]),
        "repair_attempts": REPAIR_ATTEMPTS,
    }


def goal_policy(request: Request, seq: str | None = None) -> GoalPolicy | None:
    """The goal policy in force, or None in guided mode. A malformed goal policy is refused.

    With `seq`, the item's own acceptance policy wins over the repository's.
    """
    item = item_goal_policy(request, seq) if seq else None
    return item if item is not None else repo_goal_policy(request)


def source_of(goal: GoalPolicy | None) -> str:
    if goal is None:
        return SOURCE_NONE
    return SOURCE_ITEM if goal["authority"]["source"] == ITEM_AUTHORITY_SOURCE else SOURCE_REPO


def owner_edit(goal: GoalPolicy, renew: bool = False) -> str:
    """How the user changes the bound that stopped a run."""
    if source_of(goal) == SOURCE_ITEM:
        return "re-accepting the item with a new `continuation`"
    return "editing the policy and giving it a new `authority.revision`" if renew else "editing the policy"


def covers(request: Request, goal: GoalPolicy, seq: str) -> bool:
    """Whether the run may take this item: it is named, or the scope is every accepted item."""
    if goal["scope"]["seq"] != SCOPE_ALL_ACCEPTED:
        return seq in goal["scope"]["seq"]
    path = Path(request["work_root"]) / records.item_directory(seq) / records.INTENT_FILE
    if not path.is_file():
        return False
    return bool(records.acceptance_status(records.read_record(path))["applies"])


def inside_envelope(goal: GoalPolicy, path: str) -> bool:
    candidate = normalized_path(path)
    return any(inside(candidate, entry) for entry in goal["envelope"])


def stamped_by(record: Record, goal: GoalPolicy) -> bool:
    claim = record["metadata"].get(CLAIM_FIELD)
    stamp = claim.get(CLAIM_POLICY_FIELD) if isinstance(claim, dict) else None
    return (
        isinstance(stamp, dict)
        and stamp.get("source") == goal["authority"]["source"]
        and stamp.get("revision") == goal["authority"]["revision"]
    )


def spent(request: Request, goal: GoalPolicy) -> _Spent:
    """The items and tasks claimed under this policy revision, read from the records themselves."""
    from session_flow import store

    work_root = Path(request["work_root"])
    identities: list[str] = []
    if work_root.is_dir():
        for path in store.stored_record_paths(work_root):
            record = records.read_record(path)
            if stamped_by(record, goal):
                identities.append(records.record_name(record["identity"]))
    return {
        "items": len({name.partition("/")[0] for name in identities}),
        "tasks": len([name for name in identities if "/" in name]),
        "identities": sorted(identities),
    }


def remaining(goal: GoalPolicy, used: _Spent) -> dict[str, int | None]:
    capacity = goal["capacity"]
    items, tasks = capacity["items"], capacity["tasks"]
    return {
        "items": None if items is None else max(items - used["items"], 0),
        "tasks": None if tasks is None else max(tasks - used["tasks"], 0),
    }


def stored_paths(record: RecordContent) -> list[str]:
    entries = record["metadata"].get(ALLOWED_PATHS_FIELD)
    if not isinstance(entries, list):
        return []
    return [normalized_path(entry) for entry in entries if isinstance(entry, str)]


def check_capacity(request: Request, goal: GoalPolicy, target: Identity) -> None:
    used = spent(request, goal)
    name = records.record_name(target)
    if name in used["identities"]:
        return
    capacity = goal["capacity"]
    seqs = {identity.partition("/")[0] for identity in used["identities"]}
    over = None
    if target.get("task") and capacity["tasks"] is not None and used["tasks"] >= capacity["tasks"]:
        over = f"{used['tasks']} of {capacity['tasks']} tasks"
    elif target["seq"] not in seqs and capacity["items"] is not None and used["items"] >= capacity["items"]:
        over = f"{used['items']} of {capacity['items']} items"
    if over is None:
        return
    raise MissingAuthorityError(
        f"{name} cannot be claimed under the continuation policy: its capacity is spent ({over} "
        f"claimed under revision {goal['authority']['revision']}). This is the `{CAPACITY_STOP}` stop: "
        f"report the run and the next candidate. The user renews capacity by {owner_edit(goal, renew=True)}",
        stop=CAPACITY_STOP,
        spent={"items": used["items"], "tasks": used["tasks"]},
        capacity=capacity,
    )


def check_claim(request: Request, goal: GoalPolicy | None, current: Record, target: Identity, payload: JSONObject) -> JSONObject | None:
    """Judge a claim against a goal policy, and return the stamp the claim records, or None.

    Records the policy does not cover keep guided behaviour, so another session working other items
    on the same work root is not bound by this run's envelope or capacity. A scope of every accepted
    item leaves no such records: an item whose acceptance does not apply is refused, not passed over.
    """
    if goal is None:
        return None
    name = records.record_name(target)
    if not covers(request, goal, target["seq"]):
        if goal["scope"]["seq"] != SCOPE_ALL_ACCEPTED:
            return None
        raise MissingAuthorityError(
            f"{name} cannot be claimed under the continuation policy: its scope is every accepted item, "
            f"and {target['seq']} carries no acceptance that names its current scope. This is the "
            f"`{SCOPE_STOP}` hard stop: report the item for the user to accept or decline",
            stop=SCOPE_STOP,
            seq=target["seq"],
        )
    requested = payload.get(ALLOWED_PATHS_FIELD, [])
    stored = current["metadata"].get(ALLOWED_PATHS_FIELD)
    paths = [str(entry) for entries in (requested, stored) if isinstance(entries, list) for entry in entries]
    outside = [path for path in dict.fromkeys(paths) if not inside_envelope(goal, path)]
    if outside:
        raise MissingAuthorityError(
            f"{name} cannot be claimed under the continuation policy: {', '.join(outside)} in the claim or "
            f"in the record's `allowed_paths` lies outside the policy's envelope. This is the `{ENVELOPE_STOP}` "
            f"hard stop: report the paths. Only the user extends the envelope, by {owner_edit(goal)}",
            stop=ENVELOPE_STOP,
            paths=outside,
        )
    check_capacity(request, goal, target)
    return {"autonomy": AUTONOMY_GOAL, **goal["authority"]}


def cites_policy(correction: JSONValue) -> bool:
    if not isinstance(correction, dict):
        return False
    authority = correction.get("authority")
    source = authority.get("source") if isinstance(authority, dict) else None
    return isinstance(source, str) and source.strip().lower() == POLICY_AUTHORITY_SOURCE


def check_policy_widening(request: Request, goal: GoalPolicy | None, name: str, seq: str, added: list[str], correction: JSONObject) -> None:
    actor = correction.get("actor")
    if not (isinstance(actor, str) and actor.strip()):
        raise MissingAuthorityError(
            "a widening that cites the continuation policy names the `actor` that widened it in `correction`"
        )
    if goal is None:
        raise MissingAuthorityError(
            f"no goal-mode continuation policy is in force, so `{POLICY_AUTHORITY_SOURCE}` cannot "
            f"authorize widening {name}; ask the user and quote their approval in `correction`"
        )
    # `cites_policy` found `authority` to be an object before this function was called
    cited = cast("JSONObject", correction["authority"]).get("revision")
    if cited != goal["authority"]["revision"]:
        raise MissingAuthorityError(
            f"the correction cites policy revision {cited!r}, and the policy in force is revision "
            f"{goal['authority']['revision']!r}; re-read the policy before widening {name}",
            cited=cited,
            revision=goal["authority"]["revision"],
        )
    if not covers(request, goal, seq):
        raise MissingAuthorityError(
            f"the continuation policy's scope does not cover {seq}, so it cannot widen {name}; ask the user",
            seq=seq,
        )
    outside = [path for path in added if not inside_envelope(goal, path)]
    if outside:
        raise MissingAuthorityError(
            f"widening {name} to {', '.join(outside)} leaves the continuation policy's envelope. This is "
            f"the `{ENVELOPE_STOP}` hard stop: report the paths. Only the user extends the envelope, by {owner_edit(goal)}",
            stop=ENVELOPE_STOP,
            paths=outside,
        )


def check_widening(request: Request, current: Record, updated: RecordContent, correction: JSONValue) -> None:
    """Refuse a widening of `allowed_paths` that a goal policy does not allow.

    Guided mode keeps today's behaviour: the runtime never reads the policy for a widening unless the
    correction cites it. Under goal mode a widening of a covered record carries either the policy's
    provenance, with every added path inside the envelope, or the user's approval quoted in
    `correction`, as guided mode does.
    """
    held = stored_paths(current)
    added = [path for path in stored_paths(updated) if not any(inside(path, entry) for entry in held)]
    citing = cites_policy(correction)
    if not added and not citing:
        return
    seq = current["identity"]["seq"]
    goal = goal_policy(request, seq)
    name = records.record_name(current["identity"])
    if citing:
        # `cites_policy` returned True, so the correction is an object
        return check_policy_widening(request, goal, name, seq, added, cast("JSONObject", correction))
    if goal is None or not covers(request, goal, seq):
        return None
    if not correction:
        raise MissingAuthorityError(
            f"widening {name} to {', '.join(added)} needs authority under goal mode: either cite the "
            f"continuation policy in `correction` (`authority.source` `{POLICY_AUTHORITY_SOURCE}`), with "
            "every added path inside its envelope, or quote the user's approval in `correction`",
            stop=ENVELOPE_STOP,
            paths=added,
        )
    return None


def report(request: Request) -> ResultObject:
    """The `policy` command: the mode in force, where it came from, the goal policy, and what is spent.

    With `--seq`, `autonomy` and `source` are that item's mode: its own acceptance policy wins over
    the repository's, and a repository goal policy whose scope does not cover the item leaves it
    guided. `goal` and `covers` still show that policy, so its run stays visible.
    """
    seq = records.parse_item_id(request["seq"]) if request.get("seq") else None
    goal = goal_policy(request, seq)
    covered = covers(request, goal, seq) if goal and seq else None
    applies = goal is not None and covered is not False
    answer: ResultObject = {
        "autonomy": AUTONOMY_GOAL if applies else AUTONOMY_GUIDED,
        "source": source_of(goal) if applies else SOURCE_NONE,
        "policy": configured_policy(request),
        "goal": None,
        "covers": None if covered is None else {"seq": seq, "covered": covered},
    }
    if goal is None:
        return answer
    used = spent(request, goal)
    answer["goal"] = {
        **goal,
        "spent": {"items": used["items"], "tasks": used["tasks"]},
        "remaining": remaining(goal, used),
    }
    return answer


def doctor_report(request: Request) -> ResultObject:
    """What `doctor` says about the repository policy. It reports a malformed one and never raises for it."""
    stored = configured_policy(request)
    raw = stored.get(AUTONOMY_KEY, AUTONOMY_GUIDED) if isinstance(stored, dict) else AUTONOMY_GUIDED
    try:
        goal = goal_policy(request)
    except SessionFlowError as error:
        return {"autonomy": raw, "source": SOURCE_REPO, "valid": False, "error": error.as_error()}
    return {"autonomy": raw, "source": source_of(goal), "valid": True, "error": None}
