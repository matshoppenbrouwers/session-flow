"""The live claims of a work root, and which of them a list of paths would write into.

`claims` is read-only. It answers with the same notion of a live claim and the same
normalized-path overlap rule that `claim` enforces: both are imported from `store`, so the rule
has one implementation. The sample pre-commit hook in `pre_commit_claims.py` calls this command
for the staged files; `retire` calls `live_claims` for its no-live-claim gate.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from . import InvalidRequestError, records, store

CLAIMS_KEYS = frozenset({"actor", "paths", "root"})


def live_claims(work_root: Path) -> list[dict[str, Any]]:
    """One entry per live claim (present, no result, not done or cancelled), sorted by record."""
    entries: list[dict[str, Any]] = []
    for path in store.stored_record_paths(Path(work_root)):
        record = records.read_record(path)
        claim = store.live_claim(record)
        if claim is None:
            continue
        identity = record["identity"]
        entries.append(
            {
                "record": records.record_name(identity),
                "seq": identity["seq"],
                "task": identity.get("task"),
                "actor": claim.get("actor"),
                "coordinator": claim.get("coordinator"),
                "host": claim.get("host"),
                "claimed_at": claim.get("claimed_at"),
                "allowed_paths": claim.get(store.ALLOWED_PATHS_FIELD, []),
                "lifecycle": records.lifecycle_of(record),
            }
        )
    return sorted(entries, key=lambda entry: entry["record"])


def held_scopes(entry: dict[str, Any]) -> list[str]:
    return store.claim_scopes({store.ALLOWED_PATHS_FIELD: entry["allowed_paths"]})


def path_forms(path: str, roots: list[str]) -> list[str]:
    """A path as sent and, under each root, in its absolute form, all normalized for comparison."""
    forms = [store.normalized_scope(path)]
    if not os.path.isabs(path):
        forms.extend(store.normalized_scope(os.path.join(root, path)) for root in roots)
    return sorted(set(forms))


def conflicts(
    entries: list[dict[str, Any]], paths: list[str], actor: str | None, roots: list[str]
) -> list[dict[str, Any]]:
    """Each path that another actor's live claim covers, once per conflicting record."""
    found: list[dict[str, Any]] = []
    for path in paths:
        forms = path_forms(path, roots)
        for entry in entries:
            if actor is not None and entry["actor"] == actor:
                continue
            held = store.shared_scopes(held_scopes(entry), forms)
            if held:
                found.append({"path": path, "record": entry["record"], "holder": entry["actor"], "held": held})
    return found


def checked_roots(root: object) -> list[str]:
    if root is None:
        return []
    if not isinstance(root, str) or not os.path.isabs(root):
        raise InvalidRequestError("`root` must be the absolute path the `paths` are relative to", field="root")
    return sorted({os.path.normpath(root), os.path.realpath(root)})


def checked_paths(paths: object) -> list[str]:
    if not isinstance(paths, list) or any(not isinstance(path, str) or not path.strip() for path in paths):
        raise InvalidRequestError("`paths` must be a list of non-empty paths to check", field="paths")
    return list(paths)


def claims(request: dict[str, Any]) -> dict[str, Any]:
    """The `claims` command: list live claims, or check paths against other actors' claims.

    Overlap is data, never an error: the command answers `ok` either way.
    """
    payload = request.get("input")
    payload = {} if payload is None else payload
    if not isinstance(payload, dict):
        raise InvalidRequestError("the `claims` payload must be a JSON object")
    records.check_payload_keys(payload, "claims", CLAIMS_KEYS)
    actor = payload.get("actor")
    if actor is not None and (not isinstance(actor, str) or not actor):
        raise InvalidRequestError("`actor` must name the claim actor whose own claims do not count", field="actor")
    work_root = store.resolved_work_root(request)
    entries = live_claims(work_root)
    answer: dict[str, Any] = {"work_root": str(work_root), "claims": entries}
    if actor is not None or "paths" in payload:
        answer["actor"] = actor
    if actor is not None:
        for entry in entries:
            entry["own"] = entry["actor"] == actor
    if "paths" in payload:
        paths = checked_paths(payload["paths"])
        roots = checked_roots(payload.get("root"))
        found = conflicts(entries, paths, actor, roots)
        answer["checked"] = sorted({form for path in paths for form in path_forms(path, roots)})
        answer["conflicts"] = found
        answer["overlap"] = bool(found)
    return answer
