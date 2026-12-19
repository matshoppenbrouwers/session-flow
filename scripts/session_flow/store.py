"""Work-root store: root lock, ID reservation, tombstones, operation journal.

One coordinator mutates one work root at a time. The lock is an exclusively
created directory, the reservation index is `tombstones`, and every mutation is
written to `.state/operations/<id>.json` before the canonical records are
replaced, so an interrupted run leaves a reconcilable operation rather than a
half-known root. The journal is a recovery record, not a history store: Git owns
history, and an applied operation ends in a commit of the work root.

The lock and the reservation index are local to one clone. Identities are kept
unique across clones by `allocation`, through the registry a namespace binds.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import shlex
import socket
import subprocess
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, cast

from session_flow import (
    RECORD_FORMAT_VERSION,
    InapplicableEvidenceError,
    InvalidIdentityError,
    InvalidRequestError,
    MissingAuthorityError,
    RootBusyError,
    SessionFlowError,
    StaleRevisionError,
    UnsupportedFormatError,
)
from session_flow import allocation, assignment, policy, records

if TYPE_CHECKING:
    from typing import Generator, Mapping, Optional, Sequence, TypedDict

    from session_flow._types import (
        ActingAuthority,
        Decision,
        Handler,
        Identity,
        ImportedItem,
        ImportPlan,
        JSONObject,
        JSONValue,
        Namespace,
        RegistryBinding,
        Record,
        RecordContent,
        Request,
        ResultObject,
        Tombstone,
    )

    # What `root_lock` yields: the ownership document written to `owner.json` and into each
    # operation it covers, so it is stored as JSON and stays a plain object.
    Ownership = JSONObject

    class _PlannedChangeRequired(TypedDict):
        seq: str
        task: Optional[str]
        path: Path  # a Path while planned; `journal_entry` writes it as `str(path)`
        revision: int
        before: Optional[str]
        after: str
        content: str

    class PlannedChange(_PlannedChangeRequired, total=False):
        """One planned record write, before it is journaled. `reserved` only on a new record,
        `not_closed` only when a passing result left its task open. It is never stored as a JSON
        value: `journal_entry` turns it into a `JSONObject` for the operation document."""

        reserved: str
        not_closed: str

    class ChangeAuthority(ActingAuthority):
        """What every planned change is judged against: the acting authority plus the payload's
        `correction`, which `revise` also records."""

        correction: JSONValue

    class RecordTarget(TypedDict):
        """The record a claim, result or transition addresses, before it is read: `task` is as
        supplied and is checked by `record_path`."""

        seq: str
        task: Optional[str]

    class TombstoneIndex(TypedDict):
        """`.state/tombstones` after `read_tombstones` checked that `entries` is a list."""

        format: JSONValue
        entries: list[JSONValue]

STATE_DIRECTORY = ".state"
LOCK_DIRECTORY = "lock"
OWNER_FILE = "owner.json"
OPERATIONS_DIRECTORY = "operations"
TOMBSTONES_FILE = "tombstones"
NAMESPACE_FILE = "namespace.json"

TEMPORARY_PREFIX = ".session-flow-"
ITEM_DIRECTORY_RE = re.compile(r"^seq-([0-9]{3,6})$")
OPERATION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
DEFAULT_COORDINATOR = "session-flow"
IMPORT_COMMAND = "import"
CLAIM_FIELD = "claim"
RESULT_FIELD = "result"
RESULT_COMMAND = "record-result"
TRANSITION_COMMAND = "transition"
DEPENDS_FIELD = "depends_on"
ALLOCATION_FIELD = "allocation"
ALLOWED_PATHS_FIELD = records.ALLOWED_PATHS_FIELD
TAKEOVER_FIELD = records.TAKEOVER_FIELD
TAKEOVER_RECORD_FIELD = "takeover"
MAX_PREREQUISITE_DEPTH = 64
GLOB_SUFFIX = "/**"
RESULT_OUTCOMES = ("passed", "failed", "blocked", "unknown")
APPLIED = "applied"
PREPARED = "prepared"
PENDING = "pending"
DIVERGED = "diverged"
RESOLVED = "resolved"
BLOCKED = "blocked"
GIT_TIMEOUT = 60
LITERAL_PATHSPECS = "--literal-pathspecs"
INDEX_LOCK_RETRY_DELAYS = (0.2, 0.5, 1.0)
DEFAULT_REMOTE = "origin"
REMOTE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
REVISION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@^~-]{0,199}$")


def now_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def state_directory(work_root: Path) -> Path:
    return Path(work_root) / STATE_DIRECTORY


def lock_directory(work_root: Path) -> Path:
    return state_directory(work_root) / LOCK_DIRECTORY


def owner_path(work_root: Path) -> Path:
    return lock_directory(work_root) / OWNER_FILE


def operations_directory(work_root: Path) -> Path:
    return state_directory(work_root) / OPERATIONS_DIRECTORY


def tombstones_path(work_root: Path) -> Path:
    return state_directory(work_root) / TOMBSTONES_FILE


def namespace_path(work_root: Path) -> Path:
    return Path(work_root) / NAMESPACE_FILE


def sync_directory(directory: Path) -> None:
    try:
        handle = os.open(str(directory), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(handle)
    except OSError:
        pass
    finally:
        os.close(handle)


def write_atomic(path: Path, text: str) -> None:
    """Replace `path` through a temporary on the target's own filesystem."""
    directory = Path(path).parent
    directory.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=str(directory), prefix=TEMPORARY_PREFIX, delete=False
    )
    try:
        with handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(handle.name, str(path))
    except OSError:
        Path(handle.name).unlink(missing_ok=True)
        raise
    sync_directory(directory)


def json_text(document: Mapping[str, object]) -> str:
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


def write_json(path: Path, document: Mapping[str, object]) -> None:
    write_atomic(path, json_text(document))


def read_json(
    path: Path, description: str, error: type[SessionFlowError] = InvalidRequestError
) -> JSONObject:
    try:
        payload: JSONValue = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as failure:
        raise error(
            f"cannot read the {description} at {path} ({failure.strerror}); "
            "check the work root's permissions",
            path=str(path),
        ) from failure
    except ValueError as failure:
        raise error(
            f"the {description} at {path} is not valid JSON ({failure}); repair the file before writing",
            path=str(path),
        ) from failure
    if not isinstance(payload, dict):
        raise error(f"the {description} at {path} must hold a JSON object", path=str(path))
    return payload


def ensure_plain_path(work_root: Path, candidate: Path) -> Path:
    """Reject a symlink or a non-regular file anywhere between the root and the target."""
    root = Path(work_root)
    try:
        relative = Path(candidate).relative_to(root)
    except ValueError as failure:
        raise InvalidIdentityError(
            f"{candidate} is not inside the work root {root}; address records by identity, not by path",
            path=str(candidate),
        ) from failure
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise InvalidIdentityError(
                f"{current} is a symbolic link; the work root holds plain files only, "
                "so replace the link with the real record",
                path=str(current),
            )
        if current.exists() and not (current.is_file() or current.is_dir()):
            raise InvalidIdentityError(
                f"{current} is not a regular file or directory; remove the special file "
                "before mutating this work item",
                path=str(current),
            )
    return Path(candidate)


def resolved_work_root(request: Request) -> Path:
    work_root = Path(request["work_root"]).resolve()
    if not work_root.is_dir():
        raise InvalidIdentityError(
            f"no work root at {work_root}; run /session-init to create it before mutating records",
            work_root=str(work_root),
        )
    return work_root


def record_path(work_root: Path, seq: str, task: str | None = None) -> Path:
    directory = Path(work_root) / records.item_directory(seq)
    if task is None:
        candidate = directory / records.INTENT_FILE
    else:
        candidate = directory / records.TASKS_DIRECTORY / (records.parse_task_id(task) + ".md")
    ensure_plain_path(work_root, candidate)
    records.ensure_within(work_root, candidate)
    return candidate


def read_namespace(work_root: Path, replacing_allocation: bool = False) -> Namespace:
    """Read namespace.json. `replacing_allocation` drops the stored setting unread, for the command that rewrites it."""
    path = namespace_path(work_root)
    if not path.is_file():
        raise InvalidIdentityError(
            f"the work root at {work_root} has no {NAMESPACE_FILE}; run /session-init to bind "
            "the namespace and repositories before mutating records",
            work_root=str(work_root),
        )
    document = read_json(path, NAMESPACE_FILE, UnsupportedFormatError)
    version = document.get("format")
    if type(version) is not int:
        raise UnsupportedFormatError(
            f"{path} has no integer `format` field; add \"format\": {RECORD_FORMAT_VERSION}",
            path=str(path),
        )
    if version != RECORD_FORMAT_VERSION:
        raise UnsupportedFormatError(
            f"{NAMESPACE_FILE} declares format {version} and this runtime reads "
            f"{RECORD_FORMAT_VERSION}; upgrade session-flow instead of editing the root",
            format=version,
        )
    namespace: Namespace = {
        "format": version,
        "namespace": records.parse_namespace(document.get("namespace")),
        "repositories": records.parse_repositories(document.get("repositories", [])),
    }
    if replacing_allocation:
        return namespace
    setting = allocation.parse_setting(document.get(ALLOCATION_FIELD))
    # `ALLOCATION_FIELD` is "allocation"; a TypedDict needs the literal key.
    return namespace if setting is None else {**namespace, "allocation": setting}


def allocation_binding(work_root: Path, namespace: Namespace) -> RegistryBinding | None:
    """The registry this namespace allocates through, or None for local allocation.

    The checkout's own setting decides when it has one, "local" included. A checkout
    that says nothing follows the binding on a remote's default branch, so a branch
    cut before the binding was recorded still reserves through the registry.
    """
    setting = namespace.get("allocation")  # ALLOCATION_FIELD
    if setting == allocation.LOCAL:
        return None
    if setting is not None:
        # `parse_setting` yields `LOCAL` or a binding, and `LOCAL` was handled above.
        return cast("RegistryBinding", setting)
    return allocation.binding_on_default_branch(work_root, namespace["namespace"], NAMESPACE_FILE)


def validate_bindings(work_root: Path, bindings: list[JSONObject]) -> list[JSONObject]:
    """Check each shared-root repository binding resolves to a plain directory."""
    for binding in bindings:
        # `records.parse_repositories` checked that `name` and `path` are strings.
        raw = Path(work_root) / cast("str", binding["path"])
        if raw.is_symlink():
            raise InvalidIdentityError(
                f"repository binding {binding['name']} points at the symbolic link {raw}; "
                f"record the real path in {NAMESPACE_FILE}",
                binding=binding["name"],
            )
        if not raw.resolve().is_dir():
            raise InvalidIdentityError(
                f"repository binding {binding['name']} resolves to {raw.resolve()}, which is not a "
                f"directory; correct the binding in {NAMESPACE_FILE}",
                binding=binding["name"],
            )
    return list(bindings)


def current_host() -> str:
    return socket.gethostname()


def process_alive(pid: JSONValue) -> bool:
    if type(pid) is not int or pid <= 0:
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def owner_liveness(owner: JSONValue) -> str:
    """Classify the recorded owner. A timestamp is never part of this decision."""
    if not isinstance(owner, dict):
        return "unrecorded"
    if owner.get("host") != current_host():
        return "unknown"
    return "alive" if process_alive(owner.get("pid")) else "gone"


def read_owner(work_root: Path) -> JSONObject | None:
    path = owner_path(work_root)
    if not path.is_file():
        return None
    try:
        owner: JSONValue = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return owner if isinstance(owner, dict) else None


def describe_owner(owner: JSONValue) -> str:
    if not isinstance(owner, dict):
        return "an unrecorded coordinator"
    return "%s on %s (pid %s)" % (
        owner.get("coordinator", "an unnamed coordinator"),
        owner.get("host", "an unnamed host"),
        owner.get("pid", "unknown"),
    )


def ownership_document(coordinator: str) -> Ownership:
    return {
        "host": current_host(),
        "coordinator": coordinator,
        "pid": os.getpid(),
        "token": uuid.uuid4().hex,
        "acquired_at": now_stamp(),
    }


def busy_error(work_root: Path) -> RootBusyError:
    owner = read_owner(work_root)
    liveness = owner_liveness(owner)
    pending = [document["operation"] for document in pending_operations(work_root)]
    return RootBusyError(
        f"the work root is held by {describe_owner(owner)}, whose process is {liveness}; "
        "an expired timestamp never releases the lock, so wait for that coordinator, run "
        "reconcile, or take the lock over explicitly once its owner is gone",
        owner=owner,
        liveness=liveness,
        pending_operations=pending,
    )


