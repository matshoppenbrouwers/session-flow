"""Record envelopes: bounded regions, identity, fingerprints, and acceptance.

Two regions carry machine-owned content: one JSON metadata fence and one scope
region holding the acceptance-bearing text. Nothing outside those regions is
read as a field, and no record content is ever executed.

Acceptance names a normalized fingerprint of the scope text, the repository
bindings, the required delivery target, and the work-root commits of the
referenced behaviour and criteria documents. Applicability is therefore derived
by comparison and never stored as a flag: a status change or a reflowed
paragraph leaves the fingerprint untouched, while a meaning-changing edit
invalidates dependent acceptance and evidence unless the reviser declares a
same-meaning or preparation decision. Those decisions travel in the mutation's
`--input` payload as `same_meaning` and `preparation`, because no option of the
entrypoint accepts free text.

Every handler here writes at most one record. Collective atomicity across
records, root locking, and the work-root commit belong to the transition
protocol, not to a record-level edit.
"""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Iterable, cast

from session_flow import (
    RECORD_FORMAT_VERSION,
    InapplicableEvidenceError,
    InvalidIdentityError,
    InvalidRequestError,
    MissingAuthorityError,
    StaleRevisionError,
    UnsupportedFormatError,
)
from session_flow import assignment

if TYPE_CHECKING:
    from session_flow._types import (
        AcceptanceStatus,
        ActingAuthority,
        Decision,
        EvidenceStatus,
        Identity,
        JSONObject,
        JSONValue,
        Record,
        RecordContent,
        Request,
        ResultObject,
    )

META_REGION = "meta"
SCOPE_REGION = "scope"
SUPPORTED_FORMATS = (RECORD_FORMAT_VERSION,)
REQUIRED_FIELDS = ("format", "namespace", "seq", "revision")
IMMUTABLE_FIELDS = ("format", "namespace", "seq", "task")
INTENT_FILE = "intent.md"
TASKS_DIRECTORY = "tasks"
JSON_FENCE_OPEN = "```json"
FENCE_CLOSE = "```"

ITEM_ID_RE = re.compile(r"^SEQ-([0-9]{3,6})$")
TASK_ID_RE = re.compile(r"^[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*$")
NAMESPACE_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")

MARKER_ESCAPES = (("&#45;", "&amp;#45;"), ("<!--", "<!&#45;&#45;"), ("-->", "&#45;&#45;>"))


def region_markers(name: str) -> tuple[str, str]:
    return f"<!-- session-flow:{name} -->", f"<!-- /session-flow:{name} -->"


def escape_markers(text: str) -> str:
    """Neutralize region markers in captured source text, reversibly."""
    for raw, escaped in MARKER_ESCAPES:
        text = text.replace(raw, escaped)
    return text


def unescape_markers(text: str) -> str:
    for raw, escaped in reversed(MARKER_ESCAPES):
        text = text.replace(escaped, raw)
    return text


def find_region(text: str, name: str) -> str:
    opener, closer = region_markers(name)
    opened, closed = text.count(opener), text.count(closer)
    if opened != 1 or closed != 1:
        raise UnsupportedFormatError(
            f"record needs exactly one {name} region, found {opened} opening and {closed} closing "
            f"markers; keep one {opener} ... {closer} pair and re-run",
            region=name,
            opened=opened,
            closed=closed,
        )
    start = text.index(opener) + len(opener)
    end = text.index(closer)
    if end < start:
        raise UnsupportedFormatError(
            f"the {name} region closes before it opens; put {opener} above {closer}", region=name
        )
    return text[start:end]


def strip_json_fence(block: str) -> str:
    lines = block.strip().splitlines()
    if len(lines) < 2 or lines[0].strip() != JSON_FENCE_OPEN or lines[-1].strip() != FENCE_CLOSE:
        raise UnsupportedFormatError(
            f"the metadata region must hold one {JSON_FENCE_OPEN} fence closed by {FENCE_CLOSE}; "
            "rewrite the envelope before writing"
        )
    return "\n".join(lines[1:-1])


def parse_metadata(text: str) -> JSONObject:
    payload = strip_json_fence(find_region(text, META_REGION))
    metadata: JSONValue
    try:
        metadata = json.loads(payload)
    except json.JSONDecodeError as error:
        raise UnsupportedFormatError(
            f"the metadata fence is not valid JSON ({error.msg} on line {error.lineno}); "
            "fix the fence before writing"
        ) from error
    if not isinstance(metadata, dict):
        raise UnsupportedFormatError("the metadata fence must hold a JSON object, not a bare value")
    return metadata


def validate_format(metadata: JSONObject) -> int:
    version = metadata.get("format")
    if type(version) is not int:
        raise UnsupportedFormatError(
            "the record has no integer `format` field; add \"format\": "
            f"{RECORD_FORMAT_VERSION} to the metadata fence"
        )
    if version not in SUPPORTED_FORMATS:
        raise UnsupportedFormatError(
            f"record format {version} is unknown to this runtime, which reads "
            f"{list(SUPPORTED_FORMATS)}; upgrade session-flow instead of editing the record",
            format=version,
        )
    return version


def parse_item_id(value: JSONValue) -> str:
    if not isinstance(value, str) or not ITEM_ID_RE.match(value):
        raise InvalidIdentityError(
            f"{value!r} is not a work-item identity; use SEQ-NNN with three to six digits", seq=value
        )
    return value


def parse_task_id(value: JSONValue) -> str:
    if not isinstance(value, str) or not TASK_ID_RE.match(value):
        raise InvalidIdentityError(
            f"{value!r} is not a task identity; use alphanumeric segments joined by hyphens, such as A1",
            task=value,
        )
    return value


def parse_namespace(value: JSONValue) -> str:
    if not isinstance(value, str) or not NAMESPACE_RE.match(value):
        raise InvalidIdentityError(
            f"{value!r} is not a namespace UUID; copy the `namespace` value from the work root's "
            "namespace.json",
            namespace=value,
        )
    return value


def parse_revision(value: JSONValue) -> int:
    if type(value) is not int or value < 1:
        raise InvalidIdentityError(
            f"{value!r} is not a record revision; use a positive integer starting at 1", revision=value
        )
    return value


def valid_binding(entry: JSONValue) -> bool:
    return (
        isinstance(entry, dict)
        and isinstance(entry.get("name"), str)
        and isinstance(entry.get("path"), str)
    )


def parse_repositories(value: JSONValue) -> list[JSONObject]:
    if not isinstance(value, list):
        raise InvalidIdentityError("`repositories` must be a list of bindings; wrap the binding in a list")
    for entry in value:
        if not valid_binding(entry):
            raise InvalidIdentityError(
                "each repository binding needs a string `name` and `path`; correct the metadata fence",
                binding=entry,
            )
    # `valid_binding` accepted every entry as an object above.
    return [dict(cast("JSONObject", entry)) for entry in value]


