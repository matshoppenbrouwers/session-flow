"""One-way sequence import, generated views, and selection eligibility.

Three responsibilities, in one direction each. `import_sequence` reads a
pre-import `SEQUENCE.md`: it plans by default and writes nothing, and applies
only on explicit confirmation, through `store.apply_import` so the transformation
lands as one journalled operation ending in one commit. It then re-derives the
sequence from the stored records and compares it with the source entry by entry,
because success is never declared from an exit code. `render` writes the
generated sequence of open items and the task views, which are replaceable
output and never an authority. `select` returns one candidate and the reasons every considered item
was or was not eligible; it starts nothing.

Parent task counts and indexes are derived here on every read, never stored in a
record.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, cast

from session_flow import InvalidIdentityError, InvalidRequestError
from session_flow import board
from session_flow.records import (
    DEFAULT_ORDER,
    DEFAULT_PRIORITY,
    INTENT_FILE,
    LIFECYCLE_CAPTURED,
    LIFECYCLE_STATES,
    PRIORITY_RANK,
    RECORD_FORMAT_VERSION,
    TASKS_DIRECTORY,
    acceptance_status,
    check_namespace,
    digest,
    ensure_within,
    escape_markers,
    item_directory,
    lifecycle_of,
    parse_item_id,
    parse_namespace,
    read_record,
    render_record,
    unescape_markers,
    validate_lifecycle,
)

if TYPE_CHECKING:
    from typing import Sequence, TypedDict

    from session_flow._types import (
        AcceptanceStatus,
        ImportedItem,
        ImportPlan,
        JSONObject,
        JSONValue,
        Record,
        Request,
        ResultObject,
        Tombstone,
        UnclassifiedLine,
    )

    class ViewFields(TypedDict):
        """The view-bearing fields of one record, as `view_fields` derives them."""

        seq: str
        title: str
        lifecycle: str
        priority: str
        order: int
        auto: bool
        annotations: list[str]
        links: dict[str, str]
        needs_breakdown: bool
        notes: list[str]

    class _TaskRequired(TypedDict):
        task: str
        index: int
        lifecycle: str
        acceptance: AcceptanceStatus
        path: str

    class Task(_TaskRequired, total=False):
        """One task of an item. `record` only when `keep_records` was set."""

        record: Record

    class _ItemRequired(ViewFields):
        acceptance: AcceptanceStatus
        tasks: list[Task]
        task_counts: dict[str, int]
        path: str
        directory: str

    class Item(_ItemRequired, total=False):
        """A work item as `load_items` builds it. `record` only when `keep_records` was set."""

        record: Record

    class _EntryRequired(TypedDict):
        seq: str
        lifecycle: str
        priority: str
        auto: bool
        title: str
        annotations: list[str]
        notes: list[str]

    class Trailing(TypedDict, total=False):
        """The one trailing status token of an entry: a breakdown mark or a breakdown link."""

        needs_breakdown: bool
        links: dict[str, str]

    class EntryDraft(_EntryRequired, total=False):
        """A parsed entry line, before `parse_sequence` numbers it."""

        needs_breakdown: bool
        links: dict[str, str]

    class _ParsedRequired(_EntryRequired):
        order: int

    class ParsedEntry(_ParsedRequired, total=False):
        """A parsed entry line with its position in the sequence."""

        needs_breakdown: bool
        links: dict[str, str]

    class ParsedSequence(TypedDict):
        entries: list[ParsedEntry]
        unclassified: list[UnclassifiedLine]

ENTRY_RE = re.compile(
    r"^- \[(?P<marker> |x|X|DEFERRED)\] (?P<seq>SEQ-[0-9]{3,6})"
    r" (?P<priority>P[0-9]+)(?P<auto> \[auto\])?: (?P<rest>.+)$"
)
ANNOTATION_RE = re.compile(r" ⇄ (?P<url>\S+)$")
LOOKS_LIKE_ENTRY_RE = re.compile(r"^\s*[-*] \[")
COMMENT_RE = re.compile(r"^\s*<!--.*-->\s*$")
NEEDS_BREAKDOWN = " (needs breakdown)"
STALE_ACCEPTANCE = " (acceptance stale)"
STALE_LIFECYCLE_SUFFIX = " (stale)"
STALE_LIFECYCLES = frozenset({"accepted", "active"})
LINK_TOKEN = " → "
ANNOTATION_TOKEN = " ⇄ "

MARKER_STATES = {" ": "captured", "x": "done", "X": "done", "DEFERRED": "deferred"}
STATE_MARKERS: dict[str, str] = dict.fromkeys(LIFECYCLE_STATES, "[ ]")
STATE_MARKERS.update({"done": "[x]", "deferred": "[DEFERRED]", "cancelled": "[DEFERRED]"})
ELIGIBLE_STATES = ("accepted", "active")
OPEN_STATES = ("captured", "accepted", "active", "blocked")
ITEM_DIRECTORY_RE = re.compile(r"^seq-[0-9]{3,6}$")
TASK_VIEW_FILE = "_index.md"
IDENTITY_RE = re.compile(r"\bSEQ-[0-9]{3,6}\b")
HISTORICAL_PATH_KEYS = ("todo", "tasks")
TOMBSTONE_IMPORTED = "imported"
TOMBSTONE_HISTORICAL = "historical"
COMPARED_FIELDS = (
    "seq",
    "lifecycle",
    "priority",
    "auto",
    "title",
    "annotations",
    "links",
    "needs_breakdown",
    "notes",
)

SEQUENCE_HEADER = (
    "# Task Sequence\n\n"
    "Generated by session-flow from the work root. Do not edit this file: change the work item "
    "and re-run `session-flow.py render`.\n"
)
PARKED_HEADER = (
    "\n## Parked\n\n"
    "Deferred items: kept for later and never selected. Move one back to `captured` or "
    "`accepted` to resume it.\n"
)
TASK_VIEW_HEADER = "Generated by session-flow. Do not edit this file: it is derived from the task records.\n"
IMPORT_BODY = (
    "## Original entry\n\n"
    "Imported verbatim from the pre-import sequence. No intent, acceptance, or completion was "
    "inferred from it.\n\n"
    "    {entry}\n"
)


def split_trailing_token(rest: str) -> tuple[str, Trailing]:
    """Strip the one trailing status token from an entry's text after the priority."""
    if rest.endswith(NEEDS_BREAKDOWN):
        return rest[: -len(NEEDS_BREAKDOWN)], {"needs_breakdown": True}
    head, token, link = rest.rpartition(LINK_TOKEN)
    if not token:
        return rest, {}
    target, _, anchor = link.partition("#")
    links: dict[str, str] = {"breakdown": target}
    if anchor:
        links["anchor"] = anchor
    return head, {"links": links}


