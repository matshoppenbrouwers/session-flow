"""Check the auditor's packaged instructions and report evidence schema."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "code-economy-auditor"
LINK = re.compile(r"\]\(([^)]+\.md)\)")
COMPARISON = "| Baseline | First rewrite | Further rewrite(s) | Recommended |"


def table_rows(markdown: str, header: str) -> list[list[str]]:
    lines = markdown.splitlines()
    rows = []
    for line in lines[lines.index(header) + 2:]:
        if not line.startswith("|"):
            break
        rows.append([cell.strip() for cell in line.strip("|").split("|")])
    return rows


class AuditorContractTest(unittest.TestCase):
    def test_standalone_audit_covers_every_batch_before_recommending_a_patch(self):
        entry = " ".join((SKILL / "SKILL.md").read_text(encoding="utf-8").split())
        workflow = " ".join((SKILL / "references" / "workflow.md").read_text(encoding="utf-8").split())
        self.assertRegex(entry, r"no .*setup or work item")
        self.assertRegex(entry, r"entire scope before prioritizing.*every entry.*independently verified batches")
        self.assertIn("at least two substantively different candidates", entry)
        self.assertRegex(entry, r"read-only.*private storage outside")
        self.assertRegex(entry, r"unapplied patch.*no-change audit delivers the report alone")
        self.assertRegex(workflow, r"each batch in isolation against the original.*cumulative candidate")
        self.assertRegex(workflow, r"progress\.md.*To resume.*verify snapshot identity")
        self.assertRegex(workflow, r"work is still pending.*withhold the patch")

    def test_every_planned_area_needs_a_decision_before_its_file_is_checkpointed(self):
        entry, workflow, artifacts = (
            " ".join((SKILL / name).read_text(encoding="utf-8").split())
            for name in ("SKILL.md", "references/workflow.md", "references/artifacts.md")
        )
        self.assertRegex(entry, r"Before choosing experiments, name the areas of every path.*"
                                r"declarations, data access, transformations and side effects")
        self.assertIn("nearby implementations, callers and relevant local history", entry)
        self.assertRegex(entry, r"Variants of a single query cover only that query\. The other areas")
        self.assertRegex(workflow, r"plan its areas before choosing experiments.*refuses the checkpoint "
                                   r"while a planned area has no decision")
        self.assertRegex(workflow, r"Review coverage before each checkpoint.*code no experiment touched.*"
                                   r"keep going.*simpler alternative you considered and the concrete "
                                   r"constraint.*comparison that selected it and the check that could "
                                   r"disprove it.*share a decision.*minimum number of rewrites")
        self.assertIn("missed opportunities as well as regressions", workflow)
        for command in ("start", "plan", "decide", "checkpoint", "resume", "finish"):
            with self.subTest(command=command):
                self.assertIn(f'"$AUDIT" {command} --', artifacts)
        self.assertRegex(artifacts, r"--decision changed.*--comparison.*--check.*--decision retained")
        self.assertRegex(artifacts, r"never reads coverage out of the wording.*newly discovered area.*"
                                    r"`unplanned`, `outstanding`.*every planned area has a decision")

    def test_entry_links_to_packaged_method_workflow_and_artifacts(self):
        entrypoint = SKILL / "SKILL.md"
        linked = {
            (entrypoint.parent / target).resolve().relative_to(ROOT).as_posix()
            for target in LINK.findall(entrypoint.read_text(encoding="utf-8"))
        }
        reference_dir = "skills/code-economy-auditor/references/"
        self.assertTrue({
            "references/code-economy.md",
            reference_dir + "artifacts.md",
            reference_dir + "report-template.md",
            reference_dir + "workflow.md",
        }.issubset(linked))
        for path in sorted(linked):
            with self.subTest(path=path):
                self.assertTrue((ROOT / path).is_file())

    def test_report_supports_comparable_evidence_per_iteration(self):
        template = (SKILL / "references" / "report-template.md").read_text(encoding="utf-8")
        rows = table_rows(template, "| Metric " + COMPARISON)
        names = {row[0] for row in rows}
        required = {
            "Changed files", "Source lines (LOC)", "Lines added", "Lines removed", "Net lines",
            "Function lengths", "Function complexity",
            "Data and state", "Control flow", "Dependencies and indirection", "Computational work",
            "Benchmark", "Verification",
        }
        self.assertEqual(len(names), len(rows), "duplicate metric row")
        self.assertTrue(required.issubset(names), sorted(required - names))
        for row in rows:
            with self.subTest(metric=row[0]):
                self.assertEqual(len(row), 5)
                self.assertTrue(all(row))

    def test_report_coverage_and_area_costs_each_have_a_reconciliation_table(self):
        template = (SKILL / "references" / "report-template.md").read_text(encoding="utf-8")
        coverage = table_rows(template, "| Batch | Functional area and paths | Disposition | Evidence |")
        costs = table_rows(template, "| Functional area " + COMPARISON + " Savings |")
        self.assertGreaterEqual(len(coverage), 3, "show several areas of a path and a shared decision")
        self.assertTrue(all(len(row) == 4 and all(row) for row in coverage))
        self.assertRegex(template, r"\nCoverage: .* paths and .* areas, with .* outstanding\.\n")
        self.assertGreaterEqual(len(costs), 2)
        self.assertTrue(all(len(row) == 6 and all(row) for row in costs))
        self.assertEqual(costs[-1][0], "Total")


if __name__ == "__main__":
    unittest.main()