def validate_identity(metadata: JSONObject) -> Identity:
    validate_format(metadata)
    missing = [field for field in REQUIRED_FIELDS if field not in metadata]
    if missing:
        raise InvalidIdentityError(
            f"the metadata fence is missing {', '.join(missing)}; add the identity fields before writing",
            missing=missing,
        )
    identity: Identity = {
        # `validate_format` checked that `format` is an int.
        "format": cast("int", metadata["format"]),
        "namespace": parse_namespace(metadata["namespace"]),
        "seq": parse_item_id(metadata["seq"]),
        "revision": parse_revision(metadata["revision"]),
        "repositories": parse_repositories(metadata.get("repositories", [])),
    }
    if "task" in metadata:
        identity["task"] = parse_task_id(metadata["task"])
    return identity


def body_text(text: str) -> str:
    for name in (META_REGION, SCOPE_REGION):
        opener, closer = region_markers(name)
        start, end = text.find(opener), text.find(closer)
        if start < 0 or end < start:
            continue
        text = text[:start] + text[end + len(closer):]
    return text.strip("\n")


def parse_record(text: str) -> Record:
    """Parse one record. Raises before any caller can write on every rejection."""
    metadata = parse_metadata(text)
    identity = validate_identity(metadata)
    scope = find_region(text, SCOPE_REGION)
    return {
        "metadata": metadata,
        "identity": identity,
        "scope": unescape_markers(scope).strip("\n"),
        "body": unescape_markers(body_text(text)),
    }


def render_record(metadata: JSONObject, scope: str, body: str = "") -> str:
    """Serialize a record in canonical order: metadata fence, body, scope region."""
    validate_identity(metadata)
    meta_open, meta_close = region_markers(META_REGION)
    scope_open, scope_close = region_markers(SCOPE_REGION)
    fence = json.dumps(metadata, indent=2, sort_keys=True)
    sections = [
        f"{meta_open}\n{JSON_FENCE_OPEN}\n{fence}\n{FENCE_CLOSE}\n{meta_close}",
        escape_markers(body).strip("\n"),
        f"{scope_open}\n{escape_markers(scope).strip()}\n{scope_close}",
    ]
    return "\n\n".join(section for section in sections if section) + "\n"


def comparable_content(record: RecordContent) -> tuple[str, str, str]:
    metadata = {key: value for key, value in record["metadata"].items() if key != "revision"}
    return json.dumps(metadata, sort_keys=True), record["scope"], record["body"]


def record_changed(previous: RecordContent, updated: RecordContent) -> bool:
    return comparable_content(previous) != comparable_content(updated)


def advance_revision(previous: Record, updated: RecordContent) -> int:
    """Return the revision the updated record must carry. Immutable fields must match."""
    revision = validate_identity(previous["metadata"])["revision"]
    validate_identity(updated["metadata"])
    for field in IMMUTABLE_FIELDS:
        held, offered = previous["metadata"].get(field), updated["metadata"].get(field)
        if held != offered:
            raise InvalidIdentityError(
                f"`{field}` is immutable, and identity fields cannot be edited: the record holds {held!r} "
                f"and the update carries {offered!r}; capture a new work item or task instead of renaming this one",
                field=field,
            )
    return revision + 1 if record_changed(previous, updated) else revision


def ensure_within(root: Path, candidate: Path) -> Path:
    root, candidate = Path(root).resolve(), Path(candidate).resolve()
    if root != candidate and root not in candidate.parents:
        raise InvalidIdentityError(
            f"{candidate} lies outside the work root {root}; address records by identity, not by path",
            path=str(candidate),
        )
    return candidate


def item_directory(item_id: str) -> str:
    return parse_item_id(item_id).lower()


def resolve_record_path(request: Request) -> Path:
    work_root = Path(request["work_root"])
    seq = request.get("seq")
    if not seq:
        raise InvalidIdentityError("this command needs --seq SEQ-NNN to address a work item")
    directory = work_root / item_directory(seq)
    task = request.get("task")
    relative = directory / INTENT_FILE if task is None else directory / TASKS_DIRECTORY / f"{parse_task_id(task)}.md"
    return ensure_within(work_root, relative)


def read_record(path: Path) -> Record:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError as error:
        raise InvalidIdentityError(
            f"no record at {path}; capture the work item before addressing it", path=str(path)
        ) from error
    except OSError as error:
        raise InvalidIdentityError(
            f"cannot read {path} ({error.strerror}); check the work root's permissions", path=str(path)
        ) from error
    return parse_record(text)


def check_namespace(identity: Identity, expected: JSONValue) -> None:
    if expected is None:
        return
    if identity["namespace"] != parse_namespace(expected):
        raise InvalidIdentityError(
            f"record {identity['seq']} belongs to namespace {identity['namespace']}, not {expected}; "
            "point --namespace at the work root that owns it",
            namespace=identity["namespace"],
        )


WHITESPACE_RUN_RE = re.compile(r"[^\S\n]+")
BULLET_RE = re.compile(r"^[-*+][ \t]+")
ORDERED_RE = re.compile(r"^([0-9]+)[.)][ \t]+")
NORMALIZED_ITEM_RE = re.compile(r"^(?:- |[0-9]+\. )")

BINDING_FIELDS = ("name", "path", "remote")

ACCEPTANCE_KEY = "acceptance"
SCOPE_CHECKS_KEY = "scope_checks"
EVIDENCE_KEY = "evidence"
RESULT_EVIDENCE_SOURCE = "record-result"
EVIDENCE_RESULTS = ("pass", "fail", "waived", "unverified")
DELIVERY_KEY = "delivery"
DELIVERY_REQUIREMENT_KEYS = ("repository", "required", "target")
DELIVERY_RECEIPT_KEY = "delivered_at"
RESERVED_METADATA = (ACCEPTANCE_KEY, SCOPE_CHECKS_KEY, "format", "namespace", "seq", "revision")
IDENTITY_METADATA = ("format", "namespace", "seq", "task")
RUNTIME_METADATA: dict[str, str] = {
    ACCEPTANCE_KEY: "acceptance is written by `accept`; accept the record instead of editing it",
    SCOPE_CHECKS_KEY: "scope_checks are written by `accept` and the same-meaning decision; use `accept` instead of editing them",
    "revision": "revision is advanced by the runtime on every write and cannot be set",
    assignment.HISTORY_FIELD: "assignment_history is kept by the runtime when `revise` replaces an "
    "assignment; send `assignment` instead of editing it",
}
HELPER_OWNED_METADATA: dict[str, str] = {
    "claim": "claim is written by the `claim` command; use `claim` instead of editing it",
    "result": "result is written by the `record-result` command; use `record-result` instead of editing it",
    "corrections": "corrections only grow through the `correction` key; send `correction` instead of rewriting the list",
}
CAPTURE_RESERVED_METADATA = RESERVED_METADATA + (
    "task", "claim", "result", EVIDENCE_KEY, "corrections", assignment.ASSIGNMENT_FIELD, assignment.HISTORY_FIELD
)
PROVENANCE_SOURCES = ("auto", "provenance", "[auto]")
POLICY_AUTHORITY_SOURCE = "continuation-policy"

