"""The generated HTML backlog board: one self-contained, read-only page over the work root.

The board is a view like the sequence and the task views: it is derived from the records
that `views.load_items` reads, never parsed a second time, and it is replaceable output, never
an authority. It is one file with its stylesheet, script and data inline, so it opens from
`file://` with no build step and no request. A Content-Security-Policy in the page allows only
that one stylesheet and that one script, by hash, and nothing else.

Record text is untrusted input here. The data is embedded as JSON that cannot close its script
element or open a comment, the script renders every value as text, and every link is built
from a fixed file name inside the item's directory, so no record value ever reaches an `href`.

The page is deterministic: the same records give the same bytes. It carries no time of
rendering, and its links are relative to the board's own directory. It does show what the records
hold, which includes the absolute checkout and root paths of an `assignment` and a claim's host.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from session_flow import records

if TYPE_CHECKING:
    from session_flow._types import JSONObject, JSONValue, Record, Request, ResultObject
    from session_flow.views import Item, Task

BOARD_FILE = "board.html"
ASSETS_DIRECTORY = Path(__file__).with_name("assets")
TEMPLATE_FILE = "board.html"
STYLE_FILE = "board.css"
SCRIPT_FILE = "board.js"
BOARD_FORMAT = 1
PLACEHOLDER_RE = re.compile(r"\{\{([A-Z_]+)\}\}")
SPEC_FILE = "spec.md"
PLAN_FILE = "plan.md"
TASK_STATES_DONE = ("done",)

COLUMNS = [
    {"id": "captured", "label": "Captured", "states": ["captured"]},
    {"id": "accepted", "label": "Accepted", "states": ["accepted"]},
    {"id": "active", "label": "Active", "states": ["active", "blocked"]},
    {"id": "done", "label": "Done", "states": ["done", "cancelled"]},
]
PARKED = {
    "id": "parked",
    "label": "Parked",
    "states": ["deferred"],
    "note": "Deferred items: kept for later and never selected.",
}

Writer = Callable[[Path, str], bool]


def board_path(request: Request) -> Path | None:
    """Where the board goes: `paths.board` when configured, beside the sequence on request, or nowhere."""
    configured = request.get("board_path")
    if isinstance(configured, str) and configured:
        return Path(configured)
    if request.get("html"):
        return Path(request["sequence_path"]).with_name(BOARD_FILE)
    return None


def text(value: JSONValue) -> str | None:
    """A record value that should be a string, or None when it is anything else."""
    return value if isinstance(value, str) else None


def texts(value: JSONValue) -> list[str]:
    """A record value that should be a list of strings, keeping only the strings."""
    return [entry for entry in entries(value) if isinstance(entry, str)]


def mapping(value: JSONValue) -> JSONObject:
    """A record value that should be an object, or an empty one."""
    return value if isinstance(value, dict) else {}


def entries(value: JSONValue) -> list[JSONValue]:
    """A record value that should be a list, or an empty one."""
    return value if isinstance(value, list) else []


def kept_record(entry: Item | Task) -> Record:
    """The record `views.load_items(keep_records=True)` kept on an item or task."""
    record = entry.get("record")
    if record is None:
        raise KeyError("record")
    return record


def href(target: Path, base: Path) -> str:
    """A relative link from the board's directory to a file the runtime named, never to record text."""
    from urllib.parse import quote
    try:
        relative = os.path.relpath(str(target), str(base))
    except ValueError:
        return target.resolve().as_uri()
    return "/".join(quote(part) for part in Path(relative).as_posix().split("/"))


def claim_view(value: JSONValue) -> ResultObject | None:
    from session_flow import store
    if not isinstance(value, dict):
        return None
    claim = value
    return {
        "actor": text(claim.get("actor")),
        "coordinator": text(claim.get("coordinator")),
        "host": text(claim.get("host")),
        "claimed_at": text(claim.get("claimed_at")),
        "allowed_paths": texts(claim.get(store.ALLOWED_PATHS_FIELD)),
    }


