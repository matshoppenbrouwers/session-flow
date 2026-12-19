"""Static types shared by the runtime modules. Read by the type checker, never needed at run time.

Package modules import these names only under `if TYPE_CHECKING:` and spell a `cast` target as a
string (`cast("Record", value)`), so this module is not loaded when the runtime runs. It still
holds only what Python 3.9 can execute, so a test may import it.

Two kinds of shape live here, and the difference is the fence:

- `JSONValue` and `JSONObject` are what JSON decoding yields before anything has checked it: a
  record's metadata fence, a `--input` payload, `.session-flow.json`. Narrow a value with
  `isinstance` before relying on its shape; the type checker then knows the narrowed type
  without a cast.
- The `TypedDict`s describe structures after the runtime built or validated them: the request
  the entrypoint assembles, a parsed record and its identity, the error and outcome it answers
  with, and a validated assignment. Cast to one only where the validation that justifies it has
  just run, so the cast marks the fence instead of hiding it.

A `TypedDict` is not assignable to `JSONValue`, so a shape that is stored back into a record's
metadata (a claim, a result, an evidence entry, an acceptance) stays a `JSONObject` and is
narrowed where it is read.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, TypedDict, Union

# A value decoded from JSON. The containers are the covariant read-only protocols, so a
# `dict[str, str]` or a `list[str]` the runtime built is a valid `JSONValue` without a cast;
# `isinstance(value, dict)` narrows to `dict[str, JSONValue]` and `isinstance(value, list)` to
# `list[JSONValue]`.
JSONValue = Union[None, bool, int, float, str, Sequence["JSONValue"], Mapping[str, "JSONValue"]]

# A mutable JSON object: a record's metadata, a payload, a configuration file.
JSONObject = Dict[str, JSONValue]

# A mutable JSON array.
JSONList = List[JSONValue]

# What a command returns under `result`, and the other reports the runtime builds only to
# serialize them. The values are `Any` on purpose: this is the output side of the protocol, the
# TypedDicts below are accepted in it, and tests read results back by key. Runtime code that
# reads another module's report back should give that report its own TypedDict instead.
ResultObject = Dict[str, Any]


class Request(TypedDict):
    """The request `scripts/session-flow.py` builds from the command line, after argparse ran.

    Every key is always present. `input` is the decoded `--input` payload, still unvalidated:
    each command checks it (usually through `records.require_payload`) before reading it.
    `config` is `.session-flow.json`, already checked to be a JSON object.
    """

    protocol: int
    command: str
    project_root: str
    work_root: str
    sequence_path: str
    board_path: Optional[str]
    html: bool
    namespace: Optional[str]
    seq: Optional[str]
    task: Optional[str]
    input: JSONValue
    name: Optional[str]
    config: JSONObject


# A command handler as the entrypoint dispatches it.
Handler = Callable[[Request], ResultObject]


class ErrorObject(TypedDict):
    """`error` in a failure response: a named code, a message, and code-specific detail."""

    code: str
    message: str
    detail: Dict[str, object]


class _OutcomeRequired(TypedDict):
    ok: bool


class Outcome(_OutcomeRequired, total=False):
    """What follows `protocol` and `command` in a response: `ok`, then `result` or `error`."""

    result: ResultObject
    error: ErrorObject


class _IdentityRequired(TypedDict):
    format: int
    namespace: str
    seq: str
    revision: int
    repositories: List[JSONObject]


class Identity(_IdentityRequired, total=False):
    """The identity fields `records.validate_identity` checked. `task` only on task records."""

    task: str


class RecordContent(TypedDict):
    """What a record holds before its identity is derived: a planned or half-built record.

    `records.advance_revision` and `records.record_changed` compare only these three keys, so a
    change the runtime is still assembling is judged before it is parsed back into a `Record`.
    """

    metadata: JSONObject
    scope: str
    body: str


class Record(RecordContent):
    """A parsed record: the metadata fence as decoded, its validated identity, scope and body.

    `metadata` is still untrusted beyond the identity fields: narrow every other field where it
    is read.
    """

    identity: Identity


class _AcceptanceStatusRequired(TypedDict):
    accepted: bool
    applies: bool
    fingerprint: str
    reason: str


class AcceptanceStatus(_AcceptanceStatusRequired, total=False):
    """`records.acceptance_status`: whether the stored acceptance names the current fingerprint."""

    accepted_fingerprint: JSONValue


class EvidenceStatus(TypedDict):
    """One entry of `records.evidence_status`: an evidence entry and whether it still applies."""

    criteria: JSONValue
    fingerprint: JSONValue
    applies: bool


class ActingAuthority(TypedDict):
    """Who a lifecycle change acts as, for `records.require_claim_holder`.

    `actor` falls back to the coordinator; `decision_actor` is the payload's own `actor` or None.
    """

    command: str
    actor: str
    decision_actor: Optional[str]


class Decision(TypedDict):
    """The provenance `records.require_authority` returns for an accepted decision.

    Every field is JSON-compatible because each is copied into record metadata.
    """

    actor: str
    authority: JSONObject
    scope: List[str]
    at: str


class GoalScope(TypedDict):
    """`scope` of a validated goal policy: `seq` is `"accepted"` or a sorted list of identities."""

    seq: Union[str, List[str]]
    actions: List[str]


class GoalPolicy(TypedDict):
    """The `continuation` policy after `policy.goal_policy` validated it in goal mode.

    `authority` stays a plain mapping because a claim stores it, spread into `claim.policy`.
    """

    authority: Dict[str, str]
    scope: GoalScope
    capacity: Dict[str, Optional[int]]
    envelope: List[str]
    stop_conditions: List[str]
    hard_stops: List[str]
    repair_attempts: int


class _AssignmentRequired(TypedDict):
    actor: str
    repository: str
    target: str
    checkout: str
    branch: str
    base: str
    project_root: str
    work_root: str
    namespace: str


class Assignment(_AssignmentRequired, total=False):
    """A task's `assignment` after `assignment.validate` accepted it."""

    worker: str
    prerequisites: List[str]
    integrated_as: List[str]
    assigned_at: str