LIFECYCLE_CAPTURED = "captured"
LIFECYCLE_ACCEPTED = "accepted"
LIFECYCLE_ACTIVE = "active"
LIFECYCLE_BLOCKED = "blocked"
LIFECYCLE_DONE = "done"
LIFECYCLE_DEFERRED = "deferred"
LIFECYCLE_CANCELLED = "cancelled"
CLOSED_LIFECYCLES = (LIFECYCLE_DONE, LIFECYCLE_CANCELLED)
TASK_VIEW_PREFIX = "_"
LIFECYCLE_STATES = ("captured", "accepted", "active", "blocked", "done", "deferred", "cancelled")
LEGAL_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "captured": ("accepted", "deferred", "cancelled"),
    "accepted": ("active", "blocked", "deferred", "cancelled"),
    "active": ("blocked", "done", "deferred", "cancelled"),
    "blocked": ("active", "deferred", "cancelled"),
    "done": ("active",),
    "deferred": ("captured", "accepted", "cancelled"),
    "cancelled": ("captured",),
}
CLAIM_EXEMPT_TRANSITIONS = ((LIFECYCLE_CAPTURED, LIFECYCLE_ACCEPTED),)
# Moves out of a state that takes no claim: an unclaimed record needs a named decision actor instead.
DECISION_ACTOR_TRANSITIONS = (
    (LIFECYCLE_CAPTURED, LIFECYCLE_DEFERRED),
    (LIFECYCLE_CAPTURED, LIFECYCLE_CANCELLED),
    (LIFECYCLE_DEFERRED, LIFECYCLE_ACCEPTED),
    (LIFECYCLE_DEFERRED, LIFECYCLE_CAPTURED),
    (LIFECYCLE_DEFERRED, LIFECYCLE_CANCELLED),
    (LIFECYCLE_CANCELLED, LIFECYCLE_CAPTURED),
)
RETIRED_LIFECYCLES = (LIFECYCLE_DEFERRED, LIFECYCLE_CANCELLED)
REOPENING_TRANSITIONS = (("done", "active"), ("cancelled", "captured"))

PRIORITY_RANK = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
DEFAULT_PRIORITY = "P2"
DEFAULT_ORDER = 10 ** 6
FIRST_REVISION = 1

SAME_MEANING = "same-meaning"
PREPARATION = "preparation"
ACCEPTED_CHECK = "accepted"
SCOPE_DECISIONS = {"same_meaning": SAME_MEANING, "preparation": PREPARATION}


def normalize_line(line: str) -> str:
    collapsed = WHITESPACE_RUN_RE.sub(" ", line).strip()
    bullet = BULLET_RE.match(collapsed)
    if bullet:
        return "- " + collapsed[bullet.end():]
    ordered = ORDERED_RE.match(collapsed)
    if ordered:
        return ordered.group(1) + ". " + collapsed[ordered.end():]
    return collapsed


def group_blocks(lines: list[str]) -> list[str]:
    """Join each paragraph and each list item onto one line, so reflow is invisible."""
    blocks: list[str] = []
    current: list[str] = []
    for line in lines:
        if current and (not line or NORMALIZED_ITEM_RE.match(line)):
            blocks.append(" ".join(current))
            current = []
        if line:
            current.append(line)
    if current:
        blocks.append(" ".join(current))
    return blocks


def normalize_scope(text: str) -> str:
    """Return the reflow-insensitive normal form of acceptance-bearing text."""
    unified = unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(group_blocks([normalize_line(line) for line in unified.split("\n")]))


def digest(payload: object) -> str:
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def canonical_binding(entry: JSONValue) -> JSONObject:
    if not valid_binding(entry):
        raise InvalidIdentityError(
            "each repository binding needs a string `name` and `path`; correct the metadata fence",
            binding=entry,
        )
    # `valid_binding` accepted it as an object just now.
    return {field: cast("JSONObject", entry).get(field) for field in BINDING_FIELDS}


def canonical_reference(entry: JSONValue) -> JSONObject:
    """A referenced behaviour or criteria document, identified by work-root commit."""
    fields = entry if isinstance(entry, dict) else {}
    commit = fields.get("commit")
    path = fields.get("path")
    if not isinstance(path, str) or not isinstance(commit, str) or not commit.strip():
        raise InvalidIdentityError(
            "each entry in `references` needs a `path` and the work-root `commit` it was read at; "
            "a filename alone cannot identify the revision that was accepted",
            reference=entry,
        )
    return {"path": path, "commit": commit.strip(), "role": fields.get("role")}


def delivery_requirement(delivery: JSONValue) -> JSONValue:
    """What delivery the accepted scope requires, without the receipt that records it.

    Only the named keys are the requirement. Projecting them, rather than deleting
    the receipt fields known today, keeps a receipt field added later outside the
    fingerprint by construction.
    """
    if not isinstance(delivery, dict):
        return delivery
    return {key: delivery[key] for key in DELIVERY_REQUIREMENT_KEYS if key in delivery}


def fingerprint_inputs(record: RecordContent) -> JSONObject:
    """The accepted meaning of a record: scope, bindings, delivery target, references.

    Progress, evidence, and ordering fields are absent by construction, so a
    status change, a reprioritization, or a recorded delivery receipt can never
    invalidate acceptance.
    """
    metadata = record["metadata"]
    references = metadata.get("references") or []
    if not isinstance(references, list):
        raise InvalidIdentityError("`references` must be a list of referenced documents; wrap it in a list")
    # Identity validation made `repositories` a list; `canonical_binding` checks each entry.
    repositories = cast("list[JSONValue]", metadata.get("repositories") or [])
    bindings = sorted(
        (canonical_binding(entry) for entry in repositories),
        key=lambda binding: (str(binding["name"]), str(binding["path"])),
    )
    referenced = sorted(
        (canonical_reference(entry) for entry in references),
        key=lambda entry: (str(entry["path"]), str(entry["commit"])),
    )
    return {
        "scope": normalize_scope(record["scope"]),
        "repositories": bindings,
        "delivery": delivery_requirement(metadata.get(DELIVERY_KEY)),
        "references": referenced,
    }


def scope_fingerprint(record: RecordContent) -> str:
    return digest(fingerprint_inputs(record))