def split_annotations(text: str) -> tuple[str, list[str]]:
    annotations: list[str] = []
    while True:
        match = ANNOTATION_RE.search(text)
        if match is None:
            return text, list(reversed(annotations))
        annotations.append(match.group("url"))
        text = text[: match.start()]


def parse_entry(line: str) -> EntryDraft | None:
    """Parse one sequence entry line into an item, or return None when it is not one."""
    match = ENTRY_RE.match(line)
    if match is None:
        return None
    rest, trailing = split_trailing_token(match.group("rest"))
    title, annotations = split_annotations(rest)
    entry: EntryDraft = {
        "seq": parse_item_id(match.group("seq")),
        "lifecycle": MARKER_STATES[match.group("marker")],
        "priority": match.group("priority"),
        "auto": match.group("auto") is not None,
        "title": title,
        "annotations": annotations,
        "notes": [],
        **trailing,
    }
    return entry


def parse_sequence(text: str) -> ParsedSequence:
    """Parse every entry line, keeping the HTML comment lines that follow each entry."""
    entries: list[ParsedEntry] = []
    unclassified: list[UnclassifiedLine] = []
    for number, line in enumerate(text.splitlines(), start=1):
        entry = parse_entry(line.rstrip())
        if entry is not None:
            entries.append({**entry, "order": len(entries) + 1})
            continue
        if entries and COMMENT_RE.match(line):
            entries[-1]["notes"].append(line.strip())
            continue
        if LOOKS_LIKE_ENTRY_RE.match(line):
            unclassified.append({"line": number, "text": line.rstrip()})
    return {"entries": entries, "unclassified": unclassified}


