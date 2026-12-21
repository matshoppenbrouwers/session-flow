"""Isolate a Git working tree and replay the audited delta without touching the source."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TypedDict, cast


class Batch(TypedDict):
    files: dict[str, str]
    evidence: str


class State(TypedDict):
    root: str
    head: str
    name: str
    paths: list[str]
    inventory: list[str]
    omitted: list[str]
    baseline: dict[str, str]
    batches: list[Batch]
    combined: str
    patch: str


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def git(cwd: Path, *args: str, data: bytes = b"") -> bytes:
    # Never pick up the caller's index, repository or external diff command.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_CEILING_DIRECTORIES"] = str(cwd.parent)
    result = subprocess.run(
        ["git", "--no-optional-locks", *args], cwd=cwd, env=env,
        input=data, capture_output=True,
    )
    if result.returncode and not (args[0] == "diff" and result.returncode == 1):
        raise ValueError(result.stderr.decode(errors="replace").strip() or "Git operation failed")
    return result.stdout


def digest(path: Path) -> str:
    mode = "x" if path.stat().st_mode & stat.S_IXUSR else "-"
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    return mode + hasher.hexdigest()


def regular(root: Path, name: str) -> bool:
    path = root / name
    return path.is_file() and path.resolve() == path


def listing(root: Path, *args: str) -> set[str]:
    raw = git(root, "--literal-pathspecs", "ls-files", "-z", *args)
    return set(filter(None, raw.decode().split("\0")))


def snapshot(root: Path, paths: list[str], name: str) -> State:
    require(re.fullmatch(r"\d{4}-\d\d-\d\d-[a-z0-9][a-z0-9-]*", name) is not None,
            "use YYYY-MM-DD-label for --name")
    require(git(root, "rev-parse", "--show-prefix") == b"\n", "--root must be the Git root")
    head = git(root, "rev-parse", "--verify", "HEAD").decode().strip()
    tracked = listing(root, "--cached")
    available = tracked | listing(root, "--others", "--exclude-standard")
    selected: set[str] = set()
    for arg in paths:
        path = Path(arg)
        require(not path.is_absolute() and ".." not in path.parts, f"invalid scope: {arg}")
        matches = {f for f in available if path == Path(f) or path in Path(f).parents}
        require(bool(matches), f"no Git-visible files under {arg}")
        selected.update(matches)
    names = sorted(tracked | selected)
    baseline = {f: digest(root / f) for f in names if regular(root, f)}
    return State(
        root=str(root), head=head, paths=paths, name=name,
        inventory=sorted(selected.intersection(baseline)), omitted=sorted(set(names) - baseline.keys()),
        baseline=baseline, batches=[], combined="", patch="",
    )


def copy_file(source: Path, target: Path, name: str) -> None:
    dest = target / name
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(source / name, dest, follow_symlinks=False)


def save(out: Path, state: State) -> None:
    with tempfile.NamedTemporaryFile("w", dir=out, delete=False, encoding="utf-8") as file:
        json.dump(state, file, indent=2, sort_keys=True)
        file.write("\n")
    os.replace(file.name, out / "state.json")


def load_state(out: Path) -> State:
    data = json.loads((out / "state.json").read_text(encoding="utf-8"))
    error = "invalid checkpoint format; start a fresh audit"
    require(isinstance(data, dict), error)
    for key in ("root", "head", "name", "combined", "patch"):
        require(isinstance(data.get(key), str), error)
    for key in ("paths", "inventory", "omitted", "batches"):
        require(isinstance(data.get(key), list), error)
    for key in ("paths", "inventory", "omitted"):
        require(all(isinstance(item, str) for item in data[key]), error)
    require(bool(data["paths"]) and bool(data["inventory"]), error)
    require(isinstance(data.get("baseline"), dict), error)
    require(all(isinstance(value, str) for value in data["baseline"].values()), error)
    for batch in data["batches"]:
        require(isinstance(batch, dict), error)
        require(isinstance(batch.get("evidence"), str) and bool(batch["evidence"].strip()), error)
        require(isinstance(batch.get("files"), dict), error)
        require(all(isinstance(value, str) for value in batch["files"].values()), error)
    return cast(State, data)


def start(root: Path, out: Path, paths: list[str], name: str) -> State:
    require(root != out and root not in out.parents, "--out must be outside the source checkout")
    state = snapshot(root, paths, name)
    require(bool(state["inventory"]), "no regular files in scope")
    out.mkdir(mode=0o700)
    for file in state["baseline"]:
        copy_file(root, out / "candidate", file)
    return state


def inspect_candidate(out: Path, state: State) -> dict[str, str]:
    root = Path(state["root"]).resolve()
    require(root != out and root not in out.parents and out not in root.parents,
            "source and audit directories must be separate")
    current = snapshot(root, state["paths"], state["name"])
    for key in ("head", "baseline", "inventory", "omitted"):
        require(current[key] == state[key], f"source {key} changed; start a fresh audit")
    candidate = out / "candidate"
    require(candidate.is_dir() and not candidate.is_symlink(), "invalid candidate directory")
    for path in candidate.rglob("*"):
        require(not path.is_symlink(), f"unexpected link: {path}")
        require(path.is_dir() or path.relative_to(candidate).as_posix() in state["baseline"],
                f"unexpected candidate file: {path}")
    scope = set(state["inventory"])
    reviewed: dict[str, str] = {}
    for batch in state["batches"]:
        files = batch["files"]
        require(bool(files) and files.keys() <= scope - reviewed.keys(),
                "inconsistent checkpoint; start a fresh audit")
        reviewed.update(files)
    changes: dict[str, str] = {}
    for file, before in state["baseline"].items():
        require(regular(candidate, file), f"missing or unsafe candidate file: {file}")
        after = digest(candidate / file)
        require(after[0] == before[0], f"mode changed: {file}")
        if file in reviewed:
            require(after == reviewed[file], f"already reviewed file changed: {file}")
        if after != before:
            require(file in scope, f"out-of-scope change: {file}")
            changes[file] = after
    return changes


def verified_patch(out: Path, state: State, changes: dict[str, str]) -> bytes:
    if not changes:
        return b""
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        directory = Path(tmp)
        before, after = directory / "a", directory / "b"
        for file in changes:
            copy_file(Path(state["root"]), before, file)
            copy_file(out / "candidate", after, file)
            require(digest(before / file) == state["baseline"][file], f"stale source: {file}")
        patch = git(directory, "diff", "--no-index", "--no-prefix", "--no-ext-diff",
                    "--no-textconv", "--binary", "--", "a", "b")
        git(before, "apply", "--check", "-", data=patch)
        git(before, "apply", "-", data=patch)
        for file, expected in changes.items():
            require(digest(before / file) == expected, f"patch replay differs: {file}")
        return patch


def publish(out: Path, patch: Path, state: State, changes: dict[str, str]) -> None:
    data = verified_patch(out, state, changes)
    if patch.exists() or patch.is_symlink():
        # A previous finish may have stopped after writing the patch, before saving state.
        require(bool(data) and not patch.is_symlink() and patch.read_bytes() == data,
                "another patch exists at the requested destination")
    elif data:
        with patch.open("xb") as file:
            file.write(data)
    if data:
        state["patch"] = digest(patch)


def run(args: argparse.Namespace) -> None:
    out = Path(args.out).resolve()
    if args.command == "start":
        state = start(Path(args.root).resolve(), out, args.files, args.name)
    else:
        state = load_state(out)
    changes = inspect_candidate(out, state)
    done = {file for batch in state["batches"] for file in batch["files"]}
    pending = set(state["inventory"]) - done
    patch = out / (state["name"] + ".patch")
    if args.command in ("checkpoint", "finish"):
        require(not state["combined"], "audit already finished")
        evidence = str(args.evidence).strip()
        require(bool(evidence), "describe the checks and their results")
        if args.command == "checkpoint":
            files = set(args.files)
            require(files <= pending, "use exact outstanding inventory paths")
            require(changes.keys() <= done | files, "unreviewed changes outside this batch")
            hashes = {f: changes.get(f, state["baseline"][f]) for f in files}
            state["batches"].append(Batch(files=hashes, evidence=evidence))
            pending -= files
        else:
            require(not pending, "outstanding files remain")
            publish(out, patch, state, changes)
            state["combined"] = evidence
    if state["combined"]:
        require(not pending and bool(changes) == bool(state["patch"]), "inconsistent final checkpoint")
    if state["patch"]:
        require(not patch.is_symlink() and digest(patch) == state["patch"], "saved patch changed")
    if args.command != "resume":
        save(out, state)
    print(json.dumps({
        "state": str(out / "state.json"), "candidate": str(out / "candidate"),
        "omitted": state["omitted"], "pending": sorted(pending),
        "in_progress": sorted(changes.keys() & pending), "changed": sorted(changes),
        "finished": bool(state["combined"]), "patch": str(patch) if state["patch"] else None,
    }, indent=2))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for action in ("start", "resume", "checkpoint", "finish"):
        command = commands.add_parser(action)
        command.add_argument("--out", required=True)
        if action == "start":
            command.add_argument("--root", required=True)
            command.add_argument("--name", required=True)
        if action in ("checkpoint", "finish"):
            command.add_argument("--evidence", required=True)
        if action in ("start", "checkpoint"):
            command.add_argument("files", nargs="+")
    try:
        run(parser.parse_args())
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"audit: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