def timestamp() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def decision_scope(value: JSONValue, action: str) -> list[str]:
    """A decision's scope is a list of strings; a bare string would be split into characters."""
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(entry, str) for entry in value):
        raise InvalidRequestError(
            f"{action} needs `scope` as a list of strings, such as `\"scope\": [\"implement\", "
            f"\"verify\"]`; got {value!r}",
            action=action,
        )
    return list(cast("list[str]", value))  # every entry was checked above


def require_authority(decision: JSONValue, action: str) -> Decision:
    """Return the trusted provenance for a decision, or refuse the decision."""
    decision = decision if isinstance(decision, dict) else {}
    actor = decision.get("actor")
    authority = decision.get("authority")
    authority = authority if isinstance(authority, dict) else {}
    source, revision = authority.get("source"), authority.get("revision")
    if not (isinstance(actor, str) and actor.strip() and isinstance(source, str) and source.strip() and revision):
        raise MissingAuthorityError(
            f"{action} needs `actor` and an `authority` naming a `source` and its `revision` in the "
            "input payload; a record's own provenance is never authority",
            action=action,
        )
    if source.strip().lower() in PROVENANCE_SOURCES:
        raise MissingAuthorityError(
            f"`{source}` is provenance, not authority; {action} needs a decision actor and a trusted "
            "authority source",
            action=action,
            source=source,
        )
    if source.strip().lower() == POLICY_AUTHORITY_SOURCE:
        raise MissingAuthorityError(
            f"the continuation policy authorizes work under goal mode, never {action}: acceptance, "
            "same-meaning decisions and takeovers stay with the user, so ask them and name their decision",
            action=action,
            source=source,
        )
    decided_at = decision.get("decided_at")
    return {
        "actor": actor.strip(),
        "authority": {"source": source.strip(), "revision": revision},
        "scope": decision_scope(decision.get("scope"), action),
        "at": decided_at if isinstance(decided_at, str) else timestamp(),
    }


def acceptance_of(record: RecordContent) -> JSONObject | None:
    acceptance = record["metadata"].get(ACCEPTANCE_KEY)
    return acceptance if isinstance(acceptance, dict) else None


def acceptance_applies(record: RecordContent) -> bool:
    acceptance = acceptance_of(record)
    return acceptance is not None and acceptance.get("fingerprint") == scope_fingerprint(record)


def acceptance_status(record: RecordContent) -> AcceptanceStatus:
    """Applicability is derived from the fingerprint, never stored as a flag."""
    fingerprint = scope_fingerprint(record)
    acceptance = acceptance_of(record)
    if acceptance is None:
        return {
            "accepted": False,
            "applies": False,
            "fingerprint": fingerprint,
            "reason": "the record carries no acceptance; accept it before dependent work",
        }
    if acceptance.get("fingerprint") == fingerprint:
        return {
            "accepted": True,
            "applies": True,
            "fingerprint": fingerprint,
            "reason": "acceptance names the current scope fingerprint",
        }
    return {
        "accepted": True,
        "applies": False,
        "fingerprint": fingerprint,
        "accepted_fingerprint": acceptance.get("fingerprint"),
        "reason": "the scope changed after acceptance; re-accept it or record a same-meaning decision",
    }


def evidence_entries(metadata: JSONObject) -> list[JSONValue]:
    """The stored evidence entries; a missing or non-list value (only a hand edit stores one) is no entries."""
    entries = metadata.get(EVIDENCE_KEY)
    return list(entries) if isinstance(entries, list) else []


def evidence_status(record: RecordContent) -> list[EvidenceStatus]:
    """Evidence applies only to the fingerprint it was gathered against."""
    fingerprint = scope_fingerprint(record)
    entries = evidence_entries(record["metadata"])
    return [
        {
            "criteria": entry.get("criteria") if isinstance(entry, dict) else None,
            "fingerprint": entry.get("fingerprint") if isinstance(entry, dict) else None,
            "applies": isinstance(entry, dict) and entry.get("fingerprint") == fingerprint,
        }
        for entry in entries
    ]


def record_name(identity: Identity) -> str:
    task = identity.get("task")
    return f"{identity['seq']}/{task}" if task else identity["seq"]


def stale_evidence(record: RecordContent) -> list[EvidenceStatus]:
    """Stale entries not followed by an applicable entry for the same criteria.

    Older entries stay in the record as history; the latest entry per criteria decides.
    """
    entries = evidence_status(record)
    return [
        entry
        for index, entry in enumerate(entries)
        if not entry["applies"]
        and not any(
            later["applies"] and later["criteria"] == entry["criteria"]
            for later in entries[index + 1 :]
        )
    ]


def latest_applicable_evidence(record: RecordContent) -> dict[str, JSONObject]:
    """The last evidence entry per criteria that applies to the current fingerprint."""
    fingerprint = scope_fingerprint(record)
    entries = evidence_entries(record["metadata"])
    return {
        str(entry.get("criteria")): entry
        for entry in entries
        if isinstance(entry, dict) and entry.get("fingerprint") == fingerprint
    }


def check_evidence_applies(record: Record, name: str) -> None:
    stale = stale_evidence(record)
    if not stale:
        return
    criteria = ", ".join(str(entry["criteria"]) for entry in stale)
    raise InapplicableEvidenceError(
        f"{name} carries {len(stale)} evidence entry(ies) gathered against another scope "
        f"fingerprint ({criteria}), so they say nothing about the accepted outcome; re-run those "
        "checks against the current fingerprint and append the results before completing it",
        seq=record["identity"]["seq"],
        fingerprint=scope_fingerprint(record),
        evidence=stale,
    )


def check_evidence_recorded(record: Record, name: str) -> None:
    latest = latest_applicable_evidence(record)
    fingerprint = scope_fingerprint(record)
    if not latest:
        raise InapplicableEvidenceError(
            f"{name} carries no evidence entry for its current scope fingerprint, so nothing "
            "shows the accepted outcome holds; run the verification and append an evidence entry "
            f"(criteria, result, fingerprint {fingerprint}) before completing it",
            seq=record["identity"]["seq"],
            fingerprint=fingerprint,
        )
    invalid = {
        criteria: entry.get("result")
        for criteria, entry in latest.items()
        if entry.get("result") not in EVIDENCE_RESULTS
    }
    if invalid:
        raise InapplicableEvidenceError(
            f"{name} has a latest evidence entry with a missing or unknown `result` for "
            f"{', '.join(f'{criteria} ({value!r})' for criteria, value in invalid.items())}; "
            f"`result` must be one of {', '.join(EVIDENCE_RESULTS)}, so correct the entry and "
            "append it again before completing it",
            seq=record["identity"]["seq"],
            fingerprint=fingerprint,
            invalid=invalid,
        )
    failing = [criteria for criteria, entry in latest.items() if entry.get("result") == "fail"]
    if failing:
        raise InapplicableEvidenceError(
            f"{name} has a latest evidence entry with result fail for {', '.join(failing)}; fix "
            "the cause, re-run those checks and append a new entry for each, or record a waiver, "
            "before completing it",
            seq=record["identity"]["seq"],
            fingerprint=fingerprint,
            failing=failing,
        )