def take_over_lock(
    work_root: Path, coordinator: str, takeover: JSONObject, allow_pending: bool = False
) -> Ownership:
    owner = read_owner(work_root)
    liveness = owner_liveness(owner)
    if liveness not in ("gone", "unrecorded"):
        raise busy_error(work_root)
    pending = [document["operation"] for document in pending_operations(work_root)]
    if pending and not allow_pending:
        raise RootBusyError(
            f"the previous coordinator left {len(pending)} prepared operation(s) in the work root; "
            "run reconcile before taking the lock over",
            owner=owner,
            liveness=liveness,
            pending_operations=pending,
        )
    ownership = ownership_document(coordinator)
    ownership["took_over_from"] = owner
    ownership["takeover_reason"] = takeover.get("reason", "the previous owner is gone")
    write_json(owner_path(work_root), ownership)
    return ownership


def acquire_lock(
    work_root: Path,
    coordinator: str,
    takeover: JSONObject | None = None,
    allow_pending: bool = False,
) -> Ownership:
    directory = lock_directory(work_root)
    directory.parent.mkdir(parents=True, exist_ok=True)
    try:
        directory.mkdir()
    except FileExistsError:
        if takeover is None:
            raise busy_error(work_root)
        return take_over_lock(work_root, coordinator, takeover, allow_pending)
    ownership = ownership_document(coordinator)
    write_json(owner_path(work_root), ownership)
    return ownership


def release_lock(work_root: Path, ownership: Ownership) -> None:
    held = read_owner(work_root)
    if held is not None and held.get("token") != ownership.get("token"):
        raise RootBusyError(
            f"the root lock is held by {describe_owner(held)}, not by this coordinator; "
            "only the matching lock may be released",
            owner=held,
        )
    owner_path(work_root).unlink(missing_ok=True)
    try:
        lock_directory(work_root).rmdir()
    except FileNotFoundError:
        return
    except OSError as failure:
        raise RootBusyError(
            f"cannot release the root lock at {lock_directory(work_root)} ({failure.strerror}); "
            "remove the unexpected content inside it and re-run",
            path=str(lock_directory(work_root)),
        ) from failure


@contextmanager
def root_lock(
    work_root: Path,
    coordinator: str,
    takeover: JSONObject | None = None,
    allow_pending: bool = False,
) -> Generator[Ownership, None, None]:
    ownership = acquire_lock(work_root, coordinator, takeover, allow_pending)
    try:
        yield ownership
    finally:
        release_lock(work_root, ownership)


def read_tombstones(work_root: Path) -> TombstoneIndex:
    path = tombstones_path(work_root)
    if not path.is_file():
        return {"format": RECORD_FORMAT_VERSION, "entries": []}
    document = read_json(path, TOMBSTONES_FILE, UnsupportedFormatError)
    entries = document.get("entries")
    if not isinstance(entries, list):
        raise UnsupportedFormatError(
            f"{path} must hold an `entries` list of retired and reserved identities; "
            "repair the allocation index before reserving",
            path=str(path),
        )
    return {"format": document.get("format", RECORD_FORMAT_VERSION), "entries": entries}


def entry_ids(entry: JSONValue) -> list[str]:
    if not isinstance(entry, dict):
        return []
    aliases = entry.get("aliases")
    aliases = aliases if isinstance(aliases, list) else []
    return [value for value in [entry.get("seq")] + list(aliases) if isinstance(value, str)]


def retained_ids(work_root: Path) -> set[str]:
    return {
        "SEQ-" + match.group(1)
        for child in Path(work_root).iterdir()
        if child.is_dir() and (match := ITEM_DIRECTORY_RE.match(child.name))
    }


def taken_ids(work_root: Path) -> set[str]:
    """Every identity this clone can see: stored items, the tombstone index, and items on other refs."""
    taken = retained_ids(work_root) | allocation.ids_on_refs(work_root)
    for entry in read_tombstones(work_root)["entries"]:
        taken.update(entry_ids(entry))
    return taken


def item_number(value: str) -> int | None:
    match = records.ITEM_ID_RE.match(value)
    return int(match.group(1)) if match else None


def highest_taken(work_root: Path) -> int:
    numbers = [number for number in map(item_number, taken_ids(work_root)) if number is not None]
    return max(numbers) if numbers else 0


def next_item_id(work_root: Path) -> str:
    """The next identity as this clone alone sees it. A bound registry may hand out a higher one."""
    return allocation.item_id(highest_taken(work_root) + 1)


def reserve_item_ids(
    work_root: Path, operation_id: str, namespace: Namespace | None = None, count: int = 1
) -> list[str]:
    """Take the next `count` identities durably. A crashed reservation stays taken.

    A namespace bound to a registry takes them there first and in one push, so two clones
    cannot hold the same one and an operation gets all of its identities or none. The
    reservation raises before any local write when the registry cannot be used.
    """
    if count < 1:
        return []
    document = read_tombstones(work_root)
    entry: JSONObject = {"state": "reserved", "operation": operation_id}
    binding = allocation_binding(work_root, namespace) if namespace else None
    highest = highest_taken(work_root) + count
    if binding is not None and namespace is not None:
        registered = allocation.reserve(
            work_root, namespace["namespace"], binding, highest - count, operation_id, count
        )
        highest = registered["highest"]
        entry["registry"] = {
            "remote": registered["remote"],
            "ref": registered["ref"],
            "commit": registered["commit"],
            "attempts": registered["attempts"],
        }
    reserved = [allocation.item_id(number) for number in range(highest - count + 1, highest + 1)]
    stamp = now_stamp()
    document["entries"].extend({**entry, "seq": item_id, "at": stamp} for item_id in reserved)
    write_json(tombstones_path(work_root), document)
    return reserved


def reserve_item_id(work_root: Path, operation_id: str, namespace: Namespace | None = None) -> str:
    return reserve_item_ids(work_root, operation_id, namespace)[0]


def registry_reservation(work_root: Path, item_id: str) -> JSONObject | None:
    """Where a reserved identity was registered, or None for one allocated locally."""
    for entry in reversed(read_tombstones(work_root)["entries"]):
        if isinstance(entry, dict) and entry.get("seq") == item_id:
            registry = entry.get("registry")
            # A `registry` that is not an object (only a hand edit writes one) counts as none.
            return registry if isinstance(registry, dict) else None
    return None


def parse_operation_id(value: JSONValue) -> str:
    if not isinstance(value, str) or not OPERATION_ID_RE.match(value):
        raise InvalidIdentityError(
            f"{value!r} is not an operation identity; supply `operation` as up to 64 characters of "
            "letters, digits, dot, hyphen, or underscore",
            operation=value,
        )
    return value


def operation_path(work_root: Path, operation_id: JSONValue) -> Path:  # validated by parse_operation_id
    return operations_directory(work_root) / (parse_operation_id(operation_id) + ".json")


def load_operation(work_root: Path, operation_id: str) -> JSONObject | None:
    path = operation_path(work_root, operation_id)
    if not path.is_file():
        return None
    return read_json(path, "operation journal entry", RootBusyError)


def pending_operations(work_root: Path) -> list[JSONObject]:
    directory = operations_directory(work_root)
    if not directory.is_dir():
        return []
    pending: list[JSONObject] = []
    for path in sorted(directory.glob("*.json")):
        document = read_json(path, "operation journal entry", RootBusyError)
        if document.get("state") != APPLIED:
            pending.append(document)
    return pending


def replayed_result(work_root: Path, operation_id: str, fingerprint: str) -> ResultObject | None:
    """Return the prior result for a retried operation, or raise on a conflicting reuse."""
    document = load_operation(work_root, operation_id)
    if document is None:
        return None
    if document.get("payload_fingerprint") != fingerprint:
        raise InvalidIdentityError(
            f"operation {operation_id} already exists with a different payload; issue a new "
            "operation identity instead of reusing this one",
            operation=operation_id,
            state=document.get("state"),
        )
    if document.get("state") != APPLIED:
        raise RootBusyError(
            f"operation {operation_id} is prepared but not applied; run reconcile to finish or "
            "abandon it before retrying",
            operation=operation_id,
            state=document.get("state"),
        )
    stored = document.get("result")
    # A stored `result` that is not an object (only a hand edit writes one) replays as empty.
    result: ResultObject = dict(stored) if isinstance(stored, dict) else {}
    result["replayed"] = True
    return result


def block_on_pending(work_root: Path, operation_id: str) -> None:
    blocking = [
        document["operation"]
        for document in pending_operations(work_root)
        if document.get("operation") != operation_id
    ]
    if blocking:
        raise RootBusyError(
            f"the work root has {len(blocking)} prepared operation(s) awaiting recovery "
            f"({', '.join(cast('list[str]', blocking))}); run reconcile before applying another operation",
            pending_operations=blocking,
        )


def require_payload(request: Request) -> JSONObject:
    payload = request.get("input")
    if not isinstance(payload, dict):
        raise InvalidRequestError(
            f"the {request['command']} command needs --input <file> holding a JSON object with "
            "the fields it reads; run `schema <command>` to list them for the commands it covers",
            command=request["command"],
        )
    return payload


def coordinator_name(payload: JSONObject) -> str:
    coordinator = payload.get("coordinator", DEFAULT_COORDINATOR)
    if not isinstance(coordinator, str) or not coordinator:
        raise InvalidRequestError("`coordinator` must be a non-empty string naming the caller")
    return coordinator


def expected_revision(change: JSONObject, seq: str) -> int:
    value = change.get("expect_revision")
    if type(value) is not int:
        raise InvalidRequestError(
            f"the change to {seq} carries no integer `expect_revision`; read the record and send "
            "the revision this operation was built against",
            seq=seq,
        )
    return value


def patch_metadata(metadata: JSONObject, patch: JSONValue) -> JSONObject:
    if patch is None:
        return dict(metadata)
    if not isinstance(patch, dict):
        raise InvalidRequestError("`metadata` must be an object patched over the stored metadata")
    merged = dict(metadata)
    for key, value in patch.items():
        if value is None:
            merged.pop(key, None)
        else:
            merged[key] = value
    return merged


def acting_identity(payload: JSONObject) -> str:
    """Who a change acts as: the payload's `actor`, or the coordinator that sent it."""
    actor = payload.get("actor")
    return actor if isinstance(actor, str) and actor else coordinator_name(payload)


def change_authority(payload: JSONObject, command: str) -> ChangeAuthority:
    """What every planned change is judged against, whichever command carries it."""
    return {
        "command": command,
        "actor": acting_identity(payload),
        "decision_actor": records.named_actor(payload),
        "correction": payload.get("correction"),
    }


def planned_holder(current: Record, patch: JSONObject, authority: ChangeAuthority) -> Record:
    """The record as the claim-holder check sees it: a `claim` command's own claim already placed."""
    if authority["command"] != "claim":
        return current
    return {
        **current,
        "metadata": patch_metadata(current["metadata"], {CLAIM_FIELD: patch.get(CLAIM_FIELD)}),
    }


def check_lifecycle_authority(
    work_root: Path,
    current: Record,
    patch: JSONValue,
    authority: ChangeAuthority,
    judged: Record | None = None,
) -> None:
    """Refuse a lifecycle change the contract forbids, one no claim covers, or an unearned `done`.

    Every planned existing-record mutation passes here, so the
    transition table in `records` governs `transition` as it already governs `revise`.
    A patch that sets no `lifecycle` moves nothing, `captured` to `accepted` legitimately
    precedes a claim, and an unclaimed record leaving a state that takes no claim needs a
    named decision actor rather than a claim. `done` is judged on the stored
    record unless the caller passes the `judged` record its own change would produce.
    """
    if not isinstance(patch, dict) or "lifecycle" not in patch:
        return
    held = records.lifecycle_of(current)
    target = records.validate_lifecycle(patch["lifecycle"])
    try:
        records.check_lifecycle_change(held, target, authority["correction"])
    except InvalidRequestError as illegal:
        raise InvalidIdentityError(
            f"{records.record_name(current['identity'])}: {illegal}",
            seq=current["identity"]["seq"],
            **illegal.detail,
        ) from illegal
    records.require_claim_holder(planned_holder(current, patch, authority), target, authority)
    if target != held and target == records.LIFECYCLE_DONE:
        records.check_completion(work_root, judged or current)


def kept_entries(value: JSONValue) -> list[JSONValue]:
    """The entries a metadata list field already holds. A field that is not a list (only a hand
    edit writes one) is kept as one entry rather than iterated."""
    kept = value or []
    return list(kept) if isinstance(kept, list) else [kept]


def record_correction(metadata: JSONObject, correction: JSONValue) -> JSONObject:
    """Append the correction that accounts for a change, as `revise` records its own."""
    if not correction:
        return metadata
    metadata["corrections"] = kept_entries(metadata.get("corrections")) + [correction]
    return metadata


