"""Static size baseline for what session-flow puts into a model's context.

Every skill body (`skills/*/SKILL.md`), agent (`agents/*.md`) and command (`commands/*.md`) is
measured in bytes, with bytes/4 as a rough token estimate; no tokenizer is involved. The frontmatter
`description` of each of them loads in every session, so their sum is measured as the always-loaded
description set.

The checks are a regression guard, not a budget: each ceiling is today's size plus roughly a quarter,
so growth past it is a prompt to look, never a reason to cut. Re-baseline by editing `CEILINGS` and
`DESCRIPTION_TOTAL_CEILING` below; print the current numbers with

    python3 tests/test_token_baseline.py --report

The shipped plugin and marketplace descriptions are pinned by `tests/test_release_metadata.py` and are
not measured here.
"""

import re
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
MEASURED_GLOBS = ("skills/*/SKILL.md", "agents/*.md", "commands/*.md")
BYTES_PER_TOKEN = 4

# Ceiling in bytes per measured file: the size when the baseline was taken, plus about 25 percent,
# rounded up to the next thousand. The comment is the size at that time.
CEILINGS = {
    "skills/code-economy-auditor/SKILL.md": 4000,  # 2928
    "skills/security-liability-audit/SKILL.md": 11000,  # 8118
    "skills/session-add-task/SKILL.md": 15000,  # 11742
    "skills/session-brainstorm/SKILL.md": 7000,  # 5160
    "skills/session-debug/SKILL.md": 7000,  # 5045
    "skills/session-delegation/SKILL.md": 29000,  # 22783
    "skills/session-gatekeeper/SKILL.md": 19000,  # 14467
    "skills/session-groom/SKILL.md": 11000,  # 8195
    "skills/session-init/SKILL.md": 30000,  # 23256
    "skills/session-next/SKILL.md": 28000,  # 21677
    "skills/session-post-implementation/SKILL.md": 26000,  # 20498
    "skills/session-release/SKILL.md": 23000,  # 17718
    "skills/session-repair/SKILL.md": 20000,  # 15946
    "skills/session-research-design/SKILL.md": 25000,  # 19704
    "skills/session-task-planning/SKILL.md": 17000,  # 13483
    "skills/session-verify/SKILL.md": 32000,  # 25212
    "skills/update-architecture/SKILL.md": 16000,  # 12079
    "agents/code-reviewer.md": 9000,  # 6677
    "agents/code-simplifier.md": 4000,  # 3159
    "agents/codebase-researcher.md": 6000,  # 4491
    "agents/external-researcher.md": 7000,  # 5075
    "agents/security-auditor.md": 8000,  # 5854
    "agents/test-author.md": 9000,  # 7069
    "commands/session-status.md": 9000,  # 6857
}
# The summed frontmatter descriptions of every measured file, which load in every session.
DESCRIPTION_TOTAL_CEILING = 11000  # 8215

BLOCK_SCALAR = re.compile(r"^[>|][+-]?$")


def measured_files() -> list:
    return sorted(
        path.relative_to(REPO_ROOT).as_posix()
        for pattern in MEASURED_GLOBS
        for path in REPO_ROOT.glob(pattern)
    )


def frontmatter(text: str) -> list:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return []
    for index, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            return lines[1:index]
    return []


def description(text: str) -> str:
    """The frontmatter `description`, a plain or quoted scalar or a `>` / `|` block, as loaded."""
    lines = frontmatter(text)
    for index, line in enumerate(lines):
        if not line.startswith("description:"):
            continue
        value = line[len("description:"):].strip()
        if not BLOCK_SCALAR.match(value):
            return value.strip("\"'")
        block = []
        for following in lines[index + 1:]:
            if following and not following[0].isspace():
                break
            block.append(following.strip())
        joiner = " " if value.startswith(">") else "\n"
        return joiner.join(part for part in block if part)
    return ""


def tokens(size: int) -> int:
    return -(-size // BYTES_PER_TOKEN)


def measure() -> list:
    """One row per measured file: path, file bytes, and its description's bytes."""
    rows = []
    for relative in measured_files():
        text = (REPO_ROOT / relative).read_text(encoding="utf-8")
        rows.append(
            {
                "path": relative,
                "bytes": len(text.encode("utf-8")),
                "description_bytes": len(description(text).encode("utf-8")),
            }
        )
    return rows


def report(rows: list) -> str:
    width = max(len(row["path"]) for row in rows)
    header = "%-*s %8s %8s %8s %9s" % (width, "file", "bytes", "~tokens", "ceiling", "desc")
    lines = [header, "-" * len(header)]
    for row in rows:
        lines.append(
            "%-*s %8d %8d %8s %9d"
            % (width, row["path"], row["bytes"], tokens(row["bytes"]), CEILINGS.get(row["path"], "-"),
               row["description_bytes"])
        )
    body = sum(row["bytes"] for row in rows)
    described = sum(row["description_bytes"] for row in rows)
    lines.append("-" * len(header))
    lines.append("%-*s %8d %8d" % (width, "all measured files", body, tokens(body)))
    lines.append(
        "%-*s %8d %8d %8d" % (width, "always-loaded descriptions", described, tokens(described),
                              DESCRIPTION_TOTAL_CEILING)
    )
    return "\n".join(lines)


class TokenBaselineTest(unittest.TestCase):
    def setUp(self):
        self.rows = measure()

    def test_every_measured_file_has_a_ceiling(self):
        listed = set(CEILINGS)
        present = {row["path"] for row in self.rows}
        self.assertEqual(
            set(), present - listed,
            "add a ceiling to CEILINGS in tests/test_token_baseline.py for each new file",
        )
        self.assertEqual(
            set(), listed - present,
            "remove the ceiling of each file that no longer exists from CEILINGS",
        )

    def test_no_file_grows_past_its_ceiling(self):
        for row in self.rows:
            with self.subTest(path=row["path"]):
                ceiling = CEILINGS.get(row["path"])
                if ceiling is None:
                    continue
                self.assertLessEqual(
                    row["bytes"], ceiling,
                    "%s is %d bytes (~%d tokens), past its %d-byte ceiling; check the growth is "
                    "intended, then raise the ceiling in CEILINGS"
                    % (row["path"], row["bytes"], tokens(row["bytes"]), ceiling),
                )

    def test_every_measured_file_has_a_description(self):
        for row in self.rows:
            with self.subTest(path=row["path"]):
                self.assertGreater(row["description_bytes"], 0, "no frontmatter description found")

    def test_the_always_loaded_descriptions_stay_under_their_ceiling(self):
        total = sum(row["description_bytes"] for row in self.rows)
        self.assertLessEqual(
            total, DESCRIPTION_TOTAL_CEILING,
            "the always-loaded descriptions total %d bytes (~%d tokens), past the %d-byte ceiling; "
            "check the growth is intended, then raise DESCRIPTION_TOTAL_CEILING"
            % (total, tokens(total), DESCRIPTION_TOTAL_CEILING),
        )

    def test_a_folded_description_is_read_as_one_line(self):
        text = "---\nname: x\ndescription: >\n  one\n  two\nother: y\n---\nbody\n"
        self.assertEqual("one two", description(text))

    def test_a_quoted_description_is_read_without_its_quotes(self):
        self.assertEqual("one two", description('---\ndescription: "one two"\n---\n'))


if __name__ == "__main__":
    if "--report" in sys.argv[1:]:
        print(report(measure()))
    else:
        unittest.main()