def result_view(value: JSONValue) -> ResultObject | None:
    if not isinstance(value, dict):
        return None
    result = value
    return {
        "outcome": text(result.get("outcome")),
        "summary": text(result.get("summary")),
        "recorded_at": text(result.get("recorded_at")),
    }


def evidence_views(record: Record) -> list[ResultObject]:
    """Every evidence entry, and whether it was gathered against the current scope fingerprint."""
    fingerprint: str = records.scope_fingerprint(record)
    views: list[ResultObject] = []
    for value in entries(record["metadata"].get(records.EVIDENCE_KEY)):
        if not isinstance(value, dict):
            continue
        entry = mapping(value)
        views.append(
            {
                "criteria": text(entry.get("criteria")),
                "result": text(entry.get("result")),
                "applies": entry.get("fingerprint") == fingerprint,
                "fingerprint": text(entry.get("fingerprint")),
                "recorded_at": text(entry.get("recorded_at")),
                "actor": text(entry.get("actor")),
                "source": text(entry.get("source")),
                "revision": text(entry.get("revision")),
                "environment": text(entry.get("environment")),
                "limitations": text(entry.get("limitations")),
            }
        )
    return views


def evidence_summary(evidence: list[ResultObject]) -> dict[str, int]:
    return {
        "current_pass": sum(1 for entry in evidence if entry["applies"] and entry["result"] == "pass"),
        "current_fail": sum(1 for entry in evidence if entry["applies"] and entry["result"] == "fail"),
        "stale": sum(1 for entry in evidence if not entry["applies"]),
        "total": len(evidence),
    }


def acceptance_view(record: Record) -> ResultObject:
    status = records.acceptance_status(record)
    held = mapping(record["metadata"].get(records.ACCEPTANCE_KEY))
    return {
        "accepted": bool(status["accepted"]),
        "applies": bool(status["applies"]),
        "stale": bool(status["accepted"]) and not status["applies"],
        "fingerprint": status["fingerprint"],
        "accepted_at": text(held.get("accepted_at")),
        "actor": text(held.get("actor")),
    }


def delivery_view(metadata: JSONObject) -> ResultObject | None:
    if not isinstance(metadata.get(records.DELIVERY_KEY), dict):
        return None
    delivery = mapping(metadata.get(records.DELIVERY_KEY))
    return {
        "required": delivery.get("required") is True,
        "target": text(delivery.get("target")),
        "repository": text(delivery.get("repository")),
        "delivered_at": text(delivery.get(records.DELIVERY_RECEIPT_KEY)),
    }


def timestamps(metadata: JSONObject) -> list[str]:
    """Every recorded time on a record, for its last change. No time of rendering is used."""
    from session_flow import store
    found = [
        text(mapping(metadata.get("provenance")).get("captured_at")),
        text(mapping(metadata.get(records.ACCEPTANCE_KEY)).get("accepted_at")),
        text(mapping(metadata.get(records.ACCEPTANCE_KEY)).get("rebound_at")),
        text(mapping(metadata.get(store.CLAIM_FIELD)).get("claimed_at")),
        text(mapping(metadata.get(store.RESULT_FIELD)).get("recorded_at")),
        text(mapping(metadata.get(records.DELIVERY_KEY)).get(records.DELIVERY_RECEIPT_KEY)),
    ]
    for key, field in ((records.SCOPE_CHECKS_KEY, "at"), (records.EVIDENCE_KEY, "recorded_at")):
        for entry in entries(metadata.get(key)):
            found.append(text(mapping(entry).get(field)))
    return [stamp for stamp in found if stamp]


def assignment_view(metadata: JSONObject) -> JSONObject | None:
    assignment = metadata.get("assignment")
    return mapping(assignment) if isinstance(assignment, dict) else None


def lifecycles_by_name(items: list[Item]) -> dict[str, str]:
    """The lifecycle of every loaded record, by `SEQ-NNN` and `SEQ-NNN/TASK`."""
    known: dict[str, str] = {}
    for item in items:
        known[item["seq"]] = item["lifecycle"]
        for task in item["tasks"]:
            known[f"{item['seq']}/{task['task']}"] = task["lifecycle"]
    return known