def text_field(change: JSONObject, field: str, default: str) -> str:
    """A change's `scope` or `body` text, or `default` when it sends none."""
    value = change.get(field, default)
    if not isinstance(value, str):
        raise InvalidRequestError(
            f"`{field}` must be a string; send the {field} text or leave `{field}` out",
            field=field,
        )
    return value


def updated_record(
    current: Record, change: JSONObject, patch: JSONValue, authority: ChangeAuthority
) -> RecordContent:
    metadata = patch_metadata(current["metadata"], patch)
    records.release_retired_claim(records.lifecycle_of(current), metadata)
    updated: RecordContent = {
        "metadata": record_correction(metadata, authority["correction"]),
        "scope": text_field(change, "scope", current["scope"]),
        "body": text_field(change, "body", current["body"]),
    }
    updated["metadata"]["revision"] = records.advance_revision(current, updated)
    return updated


def planned_record(
    current: Record, change: JSONObject, patch: JSONValue, authority: ChangeAuthority
) -> Record:
    """The record a change would leave behind, parsed from the text that would be written."""
    updated = updated_record(current, change, patch, authority)
    return records.parse_record(records.render_record(updated["metadata"], updated["scope"], updated["body"]))


def result_evidence_entry(
    current: Record, evidence: JSONValue, actor: str, recorded_at: JSONValue
) -> JSONObject:
    """The self-attested evidence entry a passing result stands for, bound to the current scope fingerprint."""
    criteria = evidence.get("criteria") if isinstance(evidence, dict) else None
    if not isinstance(evidence, dict) or not isinstance(criteria, str) or not criteria.strip():
        raise InvalidRequestError(
            "`result.evidence` must be an object whose `criteria` is a non-empty string naming what "
            "it supports; `revision`, `environment` and `limitations` are recorded when given. "
            "Add `criteria` or leave `evidence` out"
        )
    return {
        "criteria": criteria,
        "fingerprint": records.scope_fingerprint(current),
        "revision": evidence.get("revision"),
        "environment": evidence.get("environment"),
        "result": "pass",
        "limitations": evidence.get("limitations"),
        "source": records.RESULT_EVIDENCE_SOURCE,
        "actor": actor,
        "recorded_at": recorded_at,
    }


def with_result_evidence(current: Record, patch: JSONObject, actor: str) -> JSONObject:
    """The patch with its result's evidence appended to the entries already recorded."""
    # `record_result` built this patch with a validated result object.
    result = cast("JSONObject", patch[RESULT_FIELD])
    if result.get("evidence") is None:
        return patch
    entry = result_evidence_entry(current, result["evidence"], actor, result["recorded_at"])
    held = kept_entries(current["metadata"].get(records.EVIDENCE_KEY))
    return {**patch, records.EVIDENCE_KEY: held + [entry]}


NOT_ACTIVE_REMEDIES = {
    records.LIFECYCLE_ACCEPTED: "claim the task, which moves it to `active`, and record the result again",
    records.LIFECYCLE_BLOCKED: "transition it to `active` as the claim holder and record the result again",
    records.LIFECYCLE_DONE: "it is already closed, so nothing needs to be done",
}
NOT_ACTIVE_DEFAULT_REMEDY = (
    "it needs acceptance, or a reopening with a correction, before a result can close it"
)


def not_active_reason(identity: Identity, lifecycle: str) -> str:
    remedy = NOT_ACTIVE_REMEDIES.get(lifecycle, NOT_ACTIVE_DEFAULT_REMEDY)
    return (
        f"{records.record_name(identity)} is `{lifecycle}`, not `active`, so the result was recorded "
        f"without evidence and the task did not move; {remedy}"
    )


def settled_patch(
    work_root: Path, current: Record, change: JSONObject, authority: ChangeAuthority
) -> tuple[JSONObject, str | None]:
    """The metadata a recorded result leaves, and why a passing task was not closed.

    Only an `active` task moves, and a record is a task by the path it was addressed
    through, never by its metadata: `passed` closes it when its planned record passes the
    completion gate, `blocked` blocks it, and every other outcome leaves its lifecycle
    alone. A result on any other lifecycle is recorded without evidence and moves nothing.
    """
    # `record_result` built `metadata` as an object carrying a validated `result`.
    patch = cast("JSONObject", change["metadata"])
    if not change.get("task"):
        return patch, None
    outcome = cast("JSONObject", patch[RESULT_FIELD])["outcome"]
    lifecycle = records.lifecycle_of(current)
    if lifecycle != records.LIFECYCLE_ACTIVE:
        return patch, not_active_reason(current["identity"], lifecycle) if outcome == "passed" else None
    if outcome == "blocked":
        return {**patch, "lifecycle": records.LIFECYCLE_BLOCKED}, None
    if outcome != "passed":
        return patch, None
    patch = with_result_evidence(current, patch, authority["actor"])
    closing: JSONObject = {**patch, "lifecycle": records.LIFECYCLE_DONE}
    try:
        records.check_completion(work_root, planned_record(current, change, closing, authority))
    except InapplicableEvidenceError as refusal:
        return patch, str(refusal)
    return closing, None


def transition_patch(current: Record, patch: JSONValue) -> JSONValue:
    """The patch a `transition` may merge: judged against the stored record, helper-owned keys left out."""
    if not isinstance(patch, dict):
        return patch
    records.check_metadata_patch(current["metadata"], patch)
    assignment.check_transition_patch(current["metadata"], patch)
    return {
        key: value
        for key, value in patch.items()
        if key not in records.GUARDED_METADATA and key != assignment.ASSIGNMENT_FIELD
    }


def moves_to_done(patch: JSONValue) -> bool:
    return isinstance(patch, dict) and patch.get("lifecycle") == records.LIFECYCLE_DONE


def plan_existing_record(
    work_root: Path, namespace: Namespace, change: JSONObject, authority: ChangeAuthority
) -> PlannedChange:
    seq = records.parse_item_id(change.get("seq"))
    # `record_path` hands any non-None task to `parse_task_id`, which raises unless it is a string.
    task = cast("str | None", change.get("task"))
    path = record_path(work_root, seq, task)
    current = records.read_record(path)
    records.check_namespace(current["identity"], namespace["namespace"])
    held = current["identity"]["revision"]
    expected = expected_revision(change, seq)
    if held != expected:
        raise StaleRevisionError(
            f"record {seq} is at revision {held} and this operation expected {expected}; "
            "re-read the record and rebuild the change",
            seq=seq,
            held=held,
            expected=expected,
        )
    patch: JSONValue = change.get("metadata")
    not_closed: str | None = None
    judged: Record | None = None
    if authority["command"] == TRANSITION_COMMAND:
        patch = transition_patch(current, patch)
    if authority["command"] == RESULT_COMMAND:
        patch, not_closed = settled_patch(work_root, current, change, authority)
    if authority["command"] == RESULT_COMMAND or moves_to_done(patch):
        judged = planned_record(current, change, patch, authority)
    check_lifecycle_authority(work_root, current, patch, authority, judged)
    updated = updated_record(current, change, patch, authority)
    text = records.render_record(updated["metadata"], updated["scope"], updated["body"])
    planned: PlannedChange = {
        "seq": seq,
        "task": task,
        # `updated_record` just set the revision it got from `advance_revision`.
        "path": path,
        "revision": cast("int", updated["metadata"]["revision"]),
        "before": current_digest(path),
        "after": records.digest(text),
        "content": text,
    }
    return {**planned, "not_closed": not_closed} if not_closed else planned


def new_record_scope(change: JSONObject) -> str:
    scope = change.get("scope")
    if not isinstance(scope, str) or not scope.strip():
        raise InvalidRequestError("a new record needs non-empty `scope` text to bind acceptance to")
    return scope


def plan_new_record(
    work_root: Path, namespace: Namespace, change: JSONObject, seq: str
) -> PlannedChange:
    scope = new_record_scope(change)
    body = text_field(change, "body", "")
    # `record_path` hands any non-None task to `parse_task_id`, which raises unless it is a string.
    task = cast("str | None", change.get("task"))
    path = record_path(work_root, seq, task)
    metadata = records.new_record_metadata(patch_metadata({}, change.get("metadata")))
    metadata.update(
        {
            "format": RECORD_FORMAT_VERSION,
            "namespace": namespace["namespace"],
            "seq": seq,
            "revision": 1,
        }
    )
    if task:
        metadata["task"] = task
    if path.exists():
        raise InvalidIdentityError(
            f"{path} already exists although {seq} was just reserved; reconcile the work root",
            seq=seq,
        )
    text = records.render_record(metadata, scope, body)
    return {
        "seq": seq,
        "task": task,
        "path": path,
        "revision": 1,
        "reserved": seq,
        "before": None,
        "after": records.digest(text),
        "content": text,
    }


def plan_changes(
    work_root: Path,
    namespace: Namespace,
    changes: JSONValue,
    operation_id: str,
    authority: ChangeAuthority,
) -> list[PlannedChange]:
    """Plan every change, reserving the identities of all new records in one step.

    Changes to stored records are checked first, so a refused one costs no identity.
    """
    if not isinstance(changes, list) or not changes:
        raise InvalidRequestError(
            "`changes` must be a non-empty list; an operation that changes nothing is not a transition"
        )
    if not all(isinstance(change, dict) for change in changes):
        raise InvalidRequestError("each entry of `changes` must be an object")
    checked = cast("list[JSONObject]", changes)  # every entry is an object, checked above
    fresh = [change for change in checked if change.get("new")]
    for change in fresh:
        new_record_scope(change)
        text_field(change, "body", "")
    stored = {
        index: plan_existing_record(work_root, namespace, change, authority)
        for index, change in enumerate(checked)
        if not change.get("new")
    }
    addressed = [str(entry["path"]) for entry in stored.values()]
    if len(set(addressed)) != len(addressed):
        raise InvalidRequestError(
            "two changes address the same record; combine them into one change before applying"
        )
    reserved = iter(reserve_item_ids(work_root, operation_id, namespace, len(fresh)))
    return [
        stored[index] if index in stored else plan_new_record(work_root, namespace, change, next(reserved))
        for index, change in enumerate(checked)
    ]


def journal_entry(entry: PlannedChange) -> JSONObject:
    journaled: JSONObject = {
        "seq": entry["seq"],
        "task": entry["task"],
        "path": str(entry["path"]),
        "revision": entry["revision"],
        "before": entry["before"],
        "after": entry["after"],
        "content": entry["content"],
    }
    not_closed = entry.get("not_closed")
    return {**journaled, "not_closed": not_closed} if not_closed else journaled


def write_prepared_operation(
    work_root: Path,
    command: str,
    operation_id: str,
    fingerprint: str,
    payload: JSONObject,
    ownership: Ownership,
    plan: list[PlannedChange],
) -> JSONObject:
    document: JSONObject = {
        "format": RECORD_FORMAT_VERSION,
        "operation": operation_id,
        "command": command,
        "state": PREPARED,
        "payload_fingerprint": fingerprint,
        "provenance": payload.get("provenance"),
        "owner": ownership,
        "prepared_at": now_stamp(),
        "reserved": [reserved for entry in plan if (reserved := entry.get("reserved"))],
        "changes": [journal_entry(entry) for entry in plan],
    }
    write_json(operation_path(work_root, operation_id), document)
    return document


def apply_planned_changes(plan: list[PlannedChange]) -> None:
    for entry in plan:
        Path(entry["path"]).parent.mkdir(parents=True, exist_ok=True)
        write_atomic(Path(entry["path"]), entry["content"])


def with_not_closed(result: ResultObject, entries: list[PlannedChange]) -> ResultObject:
    """The result carrying why a passing task stayed open, when one change says so."""
    reasons = [reason for entry in entries if (reason := entry.get("not_closed"))]
    return {**result, "not_closed": reasons[0]} if reasons else result


def operation_result(
    operation_id: str, namespace: Namespace, plan: list[PlannedChange]
) -> ResultObject:
    result: ResultObject = {
        "operation": operation_id,
        "state": APPLIED,
        "replayed": False,
        "namespace": namespace["namespace"],
        "reserved": [reserved for entry in plan if (reserved := entry.get("reserved"))],
        "records": [
            {
                "seq": entry["seq"],
                "task": entry["task"],
                "path": str(entry["path"]),
                "revision": entry["revision"],
                "before": entry["before"],
                "after": entry["after"],
            }
            for entry in plan
        ],
    }
    return with_not_closed(result, plan)