def check_acceptance_applies(record: Record, name: str) -> None:
    status = acceptance_status(record)
    if status["applies"]:
        return
    raise InapplicableEvidenceError(
        f"{name} cannot be completed because its acceptance does not apply: {status['reason']}",
        seq=record["identity"]["seq"],
        fingerprint=status["fingerprint"],
    )


def check_delivery_recorded(record: Record, name: str) -> None:
    delivery = record["metadata"].get(DELIVERY_KEY)
    if not isinstance(delivery, dict) or delivery.get("required") is not True:
        return
    if delivery.get(DELIVERY_RECEIPT_KEY):
        return
    target = delivery.get("target") or "the delivery its accepted scope requires"
    raise InapplicableEvidenceError(
        f"{name} requires {target} and carries no delivery receipt, so the accepted outcome is "
        f"not delivered however many tasks passed; deliver it and record "
        f"`delivery.{DELIVERY_RECEIPT_KEY}` before completing it",
        seq=record["identity"]["seq"],
        delivery=delivery,
    )


def open_tasks(work_root: Path, identity: Identity) -> list[str]:
    """The item's tasks that are neither `done` nor `cancelled`.

    A record that is itself a task owns no tasks, and an item with no `tasks/`
    directory is not a parent, so both answer with nothing outstanding. A leading
    underscore marks a generated view rather than a record, as it does for the views.
    """
    if identity.get("task"):
        return []
    directory = Path(work_root) / item_directory(identity["seq"]) / TASKS_DIRECTORY
    if not directory.is_dir():
        return []
    return sorted(
        path.stem
        for path in directory.glob("*.md")
        if not path.name.startswith(TASK_VIEW_PREFIX)
        and lifecycle_of(read_record(path)) not in CLOSED_LIFECYCLES
    )


def check_tasks_closed(work_root: Path, record: Record, name: str) -> None:
    outstanding = open_tasks(work_root, record["identity"])
    if not outstanding:
        return
    raise InapplicableEvidenceError(
        f"{name} still has {len(outstanding)} task(s) that are neither done nor cancelled "
        f"({', '.join(outstanding)}); finish or cancel each of them before completing the item "
        "they belong to",
        seq=record["identity"]["seq"],
        open_tasks=outstanding,
    )


def check_completion(work_root: Path, record: Record) -> None:
    """Refuse `done` while the record's own evidence, delivery, or tasks contradict it.

    The stored record is what is judged: evidence, a delivery receipt and a task's
    own closure are each recorded before the item that rests on them is completed.
    """
    name = record_name(record["identity"])
    check_acceptance_applies(record, name)
    check_evidence_applies(record, name)
    check_evidence_recorded(record, name)
    check_delivery_recorded(record, name)
    check_tasks_closed(work_root, record, name)


def require_claim_holder(current: Record, target: str, authority: ActingAuthority) -> None:
    """Only the actor holding the claim moves a record between lifecycle states."""
    held = lifecycle_of(current)
    if target == held or (held, target) in CLAIM_EXEMPT_TRANSITIONS:
        return
    identity = current["identity"]
    name = record_name(identity)
    claim = current["metadata"].get("claim")
    if not isinstance(claim, dict) and (held, target) in DECISION_ACTOR_TRANSITIONS:
        require_decision_actor(name, identity, held, target, authority)
        return
    if not isinstance(claim, dict):
        raise MissingAuthorityError(
            f"{name} carries no claim, so {authority['command']} cannot move it from {held} to "
            f"{target}; take the assignment with the `claim` command, naming the actor that does "
            "the work, before changing its lifecycle",
            seq=identity["seq"],
            lifecycle=held,
            requested=target,
        )
    if claim.get("actor") != authority["actor"]:
        raise MissingAuthorityError(
            f"{name} is claimed by {claim.get('actor')}, not by {authority['actor']}; only the "
            f"claiming actor moves it from {held} to {target}, so act as that actor or reassign "
            "the claim with `claim` and a `takeover_claim` authority",
            seq=identity["seq"],
            actor=claim.get("actor"),
            lifecycle=held,
            requested=target,
        )


def require_decision_actor(name: str, identity: Identity, held: str, target: str, authority: ActingAuthority) -> None:
    """A record that takes no claim changes lifecycle only for a payload that names its `actor`."""
    if authority.get("decision_actor"):
        return
    raise MissingAuthorityError(
        f"{name} is {held} and takes no claim, so {authority['command']} moves it to {target} only "
        "for a decision actor; name who decided in the payload's `actor`",
        seq=identity["seq"],
        lifecycle=held,
        requested=target,
    )


def named_actor(payload: JSONObject) -> str | None:
    """The payload's own `actor`, or None when it names none and the coordinator stands in."""
    actor = payload.get("actor")
    return actor if isinstance(actor, str) and actor else None


def apply_retirement(previous: str, metadata: JSONObject, reaccepted: bool = False) -> JSONObject:
    """What parking a record costs it. A move to `deferred` or `cancelled` drops the claim, so a
    retired record is held by no one. A move out of them drops the acceptance, unless `accept`
    itself made the move: the decision that parked the work is not undone by the acceptance it had."""
    target = metadata.get("lifecycle", LIFECYCLE_CAPTURED)
    if target != previous and target in RETIRED_LIFECYCLES:
        metadata.pop("claim", None)
    if target != previous and previous in RETIRED_LIFECYCLES and not reaccepted:
        metadata.pop(ACCEPTANCE_KEY, None)
    return metadata


def check_record_claim(request: Request, current: Record, updated: Record) -> None:
    # Every caller went through `load_for_mutation`, which required the payload to be an object.
    payload = cast("JSONObject", request["input"])
    coordinator = payload.get("coordinator")
    actor = named_actor(payload) or (coordinator if isinstance(coordinator, str) and coordinator else "session-flow")
    require_claim_holder(
        current,
        lifecycle_of(updated),
        {"command": request["command"], "actor": actor, "decision_actor": named_actor(payload)},
    )


def check_completed_record(request: Request, current: Record, updated: Record) -> None:
    """The gate for the record-level handlers, judging the record as it would be written."""
    if lifecycle_of(updated) != LIFECYCLE_DONE or lifecycle_of(current) == LIFECYCLE_DONE:
        return
    metadata: JSONObject = {**updated["metadata"], "revision": advance_revision(current, updated)}
    planned = parse_record(render_record(metadata, updated["scope"], updated["body"]))
    check_completion(Path(request["work_root"]), planned)


def lifecycle_of(record: RecordContent) -> str:
    return validate_lifecycle(record["metadata"].get("lifecycle", LIFECYCLE_CAPTURED))


