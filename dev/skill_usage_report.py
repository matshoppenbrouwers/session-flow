#!/usr/bin/env python3
"""Sum the token usage of session-flow skill invocations in local Claude Code transcripts.

A development aid, not part of the plugin: nothing installs or runs it, and the transcript format
it reads is not a stable contract. It only reads. A file or line it cannot make sense of is reported
on stderr and skipped, and the script exits 0 whatever it finds.

    python3 dev/skill_usage_report.py                      # every transcript under ~/.claude/projects
    python3 dev/skill_usage_report.py path/to/session.jsonl some/directory
    python3 dev/skill_usage_report.py --json ...

How usage is attributed. Each transcript line is one JSON object. Assistant lines carry the API
`message.usage`; one API message can span several lines that repeat the same usage, so usage counts
once per `message.id`. An invocation starts at a `Skill` tool call naming a session-flow skill
(`session-next` or `session-flow:session-next`), or at a user prompt holding
`<command-name>/session-next</command-name>`. Usage of the assistant messages after it counts
toward that skill until the next skill invocation or the next prompt the user types; tool results
and injected skill text do not end it. The message that makes the call counts toward whatever was
running before. Every transcript file is read on its own, so a subagent's usage counts toward a
skill only when the skill was invoked inside that subagent.

Cache reads are reported apart from fresh input and cache writes, because they are billed apart.
"""

import argparse
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_PREFIX = "session-flow:"
OUTSIDE = "(no session-flow skill)"
USAGE_FIELDS = (
    ("input", "input_tokens"),
    ("cache_read", "cache_read_input_tokens"),
    ("cache_write", "cache_creation_input_tokens"),
    ("output", "output_tokens"),
)
COMMAND_NAME = re.compile(r"<command-name>\s*/?([^<\s]+)\s*</command-name>")


def known_skills() -> set:
    """The skill and command names this checkout ships, which mark a session-flow invocation."""
    names = {path.parent.name for path in REPO_ROOT.glob("skills/*/SKILL.md")}
    names |= {path.stem for path in REPO_ROOT.glob("commands/*.md")}
    return names


def skill_name(value, skills: set):
    """The session-flow skill a name refers to, or None for any other skill or a non-name."""
    if not isinstance(value, str):
        return None
    name = value.strip().lstrip("/")
    if name.startswith(PLUGIN_PREFIX):
        name = name[len(PLUGIN_PREFIX):]
    return name if name in skills else None


def text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            block.get("text", "") for block in content
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str)
        )
    return ""


def typed_prompt(entry: dict) -> bool:
    """A user line the person typed, as opposed to a tool result or text the harness injected."""
    if entry.get("isMeta") or "toolUseResult" in entry:
        return False
    content = entry["message"].get("content")
    if isinstance(content, list):
        kinds = {block.get("type") for block in content if isinstance(block, dict)}
        return "text" in kinds and "tool_result" not in kinds
    return isinstance(content, str)


def skill_calls(content, skills: set) -> list:
    """For each Skill tool call in an assistant message, the session-flow skill or None."""
    calls = []
    for block in content if isinstance(content, list) else []:
        if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") == "Skill":
            requested = block.get("input")
            requested = requested if isinstance(requested, dict) else {}
            calls.append(skill_name(requested.get("skill"), skills))
    return calls


def new_row() -> dict:
    row = {"invocations": 0, "messages": 0}
    row.update({column: 0 for column, _ in USAGE_FIELDS})
    return row


def add_usage(row: dict, usage: dict) -> None:
    row["messages"] += 1
    for column, field in USAGE_FIELDS:
        value = usage.get(field)
        if isinstance(value, int):
            row[column] += value


class Report:
    def __init__(self, skills: set):
        self.skills = skills
        self.rows = {}
        self.files = 0
        self.skipped = []
        self.bad_lines = 0

    def row(self, name) -> dict:
        return self.rows.setdefault(name or OUTSIDE, new_row())

    def read_file(self, path: Path) -> None:
        try:
            with path.open(encoding="utf-8", errors="replace") as handle:
                lines = handle.readlines()
        except OSError as failure:
            self.skipped.append((path, "unreadable: %s" % failure.strerror))
            return
        entries, bad = [], 0
        for line in lines:
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                bad += 1
                continue
            if isinstance(entry, dict) and entry.get("type") in ("user", "assistant") and isinstance(
                entry.get("message"), dict
            ):
                entries.append(entry)
        self.bad_lines += bad
        if not entries:
            self.skipped.append((path, "no user or assistant messages in a format this script reads"))
            return
        self.files += 1
        self.attribute(entries)

    def attribute(self, entries: list) -> None:
        current, seen = None, set()
        for entry in entries:
            message = entry["message"]
            if entry["type"] == "user":
                if not typed_prompt(entry):
                    continue
                match = COMMAND_NAME.search(text_of(message.get("content")))
                current = skill_name(match.group(1), self.skills) if match else None
                if current:
                    self.row(current)["invocations"] += 1
                continue
            key = message.get("id") or entry.get("requestId") or entry.get("uuid")
            usage = message.get("usage")
            if isinstance(usage, dict) and (key is None or key not in seen):
                seen.add(key)
                add_usage(self.row(current), usage)
            for called in skill_calls(message.get("content"), self.skills):
                current = called
                if called:
                    self.row(called)["invocations"] += 1

    def as_dict(self) -> dict:
        return {
            "files_read": self.files,
            "files_skipped": [{"path": str(path), "reason": reason} for path, reason in self.skipped],
            "unparsed_lines": self.bad_lines,
            "skills": self.rows,
        }

    def table(self) -> str:
        columns = ["invocations", "messages"] + [column for column, _ in USAGE_FIELDS]
        names = sorted(name for name in self.rows if name != OUTSIDE)
        if OUTSIDE in self.rows:
            names.append(OUTSIDE)
        width = max([len("skill")] + [len(name) for name in names])
        lines = ["%-*s " % (width, "skill") + " ".join("%12s" % column for column in columns)]
        lines.append("-" * len(lines[0]))
        for name in names:
            lines.append("%-*s " % (width, name) + " ".join("%12d" % self.rows[name][column] for column in columns))
        if not any(name != OUTSIDE for name in names):
            lines.append("(no session-flow skill invocation found in %d transcript file(s))" % self.files)
        return "\n".join(lines)


def transcript_files(paths: list) -> list:
    found = []
    for path in paths:
        if path.is_dir():
            found.extend(sorted(path.rglob("*.jsonl")))
        elif path.exists():
            found.append(path)
        else:
            print("skipped %s: no such file or directory" % path, file=sys.stderr)
    return found


def main(argv=None) -> int:
    assert __doc__ is not None
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("paths", nargs="*", type=Path, help="transcript files or directories (default: ~/.claude/projects)")
    parser.add_argument("--json", action="store_true", help="print the totals as one JSON object")
    options = parser.parse_args(argv)
    paths = options.paths or [Path.home() / ".claude" / "projects"]
    report = Report(known_skills())
    try:
        for path in transcript_files(paths):
            report.read_file(path)
    except Exception as failure:  # fail soft: the transcript format is not a contract
        print("stopped early: %s: %s" % (type(failure).__name__, failure), file=sys.stderr)
    for path, reason in report.skipped:
        print("skipped %s: %s" % (path, reason), file=sys.stderr)
    if report.bad_lines:
        print("ignored %d line(s) that are not JSON" % report.bad_lines, file=sys.stderr)
    print(json.dumps(report.as_dict(), indent=2) if options.json else report.table())
    return 0


if __name__ == "__main__":
    sys.exit(main())