def task_view(item: Item, task: Task, known: dict[str, str], base: Path) -> ResultObject:
    from session_flow import store
    record = kept_record(task)
    metadata = record["metadata"]
    depends_on = texts(metadata.get(store.DEPENDS_FIELD))
    waiting_on = [name for name in depends_on if known.get(name) not in TASK_STATES_DONE]
    acceptance = acceptance_view(record)
    live = store.live_claim(record)
    return {
        "task": task["task"],
        "name": f"{item['seq']}/{task['task']}",
        "title": text(metadata.get("title")),
        "lifecycle": task["lifecycle"],
        "index": task["index"],
        "depends_on": depends_on,
        "waiting_on": waiting_on,
        "allowed_paths": texts(metadata.get(store.ALLOWED_PATHS_FIELD)),
        "claim": claim_view(live),
        "result": result_view(metadata.get(store.RESULT_FIELD)),
        "evidence": evidence_views(record),
        "acceptance": acceptance,
        "assignment": assignment_view(metadata),
        "ready": (
            task["lifecycle"] == records.LIFECYCLE_ACCEPTED
            and acceptance["applies"]
            and live is None
            and not waiting_on
        ),
        "links": {"record": href(Path(task["path"]), base)},
    }


def command(label: str, text_: str) -> dict[str, str]:
    return {"label": label, "command": text_}


def suggested_commands(view: ResultObject) -> list[dict[str, str]]:
    """The commands to copy for an item in its state. The page runs none of them."""
    seq, lifecycle, tasks = view["seq"], view["lifecycle"], view["tasks"]
    if lifecycle == "captured":
        if view["needs_breakdown"]:
            return [command("Groom the backlog", "/session-groom")]
        return [
            command("Design and accept", f"/session-research-design {seq}"),
            command("Work this item", f"/session-next {seq}"),
        ]
    if lifecycle == "blocked":
        return [
            command("Check status", f"/session-status {seq}"),
            command("Diagnose the blocker", f"/session-debug {seq}"),
        ]
    if lifecycle == "done":
        return [command("Check status", f"/session-status {seq}")]
    if lifecycle not in ("accepted", "active"):
        return []
    if view["acceptance"]["stale"]:
        return [command("Re-accept the changed scope", f"/session-status {seq}")]
    ready = [task["task"] for task in tasks if task["ready"]]
    if ready:
        return [command("Dispatch ready tasks", f"/session-delegation {seq} {' '.join(ready)}")]
    if tasks and all(task["lifecycle"] == "done" for task in tasks):
        return [command("Verify against the accepted scope", f"/session-verify {seq}")]
    if tasks:
        return [command("Check status", f"/session-status {seq}")]
    if lifecycle == "accepted":
        return [command("Work this item", f"/session-next {seq}")]
    return [command("Verify against the accepted scope", f"/session-verify {seq}")]


def item_view(item: Item, known: dict[str, str], base: Path) -> ResultObject:
    from session_flow import store
    record = kept_record(item)
    metadata = record["metadata"]
    directory = Path(item["directory"])
    tasks = [task_view(item, task, known, base) for task in item["tasks"]]
    evidence = evidence_views(record)
    stamps = timestamps(metadata) + [
        stamp for task in item["tasks"] for stamp in timestamps(kept_record(task)["metadata"])
    ]
    links: dict[str, str | None] = {"intent": href(directory / records.INTENT_FILE, base)}
    for role, name in (("spec", SPEC_FILE), ("plan", PLAN_FILE)):
        links[role] = href(directory / name, base) if (directory / name).is_file() else None
    revision = metadata.get("revision")
    view: ResultObject = {
        "seq": item["seq"],
        "title": item["title"],
        "lifecycle": item["lifecycle"],
        "priority": item["priority"]
        if isinstance(item["priority"], str)  # pyright: ignore[reportUnnecessaryIsInstance]  # defensive: library callers pass hand-built items
        else records.DEFAULT_PRIORITY,
        "order": item["order"],
        "revision": revision if type(revision) is int else None,
        "origin": "auto" if item["auto"] else "requested",
        "kind": "tasks" if tasks else "compact",
        "needs_breakdown": item["needs_breakdown"],
        "acceptance": acceptance_view(record),
        "last_change": max(stamps) if stamps else None,
        "scope": record["scope"],
        "body": record["body"],
        "annotations": texts(item["annotations"]),
        "notes": texts(item["notes"]),
        "links": links,
        "depends_on": texts(metadata.get(store.DEPENDS_FIELD)),
        "allowed_paths": texts(metadata.get(store.ALLOWED_PATHS_FIELD)),
        "claim": claim_view(store.live_claim(record)),
        "result": result_view(metadata.get(store.RESULT_FIELD)),
        "evidence": evidence,
        "evidence_summary": evidence_summary(evidence),
        "delivery": delivery_view(metadata),
        "assignment": assignment_view(metadata),
        "task_counts": dict(item["task_counts"]),
        "tasks": tasks,
    }
    view["commands"] = suggested_commands(view)
    return view