def validate_lifecycle(state: JSONValue) -> str:
    if state not in LIFECYCLE_STATES:
        raise InvalidRequestError(
            f"{state!r} is not a lifecycle state; use one of {', '.join(LIFECYCLE_STATES)}",
            lifecycle=state,
        )
    return cast("str", state)  # it equals one of the states above


def check_lifecycle_change(current: JSONValue, target: JSONValue, correction: JSONValue = None) -> str:
    """Return the target state, or refuse an illegal or unaccounted-for change."""
    current, target = validate_lifecycle(current), validate_lifecycle(target)
    if current == target:
        return target
    if target not in LEGAL_TRANSITIONS[current]:
        raise InvalidRequestError(
            f"{current} work cannot become {target}; its legal next states are "
            f"{', '.join(LEGAL_TRANSITIONS[current])}",
            lifecycle=current,
            requested=target,
        )
    if (current, target) in REOPENING_TRANSITIONS and not correction:
        raise MissingAuthorityError(
            f"reopening {current} work as {target} needs a `correction` in the payload saying why the "
            "closure was premature; a successor work item covers anything found after valid delivery",
            lifecycle=current,
            requested=target,
        )
    return target


def sort_key(record: Record) -> tuple[int, int, str, str]:
    """Stable order: priority, then order, then identity."""
    metadata, identity = record["metadata"], record["identity"]
    order = metadata.get("order")
    priority = metadata.get("priority")
    return (
        PRIORITY_RANK.get(priority, len(PRIORITY_RANK)) if isinstance(priority, str) else len(PRIORITY_RANK),
        order if type(order) is int else DEFAULT_ORDER,
        identity["seq"],
        identity.get("task") or "",
    )


def as_record(metadata: JSONObject, scope: str, body: str) -> Record:
    return {"metadata": metadata, "identity": validate_identity(metadata), "scope": scope, "body": body}


