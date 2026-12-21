"""Goal mode in the instructions: one reference, a uniform pointer, and hard stops that match the runtime.

Goal mode lives in `references/goal-mode.md` and nowhere else. Each skill it changes carries one
pointer, worded the same everywhere, and otherwise stays mode-neutral, so guided mode keeps today's
behaviour. The reference's hard stops are the runtime's, and it says positively that acceptance,
delivery, release actions and the test-author separation stay as they are.

Nothing here is written to; the files are only read.
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_ROOT = REPO_ROOT / "scripts"
REFERENCE = REPO_ROOT / "references" / "goal-mode.md"
SKILLS = REPO_ROOT / "skills"
INSTALLER = REPO_ROOT / "install.sh"
POINTER = (
    'When `policy --seq <item>` reports `"autonomy": "goal"` (set by the item\'s acceptance or by the '
    "`continuation` policy in `.session-flow.json`), read `references/goal-mode.md` and apply it; "
    "otherwise nothing here changes."
)
POINTED = ("session-delegation", "session-next", "session-verify", "session-post-implementation")
ACCEPTING = "session-research-design"  # asks for acceptance, so it offers goal mode and names its section
STOP_HEADER = "Hard stop"

if str(SCRIPTS_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT))

from session_flow import ERROR_CODES, policy


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def section(text: str, heading: str) -> str:
    """The body of the `## heading` section, up to the next heading of the same level."""
    match = re.search(rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
    if match is None:
        raise AssertionError(f"no section `## {heading}`")
    return match.group(1)


def stop_rows(text: str) -> list:
    rows, inside = [], False
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            inside = False
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if cells[0] == STOP_HEADER:
            inside = True
            continue
        if inside and set(cells[0]) <= set("-: "):
            continue
        if inside:
            rows.append(cells[0].strip("`"))
    return rows


class PointerTest(unittest.TestCase):
    """Every affected skill points at the reference the same way, once, and holds no goal logic."""

    def test_each_affected_skill_carries_the_pointer_once(self) -> None:
        for name in POINTED:
            with self.subTest(skill=name):
                self.assertEqual(1, read(SKILLS / name / "SKILL.md").count(POINTER))

    def test_no_other_skill_mentions_goal_mode(self) -> None:
        for path in sorted(SKILLS.glob("*/SKILL.md")):
            if path.parent.name in POINTED:
                continue
            with self.subTest(skill=path.parent.name):
                if path.parent.name != ACCEPTING:
                    self.assertNotIn("goal-mode", read(path))
                self.assertNotIn('"autonomy"', read(path))

    def test_the_accepting_skill_offers_the_per_item_section_once(self) -> None:
        text = read(SKILLS / ACCEPTING / "SKILL.md")
        self.assertEqual(1, text.count("references/goal-mode.md"))
        self.assertIn('"Per-item goal mode"', text)

    def test_skills_do_not_duplicate_the_goal_logic(self) -> None:
        for name in POINTED:
            text = read(SKILLS / name / "SKILL.md").replace(POINTER, "")
            with self.subTest(skill=name):
                self.assertNotIn("goal-mode", text)
                self.assertNotIn("continuation-policy", text)
                self.assertNotIn("envelope", text)

    def test_release_keeps_each_action_separately_authorized(self) -> None:
        text = flat(read(SKILLS / "session-release" / "SKILL.md"))
        self.assertIn("**Each release action is authorized on its own.**", text)
        self.assertIn("printed, not performed", text)


class GuidedDefaultTest(unittest.TestCase):
    def setUp(self) -> None:
        self.text = flat(read(REFERENCE))

    def test_guided_is_the_default_and_unchanged(self) -> None:
        self.assertIn("`guided` (the default when absent)", self.text)
        self.assertIn("Without either the run is guided", self.text)
        self.assertIn("nothing here applies", self.text)
        self.assertEqual(policy.AUTONOMY_GUIDED, "guided")

    def test_the_runtime_rules_do_not_change(self) -> None:
        self.assertIn(
            "One actor per task, a claim before every dispatch, and one mutating runtime call at a time hold exactly as in guided mode",
            self.text,
        )


class HardStopTest(unittest.TestCase):
    def setUp(self) -> None:
        self.text = read(REFERENCE)
        self.rows = stop_rows(self.text)

    def test_every_runtime_hard_stop_is_in_the_table(self) -> None:
        for stop in policy.HARD_STOPS:
            with self.subTest(stop=stop):
                self.assertIn(stop, self.rows)

    def test_every_row_is_a_runtime_stop_or_a_named_error(self) -> None:
        known = set(policy.HARD_STOPS) | set(ERROR_CODES) | {policy.CAPACITY_STOP}
        for row in self.rows:
            with self.subTest(row=row):
                self.assertIn(row, known)

    def test_the_issue_named_stops_are_all_present(self) -> None:
        body = flat(section(self.text, "Hard stops")).lower()
        for phrase in (
            "acceptance no longer names",
            "outside the envelope",
            "push to the default branch",
            "deployment",
            "data the user cannot recreate",
            "after two repair attempts",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, body)

    def test_a_stop_is_not_worked_around(self) -> None:
        self.assertIn("A stop is not a failure to work around", flat(self.text))

    def test_the_repair_bound_matches_the_runtime(self) -> None:
        self.assertEqual(2, policy.REPAIR_ATTEMPTS)
        self.assertIn("at most two repair attempts", flat(self.text))


class NeverTest(unittest.TestCase):
    """Goal mode is stated so that it cannot be read as permission for a user decision."""

    def setUp(self) -> None:
        self.body = flat(section(read(REFERENCE), "What goal mode never does"))

    def test_acceptance_stays_with_the_user(self) -> None:
        self.assertIn("Acceptance stays with the user.", self.body)
        self.assertIn("never accepts a captured item", self.body)

    def test_delivery_authority_is_unchanged(self) -> None:
        self.assertIn("Delivery authority is unchanged.", self.body)
        self.assertIn("grants no push, merge, pull request, deployment or external post", self.body)

    def test_release_actions_stay_separate(self) -> None:
        self.assertIn("Release actions stay separate.", self.body)
        for action in ("tag", "push", "publish", "deploy", "announce"):
            with self.subTest(action=action):
                self.assertIn(action, self.body)

    def test_the_test_author_separation_holds(self) -> None:
        self.assertIn("The test-author separation holds.", self.body)
        self.assertIn("implementers never edit them", self.body)

    def test_the_policy_refuses_user_actions(self) -> None:
        for action in ("accept", "push", "deploy", "publish", "tag", "merge"):
            with self.subTest(action=action):
                self.assertIn(action, policy.USER_ACTIONS)
                self.assertNotIn(action, policy.GOAL_ACTIONS)


class GoalConditionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.body = flat(section(read(REFERENCE), "The `/goal` condition (Claude Code)"))

    def test_the_condition_has_its_four_parts(self) -> None:
        for part in ("One measurable end state", "A stated check", "The constraints that matter", "A bound"):
            with self.subTest(part=part):
                self.assertIn(part, self.body)

    def test_the_status_is_printed_because_the_evaluator_reads_only_the_transcript(self) -> None:
        self.assertIn("It does not run commands or read files", self.body)
        self.assertIn("printed at the end of the turn", self.body)

    def test_the_reader_is_sent_to_the_host_documentation(self) -> None:
        self.assertIn("https://code.claude.com/docs/en/goal", self.body)


class ShippedTest(unittest.TestCase):
    def test_the_installer_ships_the_references_directory(self) -> None:
        manifest = re.search(r"^SUPPORT_PACKAGE=\((.*)\)$", read(INSTALLER), re.MULTILINE)
        self.assertIsNotNone(manifest)
        assert manifest is not None
        self.assertIn('"references"', manifest.group(1))
        self.assertTrue(REFERENCE.is_file())


if __name__ == "__main__":
    unittest.main()