def with_registrations(work_root: Path, result: ResultObject) -> ResultObject:
    """The result naming the registry commit behind each identity it reserved there."""
    registered = [
        {**registration, "seq": seq}
        for seq, registration in ((seq, registry_reservation(work_root, seq)) for seq in result["reserved"])
        if registration
    ]
    return {**result, ALLOCATION_FIELD: registered} if registered else result


def mark_operation_applied(work_root: Path, document: JSONObject, result: ResultObject) -> JSONObject:
    document["state"] = APPLIED
    document["applied_at"] = now_stamp()
    document["result"] = result
    write_json(operation_path(work_root, document["operation"]), document)
    return document


def regenerate_views(request: Request, touched: set[str] | None = None) -> ResultObject:
    """Refresh generated views. They are replaceable output, never an authority."""
    try:
        from session_flow import views
    except ImportError:
        return {"refreshed": False, "reason": "the views module is not installed in this build"}
    render = getattr(views, "render", None)
    if render is None:
        return {"refreshed": False, "reason": "the views module provides no render handler"}
    try:
        return {"refreshed": True, "render": render(request, touched)}
    except SessionFlowError as failure:
        return {"refreshed": False, "reason": str(failure), "error": failure.as_error()}


def run_git(work_root: Path, arguments: list[str]) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            ["git", "-C", str(work_root)] + arguments,
            capture_output=True,
            text=True,
            check=False,
            timeout=GIT_TIMEOUT,
        )
    except FileNotFoundError:
        return None
    except subprocess.TimeoutExpired:
        return None


def git_failure(reason: str) -> ResultObject:
    return {"committed": False, "reason": reason}


def recovery_command(work_root: Path, message: str, paths: Sequence[str]) -> str:
    base = ["git", "-C", str(work_root), LITERAL_PATHSPECS]
    return (
        shlex.join(base + ["add", "--", *paths])
        + " && "
        + shlex.join(base + ["commit", "-m", message, "--", *paths])
    )


def commit_failure(work_root: Path, message: str, paths: list[str], reason: str) -> ResultObject:
    return {
        **git_failure(reason),
        "paths": paths,
        "command": recovery_command(work_root, message, paths),
    }


def own_paths(work_root: Path, expected: Mapping[str, str]) -> dict[str, tuple[Path, str]]:
    """Map each expected path inside the work root to its path relative to it, in Git's form.

    Local state under `.state/` is ignored by Git and never committed, so it is dropped too.
    """
    root = work_root.resolve()
    inside: dict[str, tuple[Path, str]] = {}
    for path, digest in expected.items():
        candidate = Path(path)
        absolute = candidate if candidate.is_absolute() else root / candidate
        try:
            relative = absolute.parent.resolve().joinpath(absolute.name).relative_to(root)
        except ValueError:
            continue
        if relative.parts[:1] == (STATE_DIRECTORY,):
            continue
        inside[relative.as_posix()] = (absolute, digest)
    return inside


def run_git_retrying(
    work_root: Path, arguments: list[str]
) -> subprocess.CompletedProcess[str] | None:
    """Run git, retrying a few times while another process holds `index.lock`."""
    completed = run_git(work_root, arguments)
    for delay in INDEX_LOCK_RETRY_DELAYS:
        if completed is None or completed.returncode == 0 or "index.lock" not in (completed.stderr or ""):
            break
        time.sleep(delay)
        completed = run_git(work_root, arguments)
    return completed


def commit_expected(work_root: Path, message: str, paths: list[str]) -> ResultObject:
    def failed(reason: str) -> ResultObject:
        return commit_failure(work_root, message, paths, reason)

    staged = run_git_retrying(work_root, [LITERAL_PATHSPECS, "add", "--", *paths])
    if staged is None or staged.returncode != 0:
        return failed("git add failed: " + first_line(staged))
    staged_diff = run_git(work_root, [LITERAL_PATHSPECS, "diff", "--cached", "--quiet", "--", *paths])
    if staged_diff is None:
        return failed("git diff failed: " + first_line(staged_diff))
    if staged_diff.returncode == 0:
        return git_failure("the applied records match the committed ones, so there was nothing to commit")
    arguments = [LITERAL_PATHSPECS, "-c", "commit.gpgsign=false", "commit", "-m", message, "--", *paths]
    committed = run_git_retrying(work_root, arguments)
    if committed is None or committed.returncode != 0:
        return failed("git commit failed: " + first_line(committed))
    head = run_git(work_root, ["rev-parse", "HEAD"])
    return {"committed": True, "commit": head.stdout.strip() if head else None}