def board_data(request: Request, items: list[Item], path: Path) -> ResultObject:
    """The data the page renders: the loaded items in sequence order, with derived state."""
    base = path.parent
    known = lifecycles_by_name(items)
    ordered = sorted(items, key=lambda item: (item["order"], item["seq"]))
    return {
        "format": BOARD_FORMAT,
        "project": Path(request["project_root"]).name,
        "sequence_href": href(Path(request["sequence_path"]), base),
        "columns": COLUMNS,
        "parked": PARKED,
        "states": list(records.LIFECYCLE_STATES),
        "priorities": sorted(records.PRIORITY_RANK, key=lambda name: records.PRIORITY_RANK[name]),
        "items": [item_view(item, known, base) for item in ordered],
    }


def embed_json(data: object) -> str:
    """JSON that cannot end its script element, open a comment, or break a line in a script."""
    encoded = json.dumps(data, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return encoded.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def source_hash(source: str) -> str:
    import base64
    return "'sha256-" + base64.b64encode(hashlib.sha256(source.encode("utf-8")).digest()).decode("ascii") + "'"


def content_security_policy(style: str, script: str) -> str:
    """Nothing loads and nothing runs except the page's own stylesheet and script."""
    return (
        f"default-src 'none'; script-src {source_hash(script)}; style-src {source_hash(style)}; "
        "img-src 'none'; base-uri 'none'; form-action 'none'"
    )


def read_asset(name: str) -> str:
    return (ASSETS_DIRECTORY / name).read_text(encoding="utf-8")


def render_board(request: Request, items: list[Item], path: Path) -> str:
    """Fill the page template in one pass, so no inserted text is read as a placeholder."""
    import html
    style, script = read_asset(STYLE_FILE), read_asset(SCRIPT_FILE)
    values = {
        "CSP": html.escape(content_security_policy(style, script), quote=True),
        "TITLE": html.escape("Backlog · " + Path(request["project_root"]).name, quote=True),
        "STYLE": style,
        "SCRIPT": script,
        "DATA": embed_json(board_data(request, items, path)),
    }

    def fill(match: "re.Match[str]") -> str:
        name = match.group(1)
        if name not in values:
            raise ValueError(f"the board template names an unknown placeholder {{{{{name}}}}}")
        return values[name]

    page = PLACEHOLDER_RE.sub(fill, read_asset(TEMPLATE_FILE))
    return page if page.endswith("\n") else page + "\n"


def write_board(request: Request, items: list[Item], write: Writer) -> ResultObject | None:
    """Render and write the board when one is wanted. A failure is reported, never raised.

    The board is written after the records and the other views, so a failure here must not
    turn a recorded mutation into an error.
    """
    path = board_path(request)
    if path is None:
        return None
    try:
        page = render_board(request, items, path)
        written = write(path, page)
    except Exception as failure:  # noqa: BLE001 - a view never fails the write it follows
        return {
            "path": str(path),
            "written": False,
            "reason": f"the board could not be written ({failure}); fix the cause and run render --html",
        }
    return {"path": str(path), "written": written, "digest": records.digest(page)}
