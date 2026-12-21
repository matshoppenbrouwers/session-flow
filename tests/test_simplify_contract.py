"""Text contract for the optional Simplify dispatch. No agent host is started."""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "skills"


class SimplifyContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        post = (SKILLS / "session-post-implementation" / "SKILL.md").read_text(encoding="utf-8")
        step = post.split("### Step 1: Simplify", 1)[1].split("### Step 2: Review", 1)[0]
        cls.dispatch = " ".join(step.split())
        cls.snapshot = post.split("## Ownership Snapshot", 1)[1].split("## Authority for This Run", 1)[0]
        cls.delegation = (SKILLS / "session-delegation" / "SKILL.md").read_text(encoding="utf-8")
        agent = (ROOT / "agents" / "code-simplifier.md").read_text(encoding="utf-8")
        cls.agent = " ".join(agent.split())
        method = (ROOT / "references" / "code-economy.md").read_text(encoding="utf-8")
        cls.method = " ".join(method.split())

    def test_explicit_override_or_verified_bundled_identity(self):
        self.assertIn("1 is in the resolved step set", self.dispatch)
        self.assertRegex(self.dispatch, r"different agent only when .* explicitly select it")
        self.assertRegex(self.dispatch, r"`session-flow:code-simplifier` only if .* active package")
        self.assertNotIn('subagent_type="code-simplifier"', self.dispatch)
        self.assertNotIn("code-simplifier:code-simplifier", self.dispatch)

    def test_fallback_reads_only_the_active_packages_instructions(self):
        self.assertIn("`agents/code-simplifier.md` in the active plugin", self.dispatch)
        self.assertRegex(
            self.dispatch, r"standalone installs.*`code-simplifier.md` beside.*`session-post-implementation/SKILL.md`"
        )
        self.assertIn("`--skills-only`", self.dispatch)
        self.assertRegex(
            self.dispatch, r"trusted general-purpose agent .* resolved bundled `code-simplifier.md`"
        )
        self.assertRegex(self.dispatch, r"instructions are unavailable.*report")

    def test_guides_agree_on_the_default_and_the_explicit_override(self):
        for path in ("README.md", "references/customization-guide.md", "references/workflow-overview.md"):
            with self.subTest(path=path):
                body = " ".join((ROOT / path).read_text(encoding="utf-8").split())
                self.assertRegex(body, r"(?i)Simplify[^.]{0,150}session-flow:code-simplifier")
                self.assertRegex(body, r"(?i)(override[^.]{0,100}explicit|explicit[^.]{0,100}override)")

    def test_every_dispatch_carries_identity_and_verification_boundary(self):
        fields = ("SEQ-NNN", "task ID", "checkout", "base SHA", "accepted scope", "allowed_paths", "test commands")
        for field in fields:
            with self.subTest(field=field):
                self.assertIn(field.lower(), self.dispatch.lower())
        self.assertIn("including overrides", self.dispatch)
        self.assertIn("baseline before edits", self.dispatch)
        for source in ("committed diff", "working-tree changes", "untracked files"):
            with self.subTest(source=source):
                self.assertIn(source, self.snapshot)

    def test_delegation_simplifies_while_the_task_claim_holds(self):
        closeout, later = self.delegation.split("### Step 5: Record Each Result and Close Out", 1)[1].split(
            "### Step 6: Optional Quality Gates", 1
        )
        instructions = " ".join(closeout.split())
        self.assertRegex(instructions, r"Simplify.*only after the implementation passes")
        self.assertRegex(instructions, r"claim must still hold")
        self.assertIn("step-1-simplify", instructions)
        self.assertRegex(instructions, r"fresh exact-commit handoff.*before `record-result`")
        self.assertNotIn("`code-simplifier` agent", later)

    def test_fresh_design_stays_inside_scope_and_reports_measured_results(self):
        self.assertIn("code-economy.md", self.agent)
        self.assertIn("how you would write it fresh", self.agent)
        self.assertIn("within both the diff and the write boundary", self.agent)
        self.assertIn("targeted tests before editing", self.agent)
        self.assertIn("unexplained baseline failure", self.agent)
        self.assertIn("revert only your own specific edits", self.agent)
        self.assertNotIn("HEAD~", self.agent)
        for field in ("Agent used", "Net changes", "Tests", "Tool calls used", "Worth a deeper audit"):
            with self.subTest(field=field):
                self.assertIn(f"**{field}:**", self.agent)

    def test_method_chooses_by_contract_and_total_work(self):
        self.assertIn("observable results", self.method)
        self.assertIn("data representation", self.method)
        self.assertIn("direct and indirect callers", self.method)
        self.assertIn("reduces total reading or work", self.method)
        self.assertRegex(self.method, r"Line count[^.]+no target")


if __name__ == "__main__":
    unittest.main()