def untracked_ignored(work_root: Path, paths: list[str]) -> set[str] | None:
    """The paths Git neither tracks nor accepts for `add` because a .gitignore rule matches them."""
    listed = run_git(
        work_root,
        [LITERAL_PATHSPECS, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--", *paths],
    )
    if listed is None or listed.returncode != 0:
        return None
    return set(filter(None, listed.stdout.split("\0")))


def commit_work_root(work_root: Path, message: str, expected: Mapping[str, str]) -> ResultObject:
    """Commit exactly the expected paths inside the work root, and only while they hold what was written.

    `expected` maps an absolute path to the digest of the content the operation wrote there.
    Paths outside the work root are dropped, and so are untracked paths a .gitignore rule
    matches, which `git add` refuses. History belongs to Git, not to this runtime.
    """
    reason = unversioned_reason(work_root, git_toplevel(work_root))
    if reason is not None:
        return git_failure(
            f"the work root {reason}, so this transition is not versioned and backup and "
            "restore are unavailable"
        )
    owned = own_paths(work_root, expected)
    if not owned:
        return git_failure(
            "the operation wrote no path inside the work root, so there was nothing to commit"
        )
    ignored = untracked_ignored(work_root, sorted(owned))
    if ignored is None:
        return git_failure("git ls-files failed, so no path was staged; check the repository and re-run")
    paths = sorted(set(owned) - ignored)
    if not paths:
        return git_failure(
            "every path the operation wrote is untracked and ignored by Git, so there was nothing left to commit"
        )
    changed = [path for path in paths if current_digest(owned[path][0]) != owned[path][1]]
    if changed:
        return {
            **commit_failure(
                work_root,
                message,
                paths,
                "these files changed after the operation wrote them, so nothing was committed; "
                "review the changed files, then run the command to commit all of the operation's "
                "files as they are now",
            ),
            "changed": changed,
        }
    return commit_expected(work_root, message, paths)


def change_digests(entries: Sequence[Mapping[str, object]]) -> dict[str, str]:
    """The path and written digest of each plan or journal entry."""
    return {str(entry["path"]): str(entry["after"]) for entry in entries}


def written_views(views_result: ResultObject) -> dict[str, str]:
    render: ResultObject = views_result.get("render") or {}
    written: list[ResultObject] = render.get("written", [])
    return {entry["path"]: entry["digest"] for entry in written}


def touched_items(entries: Sequence[Mapping[str, object]]) -> set[str]:
    return {str(entry["seq"]) for entry in entries}


def first_line(completed: subprocess.CompletedProcess[str] | None) -> str:
    if completed is None:
        return "git is not installed or did not answer in time"
    text = (completed.stderr or completed.stdout or "").strip().splitlines()
    return text[0] if text else "no diagnostic"


def commit_operation(
    request: Request,
    work_root: Path,
    namespace: Namespace,
    command: str,
    document: JSONObject,
    plan: list[PlannedChange],
) -> ResultObject:
    """Replace the records, mark the operation applied, refresh the views, commit the root."""
    # `write_prepared_operation` stored the operation identity `apply_operation` validated.
    operation_id = cast("str", document["operation"])
    apply_planned_changes(plan)
    result = with_registrations(work_root, operation_result(operation_id, namespace, plan))
    mark_operation_applied(work_root, document, result)
    result["views"] = regenerate_views(request, touched_items(plan))
    expected = {**change_digests(plan), **written_views(result["views"])}
    result["commit"] = commit_work_root(work_root, f"session-flow: {command} {operation_id}", expected)
    document["views"], document["commit"] = result["views"], result["commit"]
    write_json(operation_path(work_root, operation_id), document)
    return result


def run_operation(
    request: Request,
    payload: JSONObject,
    command: str,
    operation_id: str,
    fingerprint: str,
    changes: JSONValue,
    ownership: Ownership,
) -> ResultObject:
    work_root = resolved_work_root(request)
    namespace = read_namespace(work_root)
    validate_bindings(work_root, namespace["repositories"])
    replayed = replayed_result(work_root, operation_id, fingerprint)
    if replayed is not None:
        return replayed
    block_on_pending(work_root, operation_id)
    plan = plan_changes(
        work_root, namespace, changes, operation_id, change_authority(payload, command)
    )
    document = write_prepared_operation(
        work_root, command, operation_id, fingerprint, payload, ownership, plan
    )
    return commit_operation(request, work_root, namespace, command, document, plan)


def requested_takeover(payload: JSONObject) -> JSONObject | None:
    takeover = payload.get("takeover")
    if takeover is None or isinstance(takeover, dict):
        return takeover
    raise InvalidRequestError(
        "`takeover` must be an object naming the `reason` the previous coordinator is gone"
    )


def apply_operation(
    request: Request, payload: JSONObject, command: str, changes: JSONValue = None
) -> ResultObject:
    """Run one mutation in the documented order, under the root lock."""
    work_root = resolved_work_root(request)
    operation_id = parse_operation_id(payload.get("operation"))
    fingerprint = records.digest(payload)
    replayed = replayed_result(work_root, operation_id, fingerprint)
    if replayed is not None:
        return replayed
    requested = payload.get("changes") if changes is None else changes
    with root_lock(work_root, coordinator_name(payload), requested_takeover(payload)) as ownership:
        return run_operation(
            request, payload, command, operation_id, fingerprint, requested, ownership
        )


OPERATION_KEYS = records.OPERATION_KEYS
TRANSITION_KEYS = records.TRANSITION_KEYS
ASSIGNMENT_KEYS = records.ASSIGNMENT_KEYS
CLAIM_KEYS = records.CLAIM_KEYS
RESULT_KEYS = records.RESULT_KEYS


def with_operation_id(payload: JSONObject) -> JSONObject:
    """The payload with a generated `op-<uuid4>` identity when it names none."""
    if "operation" in payload:
        return payload
    return {**payload, "operation": f"op-{uuid.uuid4()}"}


def require_command_payload(request: Request, valid: frozenset[str]) -> JSONObject:
    """Validate the payload's keys, then fix its operation identity before any digest is taken."""
    payload = require_payload(request)
    records.check_payload_keys(payload, request["command"], valid)
    return with_operation_id(payload)


def transition(request: Request) -> ResultObject:
    payload = require_command_payload(request, TRANSITION_KEYS)
    check_transition_widening(request, payload)
    return apply_operation(request, payload, "transition")


def check_transition_widening(request: Request, payload: JSONObject) -> None:
    """Judge each `allowed_paths` edit of an existing record as `revise` judges one.

    The record is read as stored now. If that is not the revision the change expects, planning
    refuses the change as `stale-revision` before anything is written, so a judgement made on other
    content never decides a write.
    """
    changes = payload.get("changes")
    if not isinstance(changes, list):
        return
    work_root = Path(request["work_root"])
    for change in changes:
        if not isinstance(change, dict) or change.get("new"):
            continue
        metadata = change.get("metadata")
        if not isinstance(metadata, dict) or ALLOWED_PATHS_FIELD not in metadata:
            continue
        # `record_path` hands any non-None task to `parse_task_id`, which raises unless it is a string.
        task = cast("str | None", change.get("task"))
        path = record_path(work_root, records.parse_item_id(change.get("seq")), task)
        current = records.read_record(path)
        widened: JSONObject = {**current["metadata"], ALLOWED_PATHS_FIELD: metadata[ALLOWED_PATHS_FIELD]}
        updated: Record = {**current, "metadata": widened}
        policy.check_widening(request, current, updated, payload.get("correction"))


def record_target(request: Request, payload: JSONObject) -> RecordTarget:
    seq = payload.get("seq", request.get("seq"))
    task = payload.get("task", request.get("task"))
    # `record_path` hands any non-None task to `parse_task_id`, which raises unless it is a string.
    return {"seq": records.parse_item_id(seq), "task": cast("str | None", task)}


def target_name(target: RecordTarget) -> str:
    """The `SEQ` or `SEQ/TASK` name of a target; `record_name` reads only these two fields."""
    return records.record_name(cast("Identity", target))


def claimed_actor(payload: JSONObject) -> str:
    actor = payload.get("actor")
    if not isinstance(actor, str) or not actor:
        raise InvalidRequestError("`actor` must name the agent or session taking this assignment")
    return actor


def parse_prerequisite(value: JSONValue, holder: str) -> tuple[str, str | None]:
    """Split one `depends_on` entry into its item and optional task identity."""
    if not isinstance(value, str):
        raise InvalidIdentityError(
            f"{holder} declares the prerequisite {value!r}, which is not an identity; write each "
            f"`{DEPENDS_FIELD}` entry as SEQ-NNN or SEQ-NNN/TASK",
            seq=holder,
            prerequisite=value,
        )
    seq, _, task = value.partition("/")
    return records.parse_item_id(seq), records.parse_task_id(task) if task else None


def declared_prerequisites(record: Record, holder: str) -> list[str]:
    """The `depends_on` entries a record names, normalized to full identities."""
    declared = record["metadata"].get(DEPENDS_FIELD)
    if declared is None:
        return []
    if not isinstance(declared, list):
        raise InvalidIdentityError(
            f"{holder} carries a `{DEPENDS_FIELD}` that is not a list; name the prerequisite "
            "identities it waits on, or remove the field",
            seq=holder,
        )
    return [
        target_name({"seq": seq, "task": task})
        for seq, task in (parse_prerequisite(entry, holder) for entry in declared)
    ]


def prerequisite_record(work_root: Path, name: str, holder: str) -> Record:
    """The record one prerequisite names, or a refusal that it names nothing at all."""
    seq, task = parse_prerequisite(name, holder)
    path = record_path(work_root, seq, task)
    if not Path(path).is_file():
        raise InvalidIdentityError(
            f"{holder} depends on {name}, and no record exists at {path}; capture that work item "
            f"or correct the `{DEPENDS_FIELD}` entry, because the runtime never guesses which "
            "identity was meant",
            seq=seq,
            prerequisite=name,
        )
    return records.read_record(path)


def prerequisite_closure(
    work_root: Path, holder: str, record: Record
) -> tuple[dict[str, list[str]], dict[str, Record]]:
    """Every prerequisite reachable from a record: its edges, and the records it reaches.

    The visited set bounds the walk over a well-formed graph and the depth bounds it
    over a malformed one, so a cycle is reported rather than recursed into.
    """
    edges = {holder: declared_prerequisites(record, holder)}
    reached: dict[str, Record] = {}
    pending = [(name, 1) for name in edges[holder]]
    while pending:
        name, depth = pending.pop()
        if depth > MAX_PREREQUISITE_DEPTH:
            raise InvalidIdentityError(
                f"the prerequisites of {holder} run deeper than {MAX_PREREQUISITE_DEPTH} records "
                f"at {name}; flatten the `{DEPENDS_FIELD}` chain before claiming it",
                seq=holder,
                prerequisite=name,
            )
        if name in edges:
            continue
        reached[name] = prerequisite_record(work_root, name, holder)
        edges[name] = declared_prerequisites(reached[name], name)
        pending.extend((further, depth + 1) for further in edges[name])
    return edges, reached


def cyclic_prerequisites(edges: dict[str, list[str]]) -> list[str]:
    """The identities no ordering satisfies: what is left once every settled one is removed."""
    remaining = {name: set(entries) for name, entries in edges.items()}
    while remaining:
        settled = {name for name, entries in remaining.items() if not entries}
        if not settled:
            return sorted(remaining)
        remaining = {
            name: entries - settled for name, entries in remaining.items() if name not in settled
        }
    return []


def check_prerequisites(work_root: Path, holder: str, record: Record) -> None:
    """Refuse a claim whose declared prerequisites are unknown, cyclic, or unfinished."""
    edges, reached = prerequisite_closure(work_root, holder, record)
    cyclic = cyclic_prerequisites(edges)
    if cyclic:
        raise InvalidIdentityError(
            f"the prerequisites of {holder} close on themselves ({', '.join(cyclic)}); break the "
            f"cycle by removing one `{DEPENDS_FIELD}` entry, because no order satisfies all of them",
            seq=holder,
            cycle=cyclic,
        )
    unfinished = sorted(
        name
        for name, prerequisite in reached.items()
        if records.lifecycle_of(prerequisite) != records.LIFECYCLE_DONE
    )
    if unfinished:
        raise InvalidRequestError(
            f"{holder} depends on {len(unfinished)} record(s) that are not done "
            f"({', '.join(unfinished)}); complete them before claiming this work, or drop the "
            f"`{DEPENDS_FIELD}` entries that no longer hold",
            seq=holder,
            unmet=unfinished,
        )


def normalized_scope(value: object) -> str:
    """One `allowed_paths` entry as a comparable path, so `./src/a`, `src/a/` and `src/a/**` agree."""
    text = str(value).strip()
    if text.endswith(GLOB_SUFFIX):
        text = text[: -len(GLOB_SUFFIX)]
    return posixpath.normpath(text.replace("\\", "/") or ".")


def scopes_overlap(one: str, other: str) -> bool:
    """One path covers the other when they are equal or one is a directory prefix of it."""
    return one == other or one.startswith(other + "/") or other.startswith(one + "/")


def claim_scopes(claim: JSONObject) -> list[str]:
    entries = claim.get(ALLOWED_PATHS_FIELD)
    return [normalized_scope(entry) for entry in entries] if isinstance(entries, list) else []


def shared_scopes(scopes: list[str], held: list[str]) -> list[str]:
    return sorted({one for one in scopes for other in held if scopes_overlap(one, other)})


def live_claim(record: Record) -> JSONObject | None:
    """The claim still bounding a record's work, or None once it is closed or reported."""
    claim = record["metadata"].get(CLAIM_FIELD)
    if not isinstance(claim, dict):
        return None
    if record["metadata"].get(RESULT_FIELD) is not None:
        return None
    if records.lifecycle_of(record) in records.CLOSED_LIFECYCLES:
        return None
    return claim


def stored_record_paths(work_root: Path) -> list[Path]:
    """Every record file under the work root. A leading underscore marks a generated view."""
    paths: list[Path] = []
    for directory in sorted(Path(work_root).iterdir()):
        if not (directory.is_dir() and ITEM_DIRECTORY_RE.match(directory.name)):
            continue
        paths.append(directory / records.INTENT_FILE)
        paths.extend(
            sorted(
                path
                for path in (directory / records.TASKS_DIRECTORY).glob("*.md")
                if not path.name.startswith(records.TASK_VIEW_PREFIX)
            )
        )
    return [path for path in paths if path.is_file()]


def conflicting_claim(
    work_root: Path, held_by: Path, actor: str, scopes: list[str]
) -> tuple[str, JSONObject, list[str]] | None:
    """The first live claim of another actor whose write scope this one would overlap.

    A work root holds tens of items, so every record is read rather than kept in an
    index that would then have to stay coherent with them.
    """
    held = Path(held_by).resolve()
    for path in stored_record_paths(work_root):
        if path.resolve() == held:
            continue
        record = records.read_record(path)
        claim = live_claim(record)
        if claim is None or claim.get("actor") == actor:
            continue
        shared = shared_scopes(scopes, claim_scopes(claim))
        if shared:
            return records.record_name(record["identity"]), claim, shared
    return None


def requested_scopes(payload: JSONObject) -> list[str]:
    """The write scope a claim declares, normalized for comparison."""
    entries = payload.get(ALLOWED_PATHS_FIELD, [])
    if not isinstance(entries, list) or any(not isinstance(entry, str) for entry in entries):
        raise InvalidRequestError(
            f"`{ALLOWED_PATHS_FIELD}` must be a list of paths this claim may write; omit it to "
            "declare no write scope of its own",
            allowed_paths=entries,
        )
    return [normalized_scope(entry) for entry in entries]


def check_write_scope(work_root: Path, path: Path, payload: JSONObject, actor: str) -> None:
    """Refuse a claim whose write scope overlaps one another actor already holds."""
    conflict = conflicting_claim(work_root, path, actor, requested_scopes(payload))
    if conflict is None:
        return
    name, claim, shared = conflict
    raise InvalidRequestError(
        f"{name} is claimed by {claim.get('actor')} over {', '.join(shared)}, which this claim "
        "would write too; wait for that claim's result, or narrow one of the two "
        f"`{ALLOWED_PATHS_FIELD}` so the two scopes are disjoint",
        holder=claim.get("actor"),
        overlapping=shared,
    )


def takeover_authority(payload: JSONObject) -> Decision | None:
    """The validated authority that reassigns a held claim, or None when none is offered.

    A takeover is a decision like any other, so it carries the same provenance an
    acceptance does rather than a shape of its own.
    """
    offered = payload.get(TAKEOVER_FIELD)
    if offered is None:
        return None
    return records.require_authority(offered, f"a `{TAKEOVER_FIELD}`")


def require_applicable_acceptance(current: Record, target: RecordTarget) -> None:
    status = records.acceptance_status(current)
    if status["applies"]:
        return
    raise MissingAuthorityError(
        f"{target_name(target)} cannot be claimed: {status['reason']}. Accept the record, "
        "or record a same-meaning decision, then claim it",
        seq=target["seq"],
    )


CLAIMABLE_LIFECYCLES = (
    records.LIFECYCLE_ACCEPTED,
    records.LIFECYCLE_ACTIVE,
    records.LIFECYCLE_BLOCKED,
)


def require_claimable_lifecycle(current: Record, target: RecordTarget) -> None:
    lifecycle = records.lifecycle_of(current)
    if lifecycle in CLAIMABLE_LIFECYCLES:
        return
    raise MissingAuthorityError(
        f"{target_name(target)} is `{lifecycle}` and cannot be claimed; only an `accepted`, "
        "`active` or `blocked` record takes a claim. Accept it, or reopen it with a correction, "
        "then claim it",
        seq=target["seq"],
        lifecycle=lifecycle,
    )


def claim_change(
    work_root: Path,
    current: Record,
    payload: JSONObject,
    target: RecordTarget,
    coordinator: str,
    request: Request | None = None,
) -> JSONObject:
    """Plan one bounded assignment, refusing it while another claim or a prerequisite stands.

    `allowed_paths` bounds this claim against the other live claims and nothing more.
    The runtime never sees an agent's file writes, so it enforces disjointness between
    concurrent claims, not that the claiming agent writes only where it said it would:
    a claim whose paths are accepted here is not a guarantee of containment.
    """
    actor = claimed_actor(payload)
    held = current["metadata"].get(CLAIM_FIELD)
    takeover = takeover_authority(payload)
    if isinstance(held, dict) and held.get("actor") != actor and takeover is None:
        raise MissingAuthorityError(
            f"{target_name(target)} is claimed by {held.get('actor')}; record that claim's "
            "result, or supply `takeover_claim` with the authority that reassigns it",
            actor=held.get("actor"),
        )
    require_applicable_acceptance(current, target)
    require_claimable_lifecycle(current, target)
    check_prerequisites(work_root, target_name(target), current)
    check_write_scope(work_root, record_path(work_root, target["seq"], target["task"]), payload, actor)
    stamp = None
    if request is not None:
        # `check_claim` reads only the `seq` of its target and its name.
        stamp = policy.check_claim(
            request, policy.goal_policy(request), current, cast("Identity", target), payload
        )
    claim: JSONObject = {
        "actor": actor,
        "coordinator": coordinator,
        "host": current_host(),
        "claimed_at": payload.get("claimed_at", now_stamp()),
        ALLOWED_PATHS_FIELD: payload.get(ALLOWED_PATHS_FIELD, []),
    }
    if stamp is not None:
        claim[policy.CLAIM_POLICY_FIELD] = stamp
    if takeover is not None:
        claim["reassigned_from"] = held.get("actor") if isinstance(held, dict) else None
        # A `Decision` holds only JSON values; a TypedDict is not a `JSONValue` to the checker.
        claim[TAKEOVER_RECORD_FIELD] = cast("JSONObject", takeover)
    patch: JSONObject = {CLAIM_FIELD: claim}
    if records.lifecycle_of(current) == records.LIFECYCLE_ACCEPTED:
        patch["lifecycle"] = records.LIFECYCLE_ACTIVE
    if current["metadata"].get(RESULT_FIELD) is not None:
        patch[RESULT_FIELD] = None
    return {
        "seq": target["seq"],
        "task": target["task"],
        "expect_revision": payload.get("expect_revision"),
        "metadata": patch,
    }


def claim(request: Request) -> ResultObject:
    """Record a bounded assignment and start the work: an `accepted` record becomes `active`.

    A record that is already `active` keeps its lifecycle. The claim and the move to
    `active` are one operation, and nothing is scheduled.

    The operation identity is judged first: an assignment this operation already made
    is returned rather than validated again, and reusing its identity for another one
    is refused before any prerequisite or write scope is read.
    """
    payload = require_command_payload(request, CLAIM_KEYS)
    work_root = resolved_work_root(request)
    replayed = replayed_result(
        work_root, parse_operation_id(payload.get("operation")), records.digest(payload)
    )
    if replayed is not None:
        return replayed
    target = record_target(request, payload)
    current = records.read_record(record_path(work_root, target["seq"], target["task"]))
    policy.goal_policy(request)
    change = claim_change(work_root, current, payload, target, coordinator_name(payload), request)
    return apply_operation(request, payload, "claim", [change])


def validate_outcome(result: JSONValue) -> JSONObject:
    if not isinstance(result, dict):
        raise InvalidRequestError("`result` must be an object naming the outcome of the claimed work")
    outcome = result.get("outcome")
    if outcome not in RESULT_OUTCOMES:
        raise InvalidRequestError(
            f"{outcome!r} is not a task outcome; use one of {', '.join(RESULT_OUTCOMES)}",
            outcome=outcome,
        )
    return dict(result, recorded_at=result.get("recorded_at", now_stamp()))


def record_result(request: Request) -> ResultObject:
    """Record a claimed task's own result, and settle the task from it in the same operation.

    On a task, `passed` appends an evidence entry built from `result.evidence` and moves it
    to `done` when the planned record passes the completion gate; a refusal still records
    the result and evidence, leaves the task `active`, and returns the reason as
    `not_closed`. `blocked` moves the task to `blocked`; `failed` and `unknown` leave its
    lifecycle alone. A result recorded on an item never changes its lifecycle.
    """
    payload = require_command_payload(request, RESULT_KEYS)
    work_root = resolved_work_root(request)
    target = record_target(request, payload)
    current = records.read_record(record_path(work_root, target["seq"], target["task"]))
    held = current["metadata"].get(CLAIM_FIELD)
    name = target_name(target)
    if not isinstance(held, dict):
        raise MissingAuthorityError(
            f"{name} carries no claim; claim the assignment before recording its result",
            seq=target["seq"],
        )
    actor = claimed_actor(payload)
    if held.get("actor") != actor:
        raise MissingAuthorityError(
            f"{name} is claimed by {held.get('actor')}, not by {actor}; only the claiming "
            "actor records its result",
            actor=held.get("actor"),
        )
    change: JSONObject = {
        "seq": target["seq"],
        "task": target["task"],
        "expect_revision": payload.get("expect_revision"),
        "metadata": {RESULT_FIELD: validate_outcome(payload.get("result"))},
    }
    return apply_operation(request, payload, RESULT_COMMAND, [change])


def current_digest(path: Path | str) -> str | None:
    candidate = Path(path)
    if not candidate.is_file():
        return None
    with candidate.open(encoding="utf-8", newline="") as handle:
        return records.digest(handle.read())


RECORD_WRITE_KEYS: dict[str, frozenset[str]] = {
    "capture": records.CAPTURE_KEYS,
    "revise": records.REVISE_KEYS,
    "accept": records.ACCEPT_KEYS,
}
UNREADABLE_FILE = (OSError, UnicodeDecodeError)


def refresh_written_views(request: Request, seq: str) -> ResultObject:
    try:
        return regenerate_views(request, {seq})
    except UNREADABLE_FILE as failure:
        return {
            "refreshed": False,
            "reason": f"the record was written but its views could not be refreshed ({failure}); "
            "fix the unreadable file and run render",
        }


def commit_written_record(work_root: Path, message: str, expected: Mapping[str, str]) -> ResultObject:
    try:
        return commit_work_root(work_root, message, expected)
    except UNREADABLE_FILE as failure:
        return git_failure(
            f"the record was written but a file could not be read for the commit ({failure}); "
            "fix the unreadable file and commit the record by hand"
        )


def locked_record_write(request: Request, handler: Handler) -> ResultObject:
    """Run a records handler under the root lock, then render and commit its record and views."""
    command = request["command"]
    payload = records.require_payload(request, command)
    records.check_payload_keys(payload, command, RECORD_WRITE_KEYS[command])
    work_root = resolved_work_root(request)
    with root_lock(work_root, coordinator_name(payload), requested_takeover(payload)):
        result = handler(request)
        identity = result["identity"]
        result["views"] = refresh_written_views(request, identity["seq"])
        expected = {result["path"]: result["digest"], **written_views(result["views"])}
        message = f"session-flow: {command} {records.record_name(identity)}"
        result["commit"] = commit_written_record(work_root, message, expected)
    return result


def input_object(request: Request) -> JSONObject:
    """The request's `--input` when it is an object, else an empty one: these commands need none."""
    supplied = request.get("input")
    return supplied if isinstance(supplied, dict) else {}


def render(request: Request) -> ResultObject:
    """Write the generated views under the root lock, so a render never races a mutation."""
    from session_flow import views

    payload = input_object(request)
    work_root = resolved_work_root(request)
    with root_lock(work_root, coordinator_name(payload), requested_takeover(payload)):
        return views.render(request)


def capture(request: Request) -> ResultObject:
    return locked_record_write(request, records.capture)


def revise(request: Request) -> ResultObject:
    return locked_record_write(request, records.revise)


def accept(request: Request) -> ResultObject:
    return locked_record_write(request, records.accept)


def newline_normalised_digest(path: Path | str) -> str | None:
    """The digest of the file's text with line endings translated, as older journals recorded it."""
    candidate = Path(path)
    if not candidate.is_file():
        return None
    return records.digest(candidate.read_text(encoding="utf-8"))


def change_state(change: JSONObject) -> JSONObject:
    """Classify one journalled change against the file that is on disk now.

    A journal from an older version holds the digest of the newline-translated text, so either form matches.
    """
    # defect: a journal entry whose `path` is not text (only a hand edit writes one) raises here.
    path = cast("str", change.get("path"))
    held = current_digest(path)
    held_forms = {held, newline_normalised_digest(path)}
    report: JSONObject = {"path": path, "seq": change.get("seq"), "task": change.get("task")}
    if change.get("after") in held_forms:
        return dict(report, state=APPLIED)
    if change.get("before") not in held_forms:
        return dict(
            report,
            state=DIVERGED,
            reason="the file matches neither the recorded before nor the recorded after content, "
            "so something outside this runtime changed it; compare it with the journal by hand",
            expected=change.get("before"),
            found=held,
        )
    if not isinstance(change.get("content"), str):
        return dict(
            report,
            state=DIVERGED,
            reason="the journal entry carries no rendered content to finish this change with; "
            "rebuild the operation instead of recovering it",
            expected=change.get("before"),
            found=held,
        )
    return dict(report, state=PENDING)


def finish_change(change: JSONObject) -> None:
    # `change_state` only calls this for a pending change, whose `path` it read as text and whose
    # `content` it checked is text.
    path = Path(cast("str", change["path"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, cast("str", change["content"]))


def journalled_changes(document: JSONObject) -> list[JSONObject]:
    """The `changes` a journal entry lists. The runtime wrote them as objects."""
    # defect: a journal whose `changes` is not a list of objects (only a hand edit writes one)
    # raises later instead of being refused by name.
    return cast("list[JSONObject]", document.get("changes") or [])


def recovered_result(document: JSONObject, namespace: Namespace) -> ResultObject:
    changes = journalled_changes(document)
    result: ResultObject = {
        "operation": document.get("operation"),
        "state": APPLIED,
        "replayed": False,
        "recovered": True,
        "namespace": namespace["namespace"],
        "reserved": document.get("reserved", []),
        "records": [
            {field: change.get(field) for field in ("seq", "task", "path", "revision", "before", "after")}
            for change in changes
        ],
    }
    # `with_not_closed` reads only `not_closed`, which a journal entry carries as it does a plan.
    return with_not_closed(result, cast("list[PlannedChange]", changes))


def reconcile_operation(work_root: Path, namespace: Namespace, document: JSONObject) -> ResultObject:
    """Finish one prepared operation, or leave it untouched and explicitly blocked."""
    operation_id = document.get("operation")
    changes = journalled_changes(document)
    states = [change_state(change) for change in changes]
    if any(state["state"] == DIVERGED for state in states):
        return {"operation": operation_id, "state": BLOCKED, "changes": states}
    for change, state in zip(changes, states):
        if state["state"] == PENDING:
            finish_change(change)
    result = recovered_result(document, namespace)
    mark_operation_applied(work_root, document, result)
    return {"operation": operation_id, "state": RESOLVED, "changes": states, "result": result}


def unwritten_reservations(work_root: Path) -> list[str]:
    """Identities that were reserved but whose record was never written. They stay taken."""
    retained = retained_ids(work_root)
    return sorted(
        {
            seq
            for entry in read_tombstones(work_root)["entries"]
            if isinstance(entry, dict)
            and entry.get("state") == "reserved"
            and isinstance(seq := entry.get("seq"), str)
            and seq not in retained
        }
    )


def reconcile(request: Request) -> ResultObject:
    """Finish or explicitly block each prepared operation. It repeats no external effect."""
    payload = input_object(request)
    work_root = resolved_work_root(request)
    namespace = read_namespace(work_root)
    validate_bindings(work_root, namespace["repositories"])
    takeover: JSONObject = requested_takeover(payload) or {"reason": "recovering prepared operations"}
    with root_lock(work_root, coordinator_name(payload), takeover, allow_pending=True):
        documents = pending_operations(work_root)
        operations = [reconcile_operation(work_root, namespace, document) for document in documents]
        blocked = [entry["operation"] for entry in operations if entry["state"] == BLOCKED]
        changes = [change for document in documents for change in journalled_changes(document)]
        views = regenerate_views(request, touched_items(changes))
        commit = (
            git_failure(
                "reconciliation is blocked on unexplained divergence, so nothing was committed; "
                "resolve the named files and run reconcile again"
            )
            if blocked
            else commit_work_root(
                work_root,
                f"session-flow: reconcile {len(operations)} operation(s)",
                {**change_digests(changes), **written_views(views)},
            )
        )
        return {
            "state": BLOCKED if blocked else RESOLVED,
            "operations": operations,
            "resolved": [entry["operation"] for entry in operations if entry["state"] == RESOLVED],
            "blocked": blocked,
            "reserved": unwritten_reservations(work_root),
            "views": views,
            "commit": commit,
        }


def git_toplevel(work_root: Path) -> str | None:
    completed = run_git(work_root, ["rev-parse", "--show-toplevel"])
    if completed is None or completed.returncode != 0:
        return None
    return completed.stdout.strip()


def git_value(work_root: Path, arguments: list[str]) -> str | None:
    completed = run_git(work_root, arguments)
    if completed is None or completed.returncode != 0:
        return None
    return completed.stdout.strip()


def unversioned_reason(work_root: Path, toplevel: str | None) -> str | None:
    """Why the work root has no history of its own, or None when something versions it.

    `git rev-parse --show-toplevel` answers for the nearest enclosing repository, so a
    gitignored root nested in a tracked one would otherwise read as versioned and send
    every Git operation to a repository that holds none of the records.
    """
    if toplevel is None:
        return "is not a Git repository"
    if os.path.realpath(toplevel) == os.path.realpath(str(work_root)):
        return None
    if not ignored_by_enclosing(work_root):
        return None
    return f"is ignored by the enclosing repository at {toplevel}, which tracks nothing in it"


def require_versioned_root(work_root: Path, command: str) -> str:
    toplevel = git_toplevel(work_root)
    reason = unversioned_reason(work_root, toplevel)
    if reason is not None:
        raise InvalidIdentityError(
            f"the work root at {work_root} {reason}, so {command} is unavailable; "
            f"run `git -C {work_root} init -b main` and commit the records, or restore the root "
            "from the repository that already holds them",
            work_root=str(work_root),
        )
    # `unversioned_reason` names a missing top level, so a root that passed has one.
    return cast("str", toplevel)


def parse_remote_name(value: JSONValue) -> str:
    if value is None:
        return DEFAULT_REMOTE
    if not isinstance(value, str) or not REMOTE_NAME_RE.match(value):
        raise InvalidRequestError(
            f"{value!r} is not a Git remote name; pass `remote` as the configured remote, "
            f"or omit it to use {DEFAULT_REMOTE}",
            remote=value,
        )
    return value


def remote_url(work_root: Path, remote: str) -> str:
    url = git_value(work_root, ["remote", "get-url", remote])
    if url is None:
        raise InvalidIdentityError(
            f"the work root at {work_root} has no Git remote named {remote}; add it with "
            f"`git -C {work_root} remote add {remote} <url>` before backing up",
            remote=remote,
        )
    return url


def uncommitted_paths(work_root: Path) -> list[str]:
    completed = run_git(work_root, ["status", "--porcelain", "--", "."])
    if completed is None or completed.returncode != 0:
        raise InvalidIdentityError(
            f"cannot read the Git status of {work_root} ({first_line(completed)}); repair the "
            "repository before backing it up",
            work_root=str(work_root),
        )
    return [line[3:] for line in completed.stdout.splitlines() if line.strip()]


def backup_reason(
    pushed: subprocess.CompletedProcess[str] | None, outstanding: list[str]
) -> str | None:
    if pushed is None or pushed.returncode != 0:
        return "git push failed: " + first_line(pushed)
    if outstanding:
        return (
            f"{len(outstanding)} path(s) are not committed, so this backup does not carry them; "
            "apply them through a transition and back up again"
        )
    return None


def backup(request: Request) -> ResultObject:
    """Verify the configured remote and push. It defines no archive format of its own."""
    payload = input_object(request)
    work_root = resolved_work_root(request)
    require_versioned_root(work_root, "backup")
    remote = parse_remote_name(payload.get("remote"))
    url = remote_url(work_root, remote)
    branch = git_value(work_root, ["symbolic-ref", "--quiet", "--short", "HEAD"])
    if not branch:
        raise InvalidIdentityError(
            f"the work root at {work_root} has a detached HEAD, so there is no branch to push; "
            "check out the branch that holds the records and run backup again",
            work_root=str(work_root),
        )
    outstanding = uncommitted_paths(work_root)
    pushed = run_git(work_root, ["push", remote, branch])
    succeeded = pushed is not None and pushed.returncode == 0
    return {
        "pushed": succeeded,
        "complete": succeeded and not outstanding,
        "remote": remote,
        "url": url,
        "branch": branch,
        "commit": git_value(work_root, ["rev-parse", "HEAD"]),
        "uncommitted": outstanding,
        "reason": backup_reason(pushed, outstanding),
    }


def parse_source(payload: JSONObject) -> str:
    source = payload.get("source")
    if not isinstance(source, str) or not source.strip() or source.startswith("-"):
        raise InvalidRequestError(
            "`source` must name the Git repository that holds the work records, as a path or a "
            "URL; restore clones it rather than unpacking an archive of its own",
            source=source,
        )
    return source


def parse_restore_revision(payload: JSONObject) -> str | None:
    revision = payload.get("revision")
    if revision is None:
        return None
    if not isinstance(revision, str) or not REVISION_RE.match(revision):
        raise InvalidRequestError(
            f"{revision!r} is not a revision; pass `revision` as the commit, tag, or branch to "
            "check out, or omit it to restore the default branch",
            revision=revision,
        )
    return revision


def empty_target(work_root: Path) -> Path:
    if work_root.exists() and (not work_root.is_dir() or any(work_root.iterdir())):
        raise InvalidIdentityError(
            f"{work_root} already holds records; restore into an empty work root so nothing is "
            "overwritten, then compare the two roots yourself",
            work_root=str(work_root),
        )
    return work_root


def clone_work_root(source: str, work_root: Path) -> None:
    work_root.parent.mkdir(parents=True, exist_ok=True)
    completed = run_git(work_root.parent, ["clone", "--", source, str(work_root)])
    if completed is None or completed.returncode != 0:
        raise InvalidIdentityError(
            f"cannot clone {source} into {work_root} ({first_line(completed)}); check that the "
            "source repository is reachable and that git is installed",
            source=source,
        )


def checkout_revision(work_root: Path, revision: str) -> None:
    completed = run_git(work_root, ["checkout", "--detach", revision])
    if completed is None or completed.returncode != 0:
        raise InvalidIdentityError(
            f"cannot check out {revision} in {work_root} ({first_line(completed)}); name a commit, "
            "tag, or branch that the restored repository carries",
            revision=revision,
        )


def restore(request: Request) -> ResultObject:
    """Check the work records out of the repository that holds them. It unpacks no archive."""
    payload = require_payload(request)
    source = parse_source(payload)
    revision = parse_restore_revision(payload)
    work_root = empty_target(Path(request["work_root"]))
    clone_work_root(source, work_root)
    if revision is not None:
        checkout_revision(work_root, revision)
    namespace = read_namespace(work_root)
    return {
        "restored": True,
        "source": source,
        "revision": revision,
        "work_root": str(work_root),
        "commit": git_value(work_root, ["rev-parse", "HEAD"]),
        "namespace": namespace["namespace"],
        "identities": sorted(retained_ids(work_root)),
        "reserved": unwritten_reservations(work_root),
        "pending_operations": [document.get("operation") for document in pending_operations(work_root)],
    }


def imported_record_change(work_root: Path, item: ImportedItem) -> PlannedChange | None:
    """Plan one imported record, or None when that exact record is already stored."""
    seq = records.parse_item_id(item["metadata"]["seq"])
    path = record_path(work_root, seq)
    after = records.digest(item["text"])
    held = current_digest(path)
    if held == after:
        return None
    if held is not None:
        raise InvalidIdentityError(
            f"{path} already holds a different record for {seq}; import never overwrites a stored "
            "record, so reconcile the two by hand before importing again",
            seq=seq,
            path=str(path),
        )
    return {
        "seq": seq,
        "task": None,
        "path": path,
        # defect: the survey builds the metadata, so `revision` is an int unless a source file says otherwise.
        "revision": cast("int", item["metadata"].get("revision", 1)),
        "before": None,
        "after": after,
        # `apply_import` refuses a survey made without a namespace, and only that one has no text.
        "content": cast("str", item["text"]),
    }


def tombstone_change(
    work_root: Path, entries: list[Tombstone], operation_id: str
) -> PlannedChange | None:
    """Plan the allocation-index write that retires every identity the survey saw."""
    document = read_tombstones(work_root)
    known = {value for entry in document["entries"] for value in entry_ids(entry)}
    added = [entry for entry in entries if entry["seq"] not in known]
    if not added:
        return None
    stamp = now_stamp()
    document["entries"].extend(
        {"seq": entry["seq"], "state": entry["state"], "operation": operation_id, "at": stamp}
        for entry in added
    )
    text = json.dumps(document, indent=2, sort_keys=True) + "\n"
    path = tombstones_path(work_root)
    # The index is no record, so it has no `seq` or `revision`; `PlannedChange` names both as set.
    return cast(
        "PlannedChange",
        {
            "seq": None,
            "task": None,
            "path": path,
            "revision": None,
            "before": current_digest(path),
            "after": records.digest(text),
            "content": text,
        },
    )


def plan_import_changes(
    work_root: Path, plan: ImportPlan, operation_id: str
) -> list[PlannedChange]:
    """The allocation index first, then every record the import still has to write."""
    changes: list[PlannedChange | None] = [tombstone_change(work_root, plan["tombstones"], operation_id)]
    changes += [imported_record_change(work_root, item) for item in plan["items"]]
    return [change for change in changes if change is not None]


def refuse_unversioned_root(work_root: Path) -> None:
    reason = unversioned_reason(work_root, git_toplevel(work_root))
    if reason is None:
        return
    raise InvalidIdentityError(
        f"the work root at {work_root} {reason}, so an import could not be reverted; run "
        f"`git -C {work_root} init -b main`, commit the current records, and re-run",
        work_root=str(work_root),
    )


def uncommitted_under(root: Path, ignored: Sequence[Path]) -> list[str]:
    """Uncommitted paths of `root`'s repository, dropping everything under an ignored path.

    Porcelain status names each path from the repository top, not from `root`.
    """
    toplevel = git_toplevel(root)
    if toplevel is None:
        return []
    excluded = [Path(path).resolve() for path in ignored]
    outstanding: list[str] = []
    for entry in uncommitted_paths(root):
        candidate = (Path(toplevel) / entry).resolve()
        if any(candidate == path or path in candidate.parents for path in excluded):
            continue
        outstanding.append(entry)
    return outstanding


def record_changes(work_root: Path) -> list[str]:
    """Uncommitted records, ignoring the `.state` journal and lock that recovery owns."""
    return uncommitted_under(work_root, [state_directory(work_root)])


def project_changes(request: Request, work_root: Path) -> list[str]:
    """Uncommitted project paths, excluding the work root and the generated sequence."""
    return uncommitted_under(
        Path(request["project_root"]), [work_root, Path(request["sequence_path"])]
    )


def refuse_uncommitted(root: Path, outstanding: list[str], description: str) -> None:
    if not outstanding:
        return
    raise InvalidIdentityError(
        f"the {description} at {root} has {len(outstanding)} uncommitted change(s), including "
        f"{', '.join(outstanding[:3])}; an import must stay revertable on its own, so commit or "
        f"stash them (`git -C {root} status`) and re-run",
        path=str(root),
        uncommitted=outstanding,
    )


def refuse_unsafe_ground(request: Request, work_root: Path) -> None:
    """Stop before the first write when the ground cannot carry an undo. There is no force."""
    refuse_unversioned_root(work_root)
    refuse_uncommitted(work_root, record_changes(work_root), "work root")
    refuse_uncommitted(
        Path(request["project_root"]), project_changes(request, work_root), "project tree"
    )


def prior_operation(work_root: Path, operation_id: str, fingerprint: str) -> JSONObject | None:
    """The journal entry for this operation identity, refusing a reuse with another payload."""
    document = load_operation(work_root, operation_id)
    if document is None:
        return None
    if document.get("payload_fingerprint") != fingerprint:
        raise InvalidIdentityError(
            f"operation {operation_id} already exists with a different payload; issue a new "
            "operation identity instead of reusing this one",
            operation=operation_id,
            state=document.get("state"),
        )
    return document


def resume_operation(
    request: Request, work_root: Path, namespace: Namespace, document: JSONObject
) -> ResultObject:
    """Finish an interrupted operation from its journal instead of planning it again."""
    operation_id = document["operation"]
    resumed = reconcile_operation(work_root, namespace, document)
    if resumed["state"] == BLOCKED:
        raise RootBusyError(
            f"operation {operation_id} cannot be resumed: a file matches neither the recorded "
            "before nor the recorded after content, so compare the named paths with the journal "
            "by hand before running reconcile",
            operation=operation_id,
            changes=resumed["changes"],
        )
    result: ResultObject = dict(resumed["result"], resumed=True, changed=True)
    changes = journalled_changes(document)
    result["views"] = regenerate_views(request, touched_items(changes))
    expected = {**change_digests(changes), **written_views(result["views"])}
    result["commit"] = commit_work_root(
        work_root, f"session-flow: {IMPORT_COMMAND} {operation_id}", expected
    )
    return result


def unchanged_import(operation_id: str, namespace: Namespace) -> ResultObject:
    return {
        "operation": operation_id,
        "state": APPLIED,
        "replayed": False,
        "changed": False,
        "namespace": namespace["namespace"],
        "reserved": [],
        "records": [],
        "reason": "every identity is already recorded and already retired in the allocation "
        "index, so this run wrote nothing",
    }


def apply_import(request: Request, payload: JSONObject, plan: ImportPlan) -> ResultObject:
    """Apply one import as a single journalled operation under the root lock."""
    work_root = resolved_work_root(request)
    operation_id = parse_operation_id(payload.get("operation"))
    fingerprint = records.digest(payload)
    refuse_unsafe_ground(request, work_root)
    coordinator = coordinator_name(payload)
    with root_lock(work_root, coordinator, requested_takeover(payload), True) as ownership:
        namespace = read_namespace(work_root)
        if namespace["namespace"] != request.get("namespace"):
            raise InvalidIdentityError(
                "the work root namespace changed before import; rerun doctor and survey",
                namespace=namespace["namespace"],
            )
        validate_bindings(work_root, namespace["repositories"])
        document = prior_operation(work_root, operation_id, fingerprint)
        if document is not None and document.get("state") == APPLIED:
            stored = document.get("result")
            # A stored `result` that is not an object (only a hand edit writes one) replays as empty.
            return dict(stored if isinstance(stored, dict) else {}, replayed=True, changed=False)
        if document is not None:
            return resume_operation(request, work_root, namespace, document)
        block_on_pending(work_root, operation_id)
        changes = plan_import_changes(work_root, plan, operation_id)
        if not changes:
            return unchanged_import(operation_id, namespace)
        prepared = write_prepared_operation(
            work_root, IMPORT_COMMAND, operation_id, fingerprint, payload, ownership, changes
        )
        applied = commit_operation(request, work_root, namespace, IMPORT_COMMAND, prepared, changes)
        return dict(applied, changed=True)


def parse_binding(payload: JSONObject) -> JSONObject | None:
    """Return the repository binding to record, or None when the payload names none."""
    binding = payload.get("repository")
    if binding is None:
        return None
    if not isinstance(binding, dict):
        raise InvalidRequestError(
            "`repository` must be an object; pass {\"repository\": {\"name\": \"<repo>\", "
            "\"path\": \"<path to it, relative to the work root>\"}}",
            repository=binding,
        )
    return records.parse_repositories([binding])[0]


def bound_repositories(existing: list[JSONObject], binding: JSONObject | None) -> list[JSONObject]:
    """Add the binding once. A name already bound elsewhere is a conflict, not an overwrite."""
    if binding is None:
        return existing
    for current in existing:
        if current["name"] != binding["name"]:
            continue
        if current["path"] == binding["path"]:
            return existing
        raise InvalidIdentityError(
            f"repository {binding['name']} is already bound to {current['path']} in "
            f"{NAMESPACE_FILE}; rename the binding or correct its path rather than rebinding it",
            binding=binding["name"],
        )
    return existing + [binding]


def ignore_local_state(work_root: Path) -> dict[str, str]:
    """Keep persistent local journals out of Git status as well as commits.

    Returns the digest of the .gitignore text written, keyed by its path, or nothing when no write was needed.
    """
    if unversioned_reason(work_root, git_toplevel(work_root)) is not None:
        return {}
    path = ensure_plain_path(work_root, work_root / ".gitignore")
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    rule = f"/{STATE_DIRECTORY}/"
    if rule in existing.splitlines():
        return {}
    separator = "\n" if existing and not existing.endswith("\n") else ""
    text = existing + separator + rule + "\n"
    write_atomic(path, text)
    return {str(path): records.digest(text)}


def write_namespace(work_root: Path, document: Namespace) -> dict[str, str]:
    text = json_text(document)
    write_atomic(namespace_path(work_root), text)
    return {str(namespace_path(work_root)): records.digest(text)}


def stored_allocation(work_root: Path, created: bool) -> str | RegistryBinding | None:
    """The allocation setting on disk before a bind, or None when it is absent or unreadable."""
    if created:
        return None
    try:
        return read_namespace(work_root).get("allocation")  # ALLOCATION_FIELD
    except InvalidIdentityError:
        return None


def bound_allocation(
    work_root: Path,
    document: Namespace,
    payload: JSONObject,
    stored: str | RegistryBinding | None,
) -> ResultObject | None:
    """Apply a requested allocation binding to the namespace document.

    Binding a registry creates it on the remote when it is absent and raises it to the
    highest identity this clone can see, or to the requested floor when that is higher.
    A namespace that moves from one registry to another carries the old highest across.
    The push happens before namespace.json is written, so a remote that refuses the
    ref leaves the namespace as it was. Returns the registry state, or None.
    """
    if ALLOCATION_FIELD not in payload:
        return None
    binding, floor = allocation.parse_request(payload[ALLOCATION_FIELD])
    if binding is None:
        document["allocation"] = allocation.LOCAL  # ALLOCATION_FIELD
        return {"mode": allocation.LOCAL}
    namespace = document["namespace"]
    # `allocation_binding` reads only the namespace and its stored allocation.
    stored_view = cast("Namespace", {"namespace": namespace, ALLOCATION_FIELD: stored})
    previous = allocation_binding(work_root, stored_view)
    if previous not in (None, binding):
        carried = allocation.known_highest(work_root, previous, namespace)
        if carried is None and not floor:
            raise InvalidRequestError(
                f"this namespace allocates through {previous['ref']} on {previous['remote']}, which "
                "cannot be read, so its highest identity cannot be carried to the new registry; "
                "pass `allocation.floor` with the highest identity in use",
                previous=previous,
            )
        floor = max(floor, carried or 0)
    registered = allocation.register(work_root, namespace, binding, max(floor, highest_taken(work_root)))
    document["allocation"] = binding  # ALLOCATION_FIELD
    # A `RegistryState` is reported as it stands; a TypedDict is not a `ResultObject` to the checker.
    return cast("ResultObject", registered)


def bind_namespace(request: Request) -> ResultObject:
    """Create the work root's namespace.json, bind one more repository into it, or bind its registry.

    The namespace UUID is allocated once and never rewritten: a second one orphans
    every record already under the root.
    """
    supplied: JSONValue = request.get("input") or {}
    if not isinstance(supplied, dict):
        raise InvalidRequestError(
            "the bind-namespace payload must be a JSON object carrying an optional `repository` "
            "binding, `allocation` and `coordinator`; omit --input to create the namespace alone"
        )
    payload = supplied
    binding = parse_binding(payload)
    work_root = Path(request["work_root"])
    if work_root.exists() and not work_root.is_dir():
        raise InvalidIdentityError(
            f"{work_root} is configured as the work root but is not a directory; correct "
            "`paths.work` in .session-flow.json or move the file out of the way",
            work_root=str(work_root),
        )
    work_root.mkdir(parents=True, exist_ok=True)
    with root_lock(work_root, coordinator_name(payload)):
        created = not namespace_path(work_root).is_file()
        document: Namespace = (
            {"format": RECORD_FORMAT_VERSION, "namespace": str(uuid.uuid4()), "repositories": []}
            if created
            else read_namespace(work_root, replacing_allocation=ALLOCATION_FIELD in payload)
        )
        repositories = validate_bindings(work_root, bound_repositories(document["repositories"], binding))
        stored = stored_allocation(work_root, created)
        registry = bound_allocation(work_root, document, payload, stored)
        changed = (
            created
            or repositories != document["repositories"]
            or (registry is not None and stored != document.get("allocation"))  # ALLOCATION_FIELD
        )
        document["repositories"] = repositories
        written = ignore_local_state(work_root)
        if changed:
            written.update(write_namespace(work_root, document))
        changed = bool(written)
        return dict(
            document if registry is None else dict(document, registry=registry),
            created=created,
            changed=changed,
            path=str(namespace_path(work_root)),
            commit=(
                commit_work_root(work_root, "session-flow: bind namespace", written)
                if changed
                else git_failure("the namespace was already bound, so there was nothing to commit")
            ),
        )


def namespace_report(work_root: Path) -> ResultObject:
    try:
        return {"namespace": read_namespace(work_root)["namespace"]}
    except SessionFlowError as failure:
        return {
            "namespace": None,
            "namespace_error": failure.as_error(),
            "limitations": [
                f"the work root at {work_root} has no readable {NAMESPACE_FILE}: every mutation "
                "needs a valid namespace; use /session-repair for an empty legacy work root, "
                "/session-init for a new project, or restore the original namespace beside existing records"
            ],
        }


def allocation_report(work_root: Path) -> ResultObject:
    """How this work root allocates identities, and what that leaves uncovered."""
    try:
        namespace = read_namespace(work_root)
    except SessionFlowError:
        return {ALLOCATION_FIELD: None}
    binding = allocation_binding(work_root, namespace)
    if binding is not None:
        known = allocation.last_known(work_root, binding, namespace["namespace"])
        return {ALLOCATION_FIELD: dict(binding, mode=allocation.REGISTRY, last_known_highest=known)}
    report: ResultObject = {ALLOCATION_FIELD: {"mode": allocation.LOCAL}}
    versioned = unversioned_reason(work_root, git_toplevel(work_root)) is None
    if versioned and git_value(work_root, ["remote"]):
        report["limitations"] = [
            "identities are allocated from this clone alone: a second clone or a parallel session "
            "can allocate the same SEQ until both have fetched each other's branches. Bind the "
            "namespace to a shared registry with `bind-namespace` and an `allocation` payload "
            "to make them unique."
        ]
    return report


def journal_report(work_root: Path) -> ResultObject:
    try:
        return {
            "pending_operations": [document.get("operation") for document in pending_operations(work_root)],
            "reserved": unwritten_reservations(work_root),
        }
    except SessionFlowError as failure:
        return {
            "pending_operations": None,
            "journal_error": failure.as_error(),
            "limitations": [
                f"the operation journal under {operations_directory(work_root)} cannot be read, so "
                "recovery state is unknown: repair the named file before mutating this root"
            ],
        }


def unversioned_limitation(work_root: Path, enclosing: str | None) -> str:
    nested = (
        f" It is ignored by the enclosing repository at {enclosing}, which therefore versions "
        "nothing under it."
        if enclosing
        else ""
    )
    return (
        f"the work root at {work_root} is not a Git repository: backup and restore are "
        f"unavailable and applied transitions keep no history.{nested} Run "
        f"`git -C {work_root} init -b main` and commit the records to enable them."
    )


def ignored_by_enclosing(work_root: Path) -> bool:
    """True when the enclosing repository ignores the work root, so it tracks nothing in it."""
    completed = run_git(work_root, ["check-ignore", "-q", "."])
    return completed is not None and completed.returncode == 0


def versioning_report(work_root: Path) -> ResultObject:
    """Report what actually versions the work root: its own repository, an enclosing one, or nothing."""
    toplevel = git_toplevel(work_root)
    own = toplevel is not None and os.path.realpath(toplevel) == os.path.realpath(str(work_root))
    if unversioned_reason(work_root, toplevel) is not None:
        report: ResultObject = {"versioned": False, "limitations": [unversioned_limitation(work_root, toplevel)]}
        if toplevel is not None:
            report["enclosing_repository"] = toplevel
        return report
    remotes = git_value(work_root, ["remote"])
    report = {
        "versioned": True,
        "repository": toplevel,
        "own_repository": own,
        "branch": git_value(work_root, ["symbolic-ref", "--quiet", "--short", "HEAD"]),
        "commit": git_value(work_root, ["rev-parse", "HEAD"]),
        "remotes": remotes.split() if remotes else [],
    }
    if not report["remotes"]:
        report["limitations"] = [
            f"the work root at {work_root} has no Git remote: backup has nowhere to push. Add one "
            f"with `git -C {work_root} remote add {DEFAULT_REMOTE} <url>`."
        ]
    return report


def non_executable_hooks(hooks_path: Path) -> list[str]:
    if not hooks_path.is_dir():
        return []
    return sorted(
        entry.name
        for entry in hooks_path.iterdir()
        if entry.is_file() and not entry.name.endswith(".sample") and not os.access(entry, os.X_OK)
    )


def commit_readiness(work_root: Path) -> ResultObject:
    """What a commit in the work root would meet: Git directory access and the hooks Git would run."""
    unversioned: ResultObject = {
        "versioned": False,
        "git_dir": None,
        "git_dir_writable": None,
        "hooks_path": None,
        "non_executable_hooks": [],
    }
    if not work_root.is_dir() or unversioned_reason(work_root, git_toplevel(work_root)) is not None:
        return unversioned
    git_dir = git_value(work_root, ["rev-parse", "--absolute-git-dir"])
    hooks = git_value(work_root, ["rev-parse", "--git-path", "hooks"])
    if git_dir is None or hooks is None:
        return unversioned
    hooks_path = work_root / hooks
    return {
        "versioned": True,
        "git_dir": git_dir,
        "git_dir_writable": os.access(git_dir, os.W_OK),
        "hooks_path": str(hooks_path),
        "non_executable_hooks": non_executable_hooks(hooks_path),
    }


def namespace_bootstrap(work_root: Path) -> ResultObject:
    """Only an absent or empty store can receive a new identity during repair."""
    if work_root.is_symlink():
        return {"eligible": False, "reason": "the work root is a symbolic link"}
    if not work_root.exists():
        return {"eligible": True, "reason": "the work root is absent"}
    if not work_root.is_dir():
        return {"eligible": False, "reason": "the work root is not a directory"}
    if namespace_path(work_root).exists():
        return {"eligible": False, "reason": "a namespace already exists"}
    unexpected = sorted(path.name for path in work_root.iterdir() if path.name != ".git")
    return {
        "eligible": not unexpected,
        "reason": "the work root has unexplained contents" if unexpected else "the work root is empty",
        "unexpected": unexpected,
    }


def work_root_report(request: Request) -> ResultObject:
    """doctor's storage section. It mutates nothing and reports rather than raising."""
    work_root = Path(request["work_root"])
    bootstrap = namespace_bootstrap(work_root)
    if not work_root.is_dir():
        return {
            "bootstrap": bootstrap,
            "namespace": None,
            "locked": False,
            "pending_operations": [],
            "reserved": [],
            "versioned": False,
            "commit_readiness": commit_readiness(work_root),
            "limitations": [
                f"no work directory at {work_root}: use /session-repair for a legacy backlog, "
                "or /session-init for a new project; a non-directory path must be corrected first"
            ],
        }
    report: ResultObject = {
        "locked": lock_directory(work_root).is_dir(),
        "bootstrap": bootstrap,
        "commit_readiness": commit_readiness(work_root),
    }
    limitations: list[str] = []
    sections = (
        namespace_report(work_root),
        journal_report(work_root),
        versioning_report(work_root),
        allocation_report(work_root),
        assignment.assignment_report(stored_record_paths(work_root), records.read_record, records.record_name),
    )
    for section in sections:
        limitations.extend(section.pop("limitations", []))
        report.update(section)
    report["limitations"] = limitations
    return report