def write_record_file(path: Path, text: str) -> None:
    """Replace one record through a temporary file on the same filesystem."""
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with open(temporary, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except OSError as error:
        if temporary.exists():
            temporary.unlink()
        raise InvalidIdentityError(
            f"cannot write {path} ({error.strerror}); check the work root's permissions", path=str(path)
        ) from error


def require_payload(request: Request, command: str) -> JSONObject:
    payload = request.get("input")
    if not isinstance(payload, dict):
        raise InvalidRequestError(
            f"{command} needs --input <file> holding a JSON object; no option accepts free text",
            command=command,
        )
    return payload


def optional_payload(request: Request, command: str, valid: frozenset[str]) -> JSONObject:
    """The `--input` object of a command that needs none: absent reads as empty, unknown keys are refused."""
    supplied: JSONValue = request.get("input")
    payload: JSONValue = {} if supplied is None else supplied
    if not isinstance(payload, dict):
        raise InvalidRequestError(f"the `{command}` payload must be a JSON object")
    check_payload_keys(payload, command, valid)
    return payload


def check_payload_keys(payload: JSONObject, command: str, valid: frozenset[str]) -> None:
    """Refuse a top-level key the command never reads, so a misspelt key cannot be dropped silently."""
    unknown = sorted(set(payload) - valid)
    if unknown:
        raise InvalidRequestError(
            f"{command} does not read {', '.join(f'`{key}`' for key in unknown)} in its payload; "
            f"valid keys are {', '.join(sorted(valid))}",
            command=command,
            unknown=unknown,
        )


def requested_revision(payload: JSONObject, command: str) -> JSONValue:
    """The revision the caller expects: `expect_revision`, or its deprecated alias `expected_revision`."""
    expected = payload.get("expect_revision")
    alias = payload.get("expected_revision")
    if expected is None:
        return alias
    if alias is not None and alias != expected:
        raise InvalidRequestError(
            f"{command} got `expect_revision` {expected!r} and `expected_revision` {alias!r}; send only "
            "`expect_revision` (`expected_revision` is a deprecated alias)",
            command=command,
        )
    return expected


def check_expected_revision(record: Record, payload: JSONObject, command: str) -> int:
    expected = requested_revision(payload, command)
    if type(expected) is not int:
        raise InvalidRequestError(
            f"{command} needs an integer `expect_revision` in its payload; read the current one with "
            "`show` and send it back",
            command=command,
        )
    held = record["identity"]["revision"]
    if expected != held:
        raise StaleRevisionError(
            f"the record stands at revision {held} and this request expected {expected}; re-read it with "
            "`show`, re-apply the change, and send the current revision",
            expected=expected,
            held=held,
        )
    return held


def scope_decision(payload: JSONObject) -> tuple[str, Decision] | None:
    """Return the one declared scope decision and its authority, or None."""
    declared = [key for key in SCOPE_DECISIONS if key in payload]
    if not declared:
        return None
    if len(declared) > 1:
        raise InvalidRequestError(
            "a revision carries at most one scope decision; send either `same_meaning` or `preparation`",
            keys=declared,
        )
    kind = SCOPE_DECISIONS[declared[0]]
    return kind, require_authority(payload[declared[0]], f"a {kind} decision")


def record_scope_check(
    metadata: JSONObject, kind: str, previous: JSONValue, fingerprint: str, provenance: Decision
) -> JSONObject:
    """Append the check and return it. Both fingerprints are recorded in one step."""
    check: JSONObject = {
        "kind": kind,
        "previous_fingerprint": previous,
        "fingerprint": fingerprint,
        "actor": provenance["actor"],
        "authority": provenance["authority"],
        "scope": provenance["scope"],
        "at": provenance["at"],
    }
    metadata[SCOPE_CHECKS_KEY] = kept_entries(metadata.get(SCOPE_CHECKS_KEY)) + [check]
    return check


def settle_scope(current: Record, updated: Record, decision: tuple[str, Decision] | None) -> JSONObject | None:
    """Carry acceptance across a declared same-meaning or preparation edit.

    Without a decision nothing is carried: acceptance keeps naming the old
    fingerprint, so a meaning-changing edit invalidates it by derivation.
    """
    if decision is None:
        return None
    kind, provenance = decision
    if kind == PREPARATION and not acceptance_applies(current):
        raise MissingAuthorityError(
            "a preparation change needs an applicable acceptance or standing authority on the record; "
            "accept the outcome before preparing work under it",
            kind=kind,
        )
    metadata = updated["metadata"]
    fingerprint = scope_fingerprint(updated)
    check = record_scope_check(metadata, kind, scope_fingerprint(current), fingerprint, provenance)
    acceptance = acceptance_of(current)
    if acceptance is not None:
        metadata[ACCEPTANCE_KEY] = {**acceptance, "fingerprint": fingerprint, "rebound_at": check["at"]}
    return check


def show(request: Request) -> ResultObject:
    """Read one record and return its parsed content with its fingerprint and acceptance and evidence status."""
    path = resolve_record_path(request)
    record = read_record(path)
    check_namespace(record["identity"], request.get("namespace"))
    return {
        "path": str(path),
        "identity": record["identity"],
        "metadata": record["metadata"],
        "scope": record["scope"],
        "body": record["body"],
        "fingerprint": scope_fingerprint(record),
        "acceptance": acceptance_status(record),
        "evidence": evidence_status(record),
    }


def capture_namespace(request: Request, metadata: JSONObject) -> str:
    supplied = request.get("namespace") or metadata.get("namespace")
    if supplied is None:
        raise InvalidIdentityError(
            "capture needs --namespace, the UUID in the work root's namespace.json, so the new record "
            "declares the identity scope it belongs to"
        )
    return parse_namespace(supplied)


def new_record_metadata(supplied: JSONObject) -> JSONObject:
    """What a new record keeps of supplied metadata: nothing a command or a delivery owns, and `captured`."""
    metadata = {key: value for key, value in supplied.items() if key not in CAPTURE_RESERVED_METADATA}
    delivery = metadata.get(DELIVERY_KEY)
    if isinstance(delivery, dict) and DELIVERY_RECEIPT_KEY in delivery:
        metadata[DELIVERY_KEY] = {key: value for key, value in delivery.items() if key != DELIVERY_RECEIPT_KEY}
    metadata["lifecycle"] = LIFECYCLE_CAPTURED
    return metadata


def build_capture_metadata(request: Request, payload: JSONObject) -> JSONObject:
    """Capture fills identity, title, provenance, bindings, captured state, and ordering."""
    supplied = payload.get("metadata")
    if supplied is not None and not isinstance(supplied, dict):
        raise InvalidRequestError("`metadata` must be a JSON object of envelope fields")
    metadata = new_record_metadata(dict(supplied or {}))
    stored_provenance = metadata.get("provenance") or {}
    if not isinstance(stored_provenance, dict):
        raise InvalidRequestError("`metadata.provenance` must be a JSON object of provenance fields")
    provenance: JSONObject = dict(stored_provenance)
    if payload.get("auto"):
        provenance["auto"] = True
    if provenance:
        metadata["provenance"] = provenance
    metadata.setdefault("priority", DEFAULT_PRIORITY)
    metadata.update(
        {
            "format": RECORD_FORMAT_VERSION,
            "namespace": capture_namespace(request, dict(supplied or {})),
            "seq": parse_item_id(request.get("seq")),
            "revision": FIRST_REVISION,
            "lifecycle": LIFECYCLE_CAPTURED,
        }
    )
    if request.get("task") is not None:
        metadata["task"] = parse_task_id(request["task"])
    return metadata


CAPTURE_KEYS = frozenset({"scope", "body", "metadata", "auto", "coordinator", "takeover"})


def capture(request: Request) -> ResultObject:
    """Write a new record in the captured state. Capture grants no acceptance."""
    payload = require_payload(request, "capture")
    check_payload_keys(payload, "capture", CAPTURE_KEYS)
    path = resolve_record_path(request)
    if path.exists():
        raise InvalidIdentityError(
            f"a record already stands at {path}; revise it instead of capturing the identity twice",
            path=str(path),
        )
    metadata = build_capture_metadata(request, payload)
    scope = payload.get("scope")
    if not isinstance(scope, str) or not scope.strip():
        raise InvalidRequestError("capture needs the acceptance-bearing `scope` text in its payload")
    text = render_record(metadata, scope, text_field(payload, "body", ""))
    record = parse_record(text)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_record_file(path, text)
    return {
        "path": str(path),
        "identity": record["identity"],
        "digest": digest(text),
        "lifecycle": lifecycle_of(record),
        "fingerprint": scope_fingerprint(record),
        "acceptance": acceptance_status(record),
    }


def text_field(payload: JSONObject, field: str, default: str) -> str:
    """A payload's `scope` or `body` text; `default` when it sends none (missing or null)."""
    value = payload.get(field)
    if value is None:
        return default
    if not isinstance(value, str):
        raise InvalidRequestError(
            f"`{field}` must be a string; send the {field} text or leave `{field}` out",
            field=field,
        )
    return value


def kept_entries(value: JSONValue) -> list[JSONValue]:
    """The entries a metadata list field already holds. A field that is not a list (only a hand
    edit writes one) is kept as one entry rather than iterated; readers such as `evidence_entries`
    ignore it until the next append normalises it into a list."""
    kept = value or []
    return list(kept) if isinstance(kept, list) else [kept]


def changed_keys(stored: JSONObject, patch: JSONObject, keys: Iterable[str]) -> list[str]:
    return [key for key in keys if key in patch and patch[key] != stored.get(key)]


def canonical_entry(entry: JSONValue) -> str:
    return json.dumps(entry, sort_keys=True, default=str)


def evidence_appends_only(stored: JSONObject, sent: JSONValue) -> bool:
    kept = kept_entries(stored.get(EVIDENCE_KEY))
    return (
        isinstance(sent, list)
        and len(sent) >= len(kept)
        and [canonical_entry(entry) for entry in sent[: len(kept)]] == [canonical_entry(entry) for entry in kept]
    )


def check_evidence_patch(stored: JSONObject, patch: JSONObject) -> None:
    sent = patch[EVIDENCE_KEY]
    if sent is None:
        raise InvalidRequestError(
            "`evidence` cannot be null: it is append-only, so leave the key out to keep the stored "
            "entries, or send them first and unchanged with any new entries after them"
        )
    if not evidence_appends_only(stored, sent):
        raise InvalidRequestError(
            "`evidence` is append-only: send the stored entries first, unchanged and in order, "
            "then any new entries after them"
        )
    # `evidence_appends_only` was true, so `sent` is a list.
    appended = cast("list[JSONValue]", sent)[len(kept_entries(stored.get(EVIDENCE_KEY))) :]
    if any(isinstance(entry, dict) and entry.get("source") == RESULT_EVIDENCE_SOURCE for entry in appended):
        raise InvalidRequestError(
            f'`source: "{RESULT_EVIDENCE_SOURCE}"` is reserved for the entries `record-result` builds; '
            "append the entry without that source, or record the result with `record-result`"
        )


def check_metadata_patch(stored: JSONObject, patch: JSONObject) -> None:
    """Refuse a metadata patch that changes identity, runtime-owned or helper-owned fields.

    A key sent with its stored value is a no-op; `None` counts as a change when a value is stored.
    """
    for key in changed_keys(stored, patch, IDENTITY_METADATA):
        raise InvalidIdentityError(
            f"`{key}` is part of the record's identity and cannot be edited; "
            "capture a new item or task to get a different identity"
        )
    for key in changed_keys(stored, patch, RUNTIME_METADATA):
        raise InvalidRequestError(RUNTIME_METADATA[key])
    for key in changed_keys(stored, patch, HELPER_OWNED_METADATA):
        raise InvalidRequestError(HELPER_OWNED_METADATA[key])
    if EVIDENCE_KEY in patch:
        check_evidence_patch(stored, patch)


GUARDED_METADATA = IDENTITY_METADATA + tuple(RUNTIME_METADATA) + tuple(HELPER_OWNED_METADATA)


def apply_revision_edits(current: Record, payload: JSONObject) -> Record:
    """Merge the requested edits onto the current record, refusing changes to fields a command owns."""
    supplied = payload.get("metadata")
    if supplied is not None and not isinstance(supplied, dict):
        raise InvalidRequestError("`metadata` must be a JSON object of envelope fields")
    edits: JSONObject = dict(supplied or {})
    check_metadata_patch(current["metadata"], edits)
    metadata = dict(current["metadata"])
    metadata.update({key: value for key, value in edits.items() if key not in GUARDED_METADATA})
    assignment.revised_metadata(current["metadata"], edits, metadata)
    if "lifecycle" in edits:
        metadata["lifecycle"] = check_lifecycle_change(
            lifecycle_of(current), edits["lifecycle"], payload.get("correction")
        )
    if payload.get("correction"):
        metadata["corrections"] = kept_entries(metadata.get("corrections")) + [payload["correction"]]
    return as_record(metadata, text_field(payload, "scope", current["scope"]), text_field(payload, "body", current["body"]))


def load_for_mutation(request: Request, command: str, valid: frozenset[str]) -> tuple[Path, Record, JSONObject]:
    payload = require_payload(request, command)
    check_payload_keys(payload, command, valid)
    path = resolve_record_path(request)
    current = read_record(path)
    check_namespace(current["identity"], request.get("namespace"))
    check_expected_revision(current, payload, command)
    return path, current, payload


REVISION_KEYS = frozenset(
    {"expect_revision", "expected_revision", "actor", "coordinator", "correction", "takeover"}
)
REVISE_KEYS = REVISION_KEYS | frozenset({"metadata", "scope", "body", *SCOPE_DECISIONS})


def revise(request: Request) -> ResultObject:
    """Edit a record. A declared same-meaning decision carries acceptance across."""
    from session_flow import policy

    path, current, payload = load_for_mutation(request, "revise", REVISE_KEYS)
    updated = apply_revision_edits(current, payload)
    policy.check_widening(request, current, updated, payload.get("correction"))
    check_record_claim(request, current, updated)
    apply_retirement(lifecycle_of(current), updated["metadata"])
    check = settle_scope(current, updated, scope_decision(payload))
    check_completed_record(request, current, updated)
    updated["metadata"]["revision"] = advance_revision(current, updated)
    text = render_record(updated["metadata"], updated["scope"], updated["body"])
    written = parse_record(text)
    write_record_file(path, text)
    return {
        "path": str(path),
        "identity": written["identity"],
        "digest": digest(text),
        "previous_fingerprint": scope_fingerprint(current),
        "fingerprint": scope_fingerprint(written),
        "lifecycle": lifecycle_of(written),
        "acceptance": acceptance_status(written),
        "evidence": evidence_status(written),
        "scope_check": check,
    }


CONTINUATION_FIELD = "continuation"
ACCEPT_KEYS = REVISION_KEYS | frozenset({"authority", "scope", "decided_at", "lifecycle", CONTINUATION_FIELD})
ALLOWED_PATHS_FIELD = "allowed_paths"
GLOB_SUFFIX = "/**"
TAKEOVER_FIELD = "takeover_claim"
OPERATION_KEYS = frozenset({"operation", "coordinator", "actor", "provenance", "takeover"})
TRANSITION_KEYS = OPERATION_KEYS | frozenset({"changes", "correction"})
ASSIGNMENT_KEYS = OPERATION_KEYS | frozenset({"seq", "task", "expect_revision"})
CLAIM_KEYS = ASSIGNMENT_KEYS | frozenset({ALLOWED_PATHS_FIELD, "claimed_at", TAKEOVER_FIELD})
RESULT_KEYS = ASSIGNMENT_KEYS | frozenset({"result"})


def normalized_scope(value: object) -> str:
    """One `allowed_paths` entry as a comparable path, so `./src/a`, `src/a/` and `src/a/**` agree."""
    text = str(value).strip()
    if text.endswith(GLOB_SUFFIX):
        text = text[: -len(GLOB_SUFFIX)]
    return posixpath.normpath(text.replace("\\", "/") or ".")


def scope_inside(path: str, container: str) -> bool:
    """`path` is `container` or lies under it; `.` contains every path."""
    return container == "." or path == container or path.startswith(container + "/")


def scopes_overlap(one: str, other: str) -> bool:
    """One path covers the other when they are equal or one is a directory prefix of it."""
    return scope_inside(one, other) or scope_inside(other, one)


def accept(request: Request) -> ResultObject:
    """Bind the current fingerprint to a decision actor and a trusted authority.

    An optional `continuation` sets goal mode for this item. It is stored inside the acceptance, so it
    applies only while this acceptance does, and re-accepting without it turns goal mode off.
    """
    from session_flow import policy

    path, current, payload = load_for_mutation(request, "accept", ACCEPT_KEYS)
    provenance = require_authority(payload, "accept")
    continuation = payload.get(CONTINUATION_FIELD)
    fingerprint = scope_fingerprint(current)
    previous = acceptance_of(current)
    metadata = dict(current["metadata"])
    metadata["lifecycle"] = check_lifecycle_change(
        lifecycle_of(current), payload.get("lifecycle", LIFECYCLE_ACCEPTED), payload.get("correction")
    )
    acceptance: JSONObject = {
        "fingerprint": fingerprint,
        "actor": provenance["actor"],
        "authority": provenance["authority"],
        "scope": provenance["scope"],
        "accepted_at": provenance["at"],
    }
    if continuation is not None:
        acceptance[CONTINUATION_FIELD] = policy.checked_item_continuation(request, continuation)
    metadata[ACCEPTANCE_KEY] = acceptance
    record_scope_check(
        metadata,
        ACCEPTED_CHECK,
        previous.get("fingerprint") if previous else None,
        fingerprint,
        provenance,
    )
    updated = as_record(metadata, current["scope"], current["body"])
    check_record_claim(request, current, updated)
    apply_retirement(lifecycle_of(current), metadata, reaccepted=True)
    check_completed_record(request, current, updated)
    metadata["revision"] = advance_revision(current, updated)
    text = render_record(metadata, current["scope"], current["body"])
    written = parse_record(text)
    write_record_file(path, text)
    return {
        "path": str(path),
        "identity": written["identity"],
        "digest": digest(text),
        "lifecycle": lifecycle_of(written),
        "acceptance": acceptance_status(written),
        "evidence": evidence_status(written),
    }
