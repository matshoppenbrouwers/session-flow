"""Identity allocation across clones: identities on other refs, and the shared registry.

A work root allocates the next `SEQ` from what one checkout holds. Two clones of
one repository hold different things, so each can mint the same identity. This
module adds the two sources a checkout cannot see by looking at its own files:

- `ids_on_refs` reads the item directories under the work root on every local
  and remote-tracking ref of the repository. It uses no network and is always
  on: an identity that another fetched branch holds is taken.
- The registry is one ref on a named remote. Its tip holds the highest identity
  handed out for the namespace. A reservation appends one commit and pushes it
  without force, so the remote accepts one of two competing reservations and the
  other re-reads and retries. A namespace opts in through `allocation` in
  namespace.json, because a reservation pushes to the remote.

When a namespace is bound to a registry that cannot be read or written, the
reservation fails. An identity minted from local knowledge alone could be one
that another clone already holds, and nothing would show it until both merge.
"""

from __future__ import annotations

import json
import os
import random
import re
import subprocess
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Callable, cast

from session_flow import (
    AllocationUnavailableError,
    InvalidIdentityError,
    InvalidRequestError,
    SessionFlowError,
    UnsupportedFormatError,
)

if TYPE_CHECKING:
    from session_flow._types import JSONValue, RegistryBinding, RegistryState

GIT_TIMEOUT = 60
REGISTRY_FILE = "ids.json"
REGISTRY_FORMAT = 1
DEFAULT_REMOTE = "origin"
DEFAULT_REF = "refs/heads/session-flow/ids"
TRACKING_PREFIX = "refs/session-flow/registry/"
LOCAL = "local"
REGISTRY = "registry"
ATTEMPTS = 6
HIGHEST_NUMBER = 999999
RETRY_DELAY = (0.05, 0.3)
SETTING_KEYS = frozenset({"remote", "ref"})
REQUEST_KEYS = SETTING_KEYS | frozenset({"floor"})
REMOTE_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
REF_RE = re.compile(r"refs/[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)+")
REFUSED_REF_PREFIXES = ("refs/tags/", "refs/remotes/", "refs/pull/", TRACKING_PREFIX)
ITEM_DIRECTORY_RE = re.compile(r"^seq-([0-9]{3,6})$")
FALLBACK_IDENTITY = ["-c", "user.name=session-flow", "-c", "user.email=session-flow@localhost"]
UNKNOWN_FETCH_OPTION = "no-write-fetch-head"


def item_id(number: int) -> str:
    return "SEQ-%03d" % number