def reject_duplicate_ids(entries: list[ParsedEntry]) -> None:
    seen: dict[str, int] = {}
    for entry in entries:
        first = seen.get(entry["seq"])
        if first is not None:
            raise InvalidIdentityError(
                f"{entry['seq']} appears on lines {first} and {entry['order']} of the sequence; two "
                "rows cannot claim one identity, so resolve the duplicate before importing",
                seq=entry["seq"],
            )
        seen[entry["seq"]] = entry["order"]


def import_payload(request: Request) -> JSONObject:
    """The `--input` object of an import, empty when none was given."""
    payload = request.get("input") or {}
    if not isinstance(payload, dict):
        raise InvalidRequestError(
            "import reads a JSON object from --input (for example {\"source\": \"<path>\"}); "
            "pass an object or omit --input to survey the configured sequence"
        )
    return payload


def import_source(request: Request) -> Path:
    supplied = import_payload(request).get("source")
    if supplied is None:
        return Path(request["sequence_path"])
    if not isinstance(supplied, str):
        raise InvalidRequestError(
            "`source` must be a project-relative path to the pre-import sequence; "
            'pass {"source": "<path>"} in --input'
        )
    project_root = Path(request["project_root"])
    return ensure_within(project_root, project_root / supplied)


def read_source(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as error:
        raise InvalidIdentityError(
            f"cannot read the sequence at {path} ({error.strerror}); pass "
            '{"source": "<path>"} in --input to name the pre-import file',
            path=str(path),
        ) from error


def require_namespace(request: Request) -> str:
    namespace = request.get("namespace")
    if namespace is None:
        raise InvalidIdentityError(
            "import needs --namespace <uuid>; copy the `namespace` value from the work root's "
            "namespace.json so imported records carry their owning namespace"
        )
    return parse_namespace(namespace)


def survey_namespace(request: Request) -> str | None:
    from session_flow import store

    work_root = Path(request["work_root"])
    supplied = request.get("namespace")
    if supplied is not None:
        supplied = parse_namespace(supplied)
    if store.namespace_path(work_root).exists():
        namespace = store.read_namespace(work_root)["namespace"]
        if supplied is not None and supplied != namespace:
            raise InvalidIdentityError(
                "--namespace differs from the work root's namespace; use the UUID from doctor",
                expected=namespace, supplied=supplied,
            )
        return namespace
    bootstrap = store.namespace_bootstrap(work_root)
    if not bootstrap["eligible"]:
        raise InvalidIdentityError(
            "the namespace is missing from an existing work store; restore its namespace.json "
            "before importing instead of allocating another UUID",
            work_root=str(work_root), bootstrap=bootstrap,
        )
    return supplied


def read_markdown(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as error:
        raise InvalidIdentityError(
            f"cannot read the pre-import file {path} ({error.strerror}); every historical file must "
            "be readable before its identities are retired, so fix its permissions and re-run",
            path=str(path),
        ) from error


def historical_roots(request: Request) -> list[Path]:
    """The pre-import directories scanned for identities no live entry carries."""
    project_root = Path(request["project_root"])
    named = import_payload(request).get("historical")
    candidates: list[Path]
    if named is None:
        configured = request.get("config") or {}
        paths = configured.get("paths")
        paths = paths if isinstance(paths, dict) else {}
        candidates = []
        for key in HISTORICAL_PATH_KEYS:
            configured_path = paths.get(key)
            if isinstance(configured_path, str):
                candidates.append(project_root / configured_path)
    elif isinstance(named, list) and all(isinstance(entry, str) for entry in named):
        # Every entry was checked to be a string just above.
        candidates = [
            ensure_within(project_root, project_root / entry) for entry in cast("list[str]", named)
        ]
    else:
        raise InvalidRequestError(
            "`historical` must be a list of project-relative directories to scan for retired "
            "identities; omit it to scan the configured todo and tasks paths"
        )
    return [path for path in candidates if path.is_dir()]


def historical_ids(request: Request, known: set[str]) -> list[str]:
    """Identities surviving only in a pre-import file. They are retired, never reallocated."""
    work_root = Path(request["work_root"])
    found: set[str] = set()
    for root in historical_roots(request):
        for path in sorted(root.rglob("*.md")):
            if work_root == path or work_root in path.parents:
                continue
            found.update(IDENTITY_RE.findall(read_markdown(path)))
    return sorted(found - known)


def tombstone_entries(request: Request, items: list[ImportedItem]) -> list[Tombstone]:
    """Every identity the survey saw, each with the reason it can never be allocated again."""
    # `imported_item` stored the parsed identity under `seq`, so it is already a string.
    imported = sorted(str(item["metadata"]["seq"]) for item in items)
    retired: list[Tombstone] = [{"seq": seq, "state": TOMBSTONE_IMPORTED} for seq in imported]
    historical: list[Tombstone] = [
        {"seq": seq, "state": TOMBSTONE_HISTORICAL}
        for seq in historical_ids(request, set(imported))
    ]
    return retired + historical


def unresolved_links(entries: Sequence[ParsedEntry], project_root: str | Path) -> list[dict[str, JSONValue]]:
    """Entries whose breakdown link names a file that is not where the entry says it lies."""
    dangling: list[dict[str, JSONValue]] = []
    for entry in entries:
        target = (entry.get("links") or {}).get("breakdown")
        if target is None or (Path(project_root) / target).is_file():
            continue
        dangling.append({"seq": entry["seq"], "link": target})
    return dangling


def plan_import(request: Request) -> ImportPlan:
    """Transform a pre-import sequence into work items. Writes nothing."""
    namespace = survey_namespace(request)
    source = import_source(request)
    if source.resolve() == Path(request["sequence_path"]).resolve():
        raise InvalidIdentityError(
            "the legacy source is also the generated sequence; configure a separate "
            "paths.sequence before importing so the archive cannot be overwritten",
            source=str(source),
        )
    source_text = read_source(source)
    parsed = parse_sequence(source_text)
    reject_duplicate_ids(parsed["entries"])
    root = request["project_root"]
    items = [imported_item(entry, namespace, source, root) for entry in parsed["entries"]]
    plan: ImportPlan = {
        "source": str(source),
        "work_root": request["work_root"],
        "sequence_path": request["sequence_path"],
        "historical": [str(path) for path in historical_roots(request)],
        "namespace": namespace,
        "items": items,
        "tombstones": tombstone_entries(request, items),
        "unclassified": parsed["unclassified"],
        "unresolved_links": unresolved_links(parsed["entries"], root),
    }
    plan["survey_fingerprint"] = digest({
        "source_text": source_text,
        "source": plan["source"],
        "work_root": plan["work_root"],
        "sequence_path": plan["sequence_path"],
        "historical": plan["historical"],
        "tombstones": plan["tombstones"],
        "unresolved_links": plan["unresolved_links"],
    })
    return plan


def refuse_unclassified(plan: ImportPlan) -> None:
    unclassified = plan["unclassified"]
    if not unclassified:
        return
    first = unclassified[0]
    raise InvalidIdentityError(
        f"the survey cannot classify {len(unclassified)} line(s) of {plan['source']}, the first at "
        f"line {first['line']}: {first['text']!r}; importing would drop them, so rewrite them to "
        "the grammar in references/sequence-grammar.md and re-run",
        source=plan["source"],
        unclassified=unclassified,
    )


def refuse_dangling_links(plan: ImportPlan) -> None:
    dangling = plan["unresolved_links"]
    if not dangling:
        return
    first = dangling[0]
    raise InvalidIdentityError(
        f"{len(dangling)} entry link(s) name a file that is not there, the first {first['seq']} "
        f"→ {first['link']}; import links historical files where they lie, so restore or correct "
        "each target and re-run",
        unresolved_links=dangling,
    )


def derived_entries(request: Request) -> list[ParsedEntry]:
    """Re-derive the sequence from the stored records, through the generated view."""
    return parse_sequence(render_sequence(load_items(request)))["entries"]


def first_difference(original: ParsedEntry, derived: ParsedEntry) -> str | None:
    for field in COMPARED_FIELDS:
        if original.get(field) != derived.get(field):
            return field
    return None


def round_trip_failure(original: list[ParsedEntry], derived: list[ParsedEntry]) -> ResultObject | None:
    """The first way the re-derived sequence differs from the original, or None."""
    wanted = [entry["seq"] for entry in original]
    kept = [entry for entry in derived if entry["seq"] in set(wanted)]
    if [entry["seq"] for entry in kept] != wanted:
        return {
            "reason": "the stored records do not re-derive the same identities in the same order",
            "expected": wanted,
            "found": [entry["seq"] for entry in kept],
        }
    for source_entry, derived_entry in zip(original, kept):
        field = first_difference(source_entry, derived_entry)
        if field is not None:
            return {
                "reason": f"{source_entry['seq']} did not survive the import with its {field} intact",
                "seq": source_entry["seq"],
                "field": field,
                "expected": source_entry.get(field),
                "found": derived_entry.get(field),
            }
    return None


def link_failure(entries: Sequence[ParsedEntry], project_root: str | Path) -> ResultObject | None:
    dangling = unresolved_links(entries, project_root)
    if not dangling:
        return None
    return {
        "reason": f"{len(dangling)} imported link(s) resolve to no file",
        "unresolved_links": dangling,
    }


def commit_reference(commit: JSONValue) -> str:
    """The commit to revert, or why this run left none."""
    if not isinstance(commit, dict):
        return "no commit, because this run wrote nothing"
    if commit.get("commit"):
        return str(commit["commit"])
    return "no commit: " + str(commit.get("reason", "the work root was not committed"))


def verify_round_trip(request: Request, source: str, commit: JSONValue) -> ResultObject:
    """Compare the re-derived sequence with the source entry by entry, or fail the run."""
    original = parse_sequence(read_source(Path(source)))["entries"]
    derived = derived_entries(request)
    failure = round_trip_failure(original, derived) or link_failure(
        derived, request["project_root"]
    )
    if failure is None:
        return {"verified": True, "entries": len(original), "source": str(source)}
    raise InvalidIdentityError(
        f"the round-trip comparison failed: {failure['reason']}; the import is already committed "
        f"as {commit_reference(commit)}, so revert that commit instead of reading the exit code "
        "as success",
        commit=commit_reference(commit),
        mismatch=failure,
    )


def import_sequence(request: Request) -> ResultObject:
    """Plan the import by default; apply and verify it only on explicit confirmation."""
    from session_flow import store

    payload = import_payload(request)
    if payload.get("apply"):
        require_namespace(request)
    plan = plan_import(request)
    if not payload.get("apply"):
        return {**plan, "applied": False}
    expected = payload.get("expected_survey_fingerprint")
    fingerprint = plan.get("survey_fingerprint")  # `plan_import` always sets it
    if expected is not None and expected != fingerprint:
        raise InvalidIdentityError(
            "the survey changed after approval; review a new repair plan before applying",
            expected=expected, found=fingerprint,
        )
    refuse_unclassified(plan)
    refuse_dangling_links(plan)
    operation = store.apply_import(request, payload, plan)
    return {
        "source": plan["source"],
        "applied": True,
        "imported": [item["metadata"]["seq"] for item in plan["items"]],
        "tombstones": plan["tombstones"],
        "unclassified": plan["unclassified"],
        "operation": operation,
        "verification": verify_round_trip(request, plan["source"], operation.get("commit")),
    }


def imported_item(entry: ParsedEntry, namespace: str | None, source: Path, project_root: str) -> ImportedItem:
    """Build one item: its record path, its metadata, and the record text to write.

    Captured title and comment text is stored with its structural markers escaped,
    so no imported line can open or close a record region.
    """
    try:
        origin = str(Path(source).relative_to(project_root))
    except ValueError:
        origin = str(source)
    metadata: JSONObject = {
        "format": RECORD_FORMAT_VERSION,
        "seq": entry["seq"],
        "revision": 1,
        "title": escape_markers(entry["title"]),
        "lifecycle": entry["lifecycle"],
        "priority": entry["priority"],
        "order": entry["order"],
        "provenance": {"auto": entry["auto"], "imported_from": origin},
    }
    if entry["annotations"]:
        metadata["annotations"] = entry["annotations"]
    links = entry.get("links")
    if links:
        metadata["links"] = links
    if entry.get("needs_breakdown"):
        metadata["needs_breakdown"] = True
    if entry["notes"]:
        metadata["notes"] = [escape_markers(note) for note in entry["notes"]]
    if namespace is not None:
        metadata["namespace"] = namespace
    body = IMPORT_BODY.format(entry=render_entry(view_fields(metadata, entry["seq"])))
    return {
        "path": f"{item_directory(entry['seq'])}/{INTENT_FILE}",
        "metadata": metadata,
        "text": render_record(metadata, entry["title"], body) if namespace is not None else None,
    }


def view_fields(metadata: JSONObject, seq: str) -> ViewFields:
    """The view-bearing fields of one record. Priority and order default as `records` does.

    A title, priority, annotation list, link map or note list of the wrong type (only a hand edit
    or a `revise` writes one) takes the default a missing field takes, or loses the entries that
    are not text, so a bad value never makes the views unrenderable.
    """
    provenance = metadata.get("provenance")
    provenance = provenance if isinstance(provenance, dict) else {}
    order = metadata.get("order")
    title = metadata.get("title", "")
    priority = metadata.get("priority") or DEFAULT_PRIORITY
    annotations = metadata.get("annotations", [])
    links = metadata.get("links", {})
    notes = metadata.get("notes", [])
    return {
        "seq": seq,
        "title": unescape_markers(title) if isinstance(title, str) else "",
        "lifecycle": validate_lifecycle(metadata.get("lifecycle", LIFECYCLE_CAPTURED)),
        "priority": priority if isinstance(priority, str) else DEFAULT_PRIORITY,
        "order": order if type(order) is int else DEFAULT_ORDER,
        "auto": bool(provenance.get("auto")),
        "annotations": [url for url in annotations if isinstance(url, str)]
        if isinstance(annotations, list)
        else [],
        "links": {key: value for key, value in links.items() if isinstance(value, str)}
        if isinstance(links, dict)
        else {},
        "needs_breakdown": bool(metadata.get("needs_breakdown")),
        "notes": [unescape_markers(note) for note in notes if isinstance(note, str)]
        if isinstance(notes, list)
        else [],
    }


def acceptance_is_stale(lifecycle: str, acceptance: AcceptanceStatus | None) -> bool:
    """True when an accepted or active record holds an acceptance that names an older fingerprint."""
    return (
        lifecycle in STALE_LIFECYCLES
        and bool(acceptance)
        and acceptance["accepted"]
        and not acceptance["applies"]
    )


def render_entry(item: ViewFields) -> str:
    """Render one entry line: marker, identity, priority, provenance, stale mark, annotations, one token."""
    auto = " [auto]" if item["auto"] else ""
    stale = STALE_ACCEPTANCE if acceptance_is_stale(item["lifecycle"], item.get("acceptance")) else ""
    annotations = "".join(ANNOTATION_TOKEN + url for url in item["annotations"])
    trailing = ""
    if item["links"].get("breakdown"):
        anchor = item["links"].get("anchor")
        trailing = LINK_TOKEN + item["links"]["breakdown"] + ("#" + anchor if anchor else "")
    elif item["needs_breakdown"]:
        trailing = NEEDS_BREAKDOWN
    marker = STATE_MARKERS[item["lifecycle"]]
    return (
        f"- {marker} {item['seq']} {item['priority']}{auto}: "
        f"{item['title']}{stale}{annotations}{trailing}"
    )


def render_entries(items: Sequence[ViewFields]) -> list[str]:
    ordered = sorted(items, key=lambda item: (item["order"], item["seq"]))
    return ["\n".join([render_entry(entry)] + entry["notes"]) for entry in ordered]


def render_sequence(items: Sequence[ViewFields], parked: Sequence[ViewFields] = ()) -> str:
    """Render the open entries, then a Parked section when any deferred item is given."""
    lines = [SEQUENCE_HEADER] + render_entries(items)
    if parked:
        lines += [PARKED_HEADER] + render_entries(parked)
    return "\n".join(lines) + "\n"


def task_records(directory: Path, keep_records: bool = False) -> list[Task]:
    tasks_directory = directory / TASKS_DIRECTORY
    if not tasks_directory.is_dir():
        return []
    files = sorted(path for path in tasks_directory.glob("*.md") if not path.name.startswith("_"))
    tasks: list[Task] = []
    for index, path in enumerate(files, start=1):
        record = read_record(path)
        task: Task = {
            "task": record["identity"].get("task", path.stem),
            "index": index,
            "lifecycle": lifecycle_of(record),
            "acceptance": acceptance_status(record),
            "path": str(path),
        }
        if keep_records:
            task["record"] = record
        tasks.append(task)
    return tasks


def load_items(request: Request, keep_records: bool = False) -> list[Item]:
    """Read every work item from the work root, deriving task indexes and counts.

    `keep_records` also keeps each parsed record under `record`, for the board view, which
    reads the same records the sequence view does rather than parsing them a second time.
    """
    work_root = Path(request["work_root"])
    if not work_root.is_dir():
        raise InvalidIdentityError(
            f"no work root at {work_root}; run session-init or point paths.work at the work root",
            work_root=str(work_root),
        )
    items: list[Item] = []
    for directory in sorted(work_root.iterdir()):
        if not directory.is_dir() or not ITEM_DIRECTORY_RE.match(directory.name):
            continue
        record = read_record(directory / INTENT_FILE)
        check_namespace(record["identity"], request.get("namespace"))
        fields = view_fields(record["metadata"], record["identity"]["seq"])
        lifecycle = lifecycle_of(record)
        acceptance = acceptance_status(record)
        tasks = task_records(directory, keep_records)
        item: Item = {
            **fields,
            "lifecycle": lifecycle,
            "acceptance": acceptance,
            "tasks": tasks,
            "task_counts": {
                "total": len(tasks),
                "done": sum(1 for task in tasks if task["lifecycle"] == "done"),
            },
            "path": str(directory / INTENT_FILE),
            "directory": str(directory),
        }
        if keep_records:
            item["record"] = record
        items.append(item)
    return items


def render_task_view(item: Item) -> str:
    counts = item["task_counts"]
    lines = [
        f"# {item['seq']} tasks",
        "",
        TASK_VIEW_HEADER.rstrip("\n"),
        "",
        f"{counts['total']} tasks, {counts['done']} done.",
        "",
        "| Index | Task | Lifecycle |",
        "|---|---|---|",
    ]
    for task in item["tasks"]:
        stale = STALE_LIFECYCLE_SUFFIX if acceptance_is_stale(task["lifecycle"], task.get("acceptance")) else ""
        lines.append(
            f"| {task['index']} | {item['seq']}/{task['task']} | {task['lifecycle']}{stale} |"
        )
    return "\n".join(lines) + "\n"


def holds_text(path: Path, text: str) -> bool:
    try:
        return path.read_bytes() == text.encode("utf-8")
    except OSError:
        return False


def write_generated(path: Path, text: str) -> bool:
    """Write the generated text atomically unless the file already holds it. True when written.

    The comparison is on bytes, so a view that cannot be decoded or read is rewritten, not trusted.
    """
    import tempfile

    if holds_text(path, text):
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", newline="\n", dir=str(path.parent), prefix=".session-flow-view-", delete=False
    )
    with handle:
        handle.write(text)
    os.replace(handle.name, str(path))
    return True


def render(request: Request, touched: set[str] | None = None) -> ResultObject:
    """Write the sequence view of open items and the task views of the touched items.

    Deferred items are listed under a closing Parked section; done and cancelled items leave
    the sequence. Every item keeps its record, and the import round trip still sees all of them
    by re-deriving every entry through `render_sequence`.
    `touched` names the `SEQ` identities whose task views to render; `None` renders every item's.
    A view whose text is unchanged is left alone and absent from `written`.
    The HTML board is written only when the request asks for it or `paths.board` is configured,
    and is reported under `board`, never in `generated` or `written`, so no operation commits it.
    """
    wanted_board = board.board_path(request) is not None
    items = load_items(request, keep_records=wanted_board)
    listed = [item for item in items if item["lifecycle"] in OPEN_STATES]
    parked = [item for item in items if item["lifecycle"] == "deferred"]
    targets = [(Path(request["sequence_path"]), render_sequence(listed, parked))]
    for item in items:
        if not item["tasks"] or (touched is not None and item["seq"] not in touched):
            continue
        path = Path(item["directory"]) / TASKS_DIRECTORY / TASK_VIEW_FILE
        targets.append((path, render_task_view(item)))
    written = [
        {"path": str(path), "digest": digest(text)}
        for path, text in targets
        if write_generated(path, text)
    ]
    result: ResultObject = {
        "sequence": str(request["sequence_path"]),
        "generated": [str(path) for path, _ in targets],
        "items": len(items),
        "written": written,
    }
    if wanted_board:
        result["board"] = board.write_board(request, items, write_generated)
    return result


def acceptance_reason(status: AcceptanceStatus) -> str | None:
    """Why the derived acceptance status blocks this item, or None when it applies."""
    if status["applies"]:
        return None
    if not status["accepted"]:
        return (
            f"no acceptance names the current scope fingerprint {status['fingerprint']}; a breakdown "
            "link alone confers no eligibility"
        )
    return (
        # `accepted_fingerprint` is always set when an acceptance exists and does not apply.
        f"acceptance names {status.get('accepted_fingerprint')} but the scope is now "
        f"{status['fingerprint']}; re-accept the scope or record the edit with a same-meaning decision"
    )


def ineligibility_reasons(item: Item) -> list[str]:
    """Every reason this item cannot be worked. Empty means eligible."""
    reasons: list[str] = []
    if item["lifecycle"] not in ELIGIBLE_STATES:
        reasons.append(
            f"lifecycle is {item['lifecycle']}; only {' or '.join(ELIGIBLE_STATES)} work is eligible"
        )
    if item["needs_breakdown"]:
        reasons.append("the item is still marked (needs breakdown)")
    acceptance = acceptance_reason(item["acceptance"])
    if acceptance is not None:
        reasons.append(acceptance)
    return reasons


def candidate_order(item: Item) -> tuple[int, int, int, str]:
    """Priority, then provenance, then order, then identity: `[auto]` never outranks a request."""
    rank = PRIORITY_RANK.get(item["priority"], len(PRIORITY_RANK))
    return rank, int(item["auto"]), item["order"], item["seq"]


def considered_entry(item: Item) -> ResultObject:
    reasons = ineligibility_reasons(item)
    return {
        "seq": item["seq"],
        "lifecycle": item["lifecycle"],
        "eligible": not reasons,
        "reasons": reasons,
    }


def candidate_payload(item: Item) -> ResultObject:
    return {
        "seq": item["seq"],
        "title": item["title"],
        "lifecycle": item["lifecycle"],
        "priority": item["priority"],
        "order": item["order"],
        "acceptance": item["acceptance"],
        "path": item["path"],
        "tasks": item["tasks"],
        "task_counts": item["task_counts"],
    }


def select(request: Request) -> ResultObject:
    """Return one candidate and the eligibility reasons for every item considered."""
    items = load_items(request)
    requested = request.get("seq")
    if requested:
        wanted = parse_item_id(requested)
        items = [item for item in items if item["seq"] == wanted]
        if not items:
            raise InvalidIdentityError(
                f"no work item {wanted} in {request['work_root']}; capture it before selecting it",
                seq=wanted,
            )
    considered = [considered_entry(item) for item in items]
    open_work = (item for item, entry in zip(items, considered) if entry["eligible"])
    eligible = sorted(open_work, key=candidate_order)
    return {
        "candidate": candidate_payload(eligible[0]) if eligible else None,
        "considered": considered,
        "eligible": len(eligible),
    }