class _NamespaceRequired(TypedDict):
    format: int
    namespace: str
    repositories: List[JSONObject]


class Namespace(_NamespaceRequired, total=False):
    """`store.read_namespace`: namespace.json after validation. `allocation` only when set.

    `allocation` is `"local"` or a registry binding (`RegistryBinding`).
    """

    allocation: Union[str, Dict[str, str]]


# A validated registry binding, `{"remote": ..., "ref": ...}`: `allocation.parse_binding`.
RegistryBinding = Dict[str, str]


class RegistryState(TypedDict):
    """What `allocation.reserve` and `allocation.register` report after advancing the registry."""

    remote: str
    ref: str
    mode: str
    highest: int
    attempts: int
    commit: str
    changed: bool


class ImportedItem(TypedDict):
    """One item of an import plan: where its record goes, its metadata, and the text to write.

    `text` is None while the survey runs without a namespace.
    """

    path: str
    metadata: JSONObject
    text: Optional[str]


class Tombstone(TypedDict):
    """An identity an import retires: imported, or seen only in a historical file."""

    seq: str
    state: str


class UnclassifiedLine(TypedDict):
    line: int
    text: str


class _ImportPlanRequired(TypedDict):
    source: str
    work_root: str
    sequence_path: str
    historical: List[str]
    namespace: Optional[str]
    items: List[ImportedItem]
    tombstones: List[Tombstone]
    unclassified: List[UnclassifiedLine]
    unresolved_links: List[Dict[str, JSONValue]]


class ImportPlan(_ImportPlanRequired, total=False):
    """`views.plan_import`, read by `store.apply_import`. `survey_fingerprint` is added last."""

    survey_fingerprint: str