def git(work_root: Path, arguments: list[str], text_input: str | None = None) -> subprocess.CompletedProcess[str] | None:
    """Run git without a terminal prompt, so a missing credential fails instead of waiting."""
    try:
        return subprocess.run(
            ["git", "-C", str(work_root)] + arguments,
            input=text_input,
            capture_output=True,
            text=True,
            check=False,
            timeout=GIT_TIMEOUT,
            env=dict(os.environ, GIT_TERMINAL_PROMPT="0"),
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None


def succeeded(completed: subprocess.CompletedProcess[str] | None) -> bool:
    return completed is not None and completed.returncode == 0


def git_value(work_root: Path, arguments: list[str], text_input: str | None = None) -> str | None:
    completed = git(work_root, arguments, text_input)
    return completed.stdout.strip() if completed is not None and succeeded(completed) else None


def diagnostic(completed: subprocess.CompletedProcess[str] | None) -> str:
    """One line saying why a git command failed, preferring the remote's own refusal."""
    if completed is None:
        return "git is not installed or did not answer in time"
    for line in (completed.stdout or "").splitlines():
        fields = line.split("\t")
        if fields[0] == "!" and len(fields) == 3:
            return fields[2].strip()
    lines = (completed.stderr or completed.stdout or "").strip().splitlines()
    return lines[0] if lines else "no diagnostic"


def valid_ref(value: JSONValue) -> bool:
    if not isinstance(value, str) or not REF_RE.fullmatch(value) or ".." in value:
        return False
    if value.startswith(REFUSED_REF_PREFIXES):
        return False
    return not any(part.endswith((".", ".lock")) for part in value.split("/"))


def parse_binding(value: JSONValue, valid: frozenset[str], error: type[SessionFlowError]) -> RegistryBinding:
    if not isinstance(value, dict):
        raise error(
            "`allocation` must be \"local\" or an object such as "
            f"{{\"remote\": \"{DEFAULT_REMOTE}\", \"ref\": \"{DEFAULT_REF}\"}}",
            allocation=value,
        )
    unknown = sorted(set(value) - valid)
    if unknown:
        raise error(
            f"`allocation` does not read {', '.join(unknown)}; valid keys are {', '.join(sorted(valid))}",
            unknown=unknown,
        )
    remote = value.get("remote", DEFAULT_REMOTE)
    if not isinstance(remote, str) or not REMOTE_NAME_RE.fullmatch(remote):
        raise error(
            f"{remote!r} is not a Git remote name; set `allocation.remote` to the configured "
            f"remote that every clone shares, or omit it to use {DEFAULT_REMOTE}",
            remote=remote,
        )
    ref = value.get("ref", DEFAULT_REF)
    if not valid_ref(ref):
        raise error(
            f"{ref!r} cannot hold the identity registry; set `allocation.ref` to a full ref name "
            f"such as {DEFAULT_REF}, outside refs/tags, refs/remotes and refs/pull",
            ref=ref,
        )
    # `valid_ref` accepted `ref` as a str just now.
    return {"remote": remote, "ref": cast("str", ref)}


def parse_setting(value: JSONValue) -> str | RegistryBinding | None:
    """The setting stored in namespace.json: a registry binding, "local", or None when it says nothing."""
    if value is None or value == LOCAL:
        return cast("str | None", value)  # None, or equal to the str "local"
    return parse_binding(value, SETTING_KEYS, InvalidIdentityError)


def binding_on_default_branch(work_root: Path, namespace: str, filename: str) -> RegistryBinding | None:
    """The registry binding a remote's default branch records for this namespace, or None.

    A checkout of a branch that predates the binding would otherwise allocate from
    local knowledge while every other clone reserves through the registry.
    """
    prefix = git_value(work_root, ["rev-parse", "--show-prefix"])
    heads = git_value(work_root, ["for-each-ref", "--format=%(refname)", "refs/remotes/*/HEAD"])
    if prefix is None or not heads:
        return None
    for head in sorted(heads.split()):
        shown = git_value(work_root, ["cat-file", "blob", f"{head}:{prefix}{filename}"])
        try:
            document: JSONValue = json.loads(shown) if shown else None
            if isinstance(document, dict) and document.get("namespace") == namespace:
                setting = parse_setting(document.get("allocation"))
                if isinstance(setting, dict):
                    return setting
        except (ValueError, InvalidIdentityError):
            continue
    return None


def parse_request(value: JSONValue) -> tuple[RegistryBinding | None, int]:
    """The binding a bind-namespace payload asks for, and the floor to register with it."""
    if value == LOCAL:
        return None, 0
    binding = parse_binding(value, REQUEST_KEYS, InvalidRequestError)
    # `parse_binding` refused anything but an object just now.
    floor = cast("dict[str, JSONValue]", value).get("floor", 0)
    if type(floor) is not int or not 0 <= floor <= HIGHEST_NUMBER:
        raise InvalidRequestError(
            "`allocation.floor` must be a whole number: the highest identity number already in use "
            f"anywhere, so the registry starts above it, and at most {HIGHEST_NUMBER}",
            floor=floor,
        )
    return binding, floor


def ids_on_refs(work_root: Path) -> set[str]:
    """Identities whose item directory stands under the work root on any local or remote-tracking ref."""
    prefix = git_value(work_root, ["rev-parse", "--show-prefix"])
    if prefix is None:
        return set()
    tips = git_value(work_root, ["for-each-ref", "--format=%(objectname)", "refs/heads", "refs/remotes"])
    found: set[str] = set()
    for tip in sorted(set((tips or "").split())):
        tree = f"{tip}:{prefix.rstrip('/')}"
        listed = git_value(work_root, ["ls-tree", "--full-tree", "-d", "--name-only", tree])
        for name in (listed or "").splitlines():
            match = ITEM_DIRECTORY_RE.match(name)
            if match:
                found.add("SEQ-" + match.group(1))
    return found


def unavailable(binding: RegistryBinding, reason: str) -> AllocationUnavailableError:
    return AllocationUnavailableError(
        f"cannot reserve an identity: {reason}. This namespace allocates through {binding['ref']} on "
        f"the remote {binding['remote']}, so no identity was taken and nothing was written. Put "
        "that right and run the command again; never choose a SEQ by hand",
        remote=binding["remote"],
        ref=binding["ref"],
    )


def tracking_ref(binding: RegistryBinding) -> str:
    return TRACKING_PREFIX + binding["remote"]


def fetch_registry(work_root: Path, binding: RegistryBinding) -> subprocess.CompletedProcess[str] | None:
    """Fetch the registry into its own tracking ref, leaving FETCH_HEAD to the user where Git allows."""
    refspec = f"+{binding['ref']}:{tracking_ref(binding)}"
    arguments = ["fetch", "--no-tags", "--no-write-fetch-head", binding["remote"], refspec]
    fetched = git(work_root, arguments)
    if fetched is not None and fetched.returncode != 0 and UNKNOWN_FETCH_OPTION in (fetched.stderr or ""):
        arguments.remove("--no-write-fetch-head")
        fetched = git(work_root, arguments)
    return fetched


def remote_tip(work_root: Path, binding: RegistryBinding) -> str | None:
    """The registry commit on the remote, present locally, or None when the ref does not exist yet."""
    remote, ref = binding["remote"], binding["ref"]
    located = git(work_root, ["remote", "get-url", remote])
    if located is None:
        raise unavailable(binding, diagnostic(located))
    if located.returncode != 0:
        raise unavailable(binding, f"the repository holding {work_root} has no Git remote named {remote}")
    pushed_to = git_value(work_root, ["remote", "get-url", "--push", "--all", remote])
    if (pushed_to or "").split() != [located.stdout.strip()]:
        raise unavailable(
            binding,
            f"the remote {remote} pushes to another URL than it fetches from, so a reservation "
            "would be written where no other clone reads it",
        )
    listed = git(work_root, ["ls-remote", "--refs", remote, ref])
    if listed is None or not succeeded(listed):
        raise unavailable(binding, f"the remote did not answer ({diagnostic(listed)})")
    tips = [line.split()[0] for line in listed.stdout.splitlines() if line.split()[1:] == [ref]]
    if not tips:
        return None
    if not succeeded(git(work_root, ["cat-file", "-e", tips[0] + "^{commit}"])):
        fetched = fetch_registry(work_root, binding)
        if not succeeded(fetched) or not succeeded(git(work_root, ["cat-file", "-e", tips[0] + "^{commit}"])):
            raise unavailable(binding, f"the registry could not be fetched ({diagnostic(fetched)})")
    return tips[0]


def read_registry(work_root: Path, binding: RegistryBinding, tip: str, namespace: str) -> int:
    """The highest identity number the registry commit records for this namespace."""
    shown = git(work_root, ["cat-file", "blob", f"{tip}:{REGISTRY_FILE}"])
    if shown is None:
        raise unavailable(binding, diagnostic(shown))
    document: JSONValue
    try:
        document = json.loads(shown.stdout) if succeeded(shown) else None
    except ValueError:
        document = None
    if not isinstance(document, dict):
        raise InvalidIdentityError(
            f"{binding['ref']} on {binding['remote']} holds no readable {REGISTRY_FILE}, so it is not "
            "an identity registry; bind the namespace to a ref that nothing else writes",
            ref=binding["ref"],
        )
    if document.get("format") != REGISTRY_FORMAT:
        raise UnsupportedFormatError(
            f"the identity registry at {binding['ref']} declares format {document.get('format')!r} and "
            f"this runtime reads {REGISTRY_FORMAT}; upgrade session-flow before reserving",
            format=document.get("format"),
        )
    if document.get("namespace") != namespace:
        raise InvalidIdentityError(
            f"{binding['ref']} on {binding['remote']} is the identity registry of namespace "
            f"{document.get('namespace')}, not {namespace}; bind this work root to a ref of its own",
            namespace=document.get("namespace"),
        )
    highest = document.get("highest")
    if type(highest) is not int or highest < 0:
        raise InvalidIdentityError(
            f"the identity registry at {binding['ref']} has no whole-number `highest`; repair the "
            "ref before reserving",
            ref=binding["ref"],
        )
    return highest


def registry_commit(work_root: Path, namespace: str, highest: int, parent: str | None, message: str) -> str | None:
    """Write the registry commit into the object store, touching neither the index nor the worktree."""
    document = {"format": REGISTRY_FORMAT, "namespace": namespace, "highest": highest}
    text = json.dumps(document, indent=2, sort_keys=True) + "\n"
    blob = git_value(work_root, ["hash-object", "-w", "--stdin"], text)
    tree = git_value(work_root, ["mktree"], f"100644 blob {blob}\t{REGISTRY_FILE}\n") if blob else None
    if not tree:
        return None
    arguments = ["commit-tree", tree, "-m", message] + (["-p", parent] if parent else [])
    return git_value(work_root, arguments) or git_value(work_root, FALLBACK_IDENTITY + arguments)


def push_registry(work_root: Path, binding: RegistryBinding, commit: str) -> subprocess.CompletedProcess[str] | None:
    """Push without force: the remote accepts the commit only when it extends the current tip.

    The pre-push hook is skipped because the commit carries no project content to check.
    """
    refspec = f"{commit}:{binding['ref']}"
    return git(work_root, ["push", "--porcelain", "--no-verify", binding["remote"], refspec])


def remember(work_root: Path, binding: RegistryBinding, commit: str) -> None:
    git(work_root, ["update-ref", tracking_ref(binding), commit])


def advance(
    work_root: Path, namespace: str, binding: RegistryBinding, floor: int, take: int, message: Callable[[int], str]
) -> RegistryState:
    """Raise the registry to `floor`, and `take` identities above it when reserving.

    The push is the compare-and-swap. When it fails and the remote tip has moved,
    another clone won, so the state is read again and the attempt repeated. When
    it fails and the tip has not moved, the remote refused the write itself. Each
    commit carries a nonce: two clones that built the same content on the same tip
    would otherwise hold one commit, and the second push would succeed as a no-op.

    Only `register` (take 0) creates the ref. A reservation that finds it gone
    stops, because the highest identity went with it and a person has to restate it.
    """
    tip = remote_tip(work_root, binding)
    for attempt in range(1, ATTEMPTS + 1):
        if tip is None and take:
            raise unavailable(
                binding,
                "the registry ref does not exist on the remote: it was deleted or never created. "
                "Recreate it with `bind-namespace` and an `allocation` payload whose `floor` is the "
                "highest identity in use",
            )
        registered = read_registry(work_root, binding, tip, namespace) if tip else 0
        highest = max(registered, floor) + take
        if highest > HIGHEST_NUMBER:
            raise InvalidIdentityError(
                f"the next identity would be number {highest}, past the six digits a SEQ can carry; "
                f"check `highest` in the registry at {binding['ref']} and the item directories of this clone",
                highest=highest,
            )
        # `binding` holds exactly `remote` and `ref`, so with these keys `state` is a `RegistryState`.
        state = {**binding, "mode": REGISTRY, "highest": highest, "attempts": attempt}
        if tip is not None and highest == registered:
            remember(work_root, binding, tip)
            return cast("RegistryState", {**state, "commit": tip, "changed": False})
        text = f"{message(highest)}Nonce: {uuid.uuid4()}\n"
        commit = registry_commit(work_root, namespace, highest, tip, text)
        if commit is None:
            raise unavailable(binding, "git could not write the registry commit into this repository")
        pushed = push_registry(work_root, binding, commit)
        if succeeded(pushed):
            remember(work_root, binding, commit)
            return cast("RegistryState", {**state, "commit": commit, "changed": True})
        latest = remote_tip(work_root, binding)
        if latest == tip:
            raise unavailable(binding, f"the remote refused the push ({diagnostic(pushed)})")
        tip = latest
        time.sleep(random.uniform(*RETRY_DELAY) * attempt)
    raise unavailable(binding, f"another clone won the registry {ATTEMPTS} times in a row")


def reserve(
    work_root: Path, namespace: str, binding: RegistryBinding, local_highest: int, operation_id: str, count: int = 1
) -> RegistryState:
    """Take the next `count` identity numbers in one push. They end at `highest` in the result."""

    def message(highest: int) -> str:
        first = item_id(highest - count + 1)
        span = first if count == 1 else f"{first} to {item_id(highest)}"
        return f"session-flow: reserve {span}\n\nOperation: {operation_id}\n"

    return advance(work_root, namespace, binding, local_highest, count, message)


def register(work_root: Path, namespace: str, binding: RegistryBinding, floor: int) -> RegistryState:
    """Create the registry if it is absent and raise it to `floor`, reserving nothing.

    What this clone last saw in the registry counts toward the floor, so a ref that
    was deleted on the remote comes back no lower than it was known here.
    """

    def message(highest: int) -> str:
        return f"session-flow: register identities through {item_id(highest)}\n\n"

    known = last_known(work_root, binding, namespace) or 0
    return advance(work_root, namespace, binding, max(floor, known), 0, message)


def known_highest(work_root: Path, binding: RegistryBinding, namespace: str) -> int | None:
    """The highest number in a registry, from the remote when it answers and else as last seen here."""
    try:
        tip = remote_tip(work_root, binding)
        if tip is not None:
            return read_registry(work_root, binding, tip, namespace)
    except (AllocationUnavailableError, InvalidIdentityError, UnsupportedFormatError):
        pass
    return last_known(work_root, binding, namespace)


def last_known(work_root: Path, binding: RegistryBinding, namespace: str) -> int | None:
    """The highest number in the registry as last fetched or pushed here, read without the network."""
    tip = git_value(work_root, ["rev-parse", "--verify", "--quiet", tracking_ref(binding) + "^{commit}"])
    if not tip:
        return None
    try:
        return read_registry(work_root, binding, tip, namespace)
    except (AllocationUnavailableError, InvalidIdentityError, UnsupportedFormatError):
        return None
