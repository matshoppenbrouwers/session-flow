"""Goal mode in the runtime: the `continuation` policy's autonomy setting and what it enforces.

Guided mode, the default, leaves every command as it was: the runtime does not read the policy. Goal
mode is validated wherever the runtime consults the policy (`policy`, `doctor`, `claim`, and a
`revise` or `transition` that widens `allowed_paths`), and the runtime enforces the two bounds it
can observe from the records: the path envelope and the item and task capacity.

An item may also carry its own goal policy, set by the `continuation` field of `accept` and stored inside
the acceptance (`ItemGoalModeTest`).

Each test copies the continuation `capacity` scenario (SEQ-701, tasks A1 to A3, all accepted) and
drives the real entrypoint.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
ENTRYPOINT = REPO_ROOT / "scripts" / "session-flow.py"
SCENARIO = REPO_ROOT / "tests" / "fixtures" / "lifecycle" / "continuation" / "capacity" / "project"
CONFIG = ".session-flow.json"
SEQ = "SEQ-701"
REVISION = "2026-12-19T09:00:00Z"
HARD_STOPS = (
    "scope-change",
    "outside-envelope",
    "push-default-branch",
    "deploy",
    "live-data-write",
    "release-action",
    "verify-failed-after-repairs",
)


WIDE_ENVELOPE = ["scripts/session_flow/**", "tests/**"]  # also holds A3's own `tests/test_views.py`


def goal_policy(**changes: Any) -> dict:
    policy: dict = {
        "autonomy": "goal",
        "authority": {"source": "maintainer-standing-policy", "revision": REVISION},
        "scope": {"seq": [SEQ], "actions": ["implement", "verify"]},
        "capacity": {"tasks": 2, "turns": 30},
        "envelope": ["scripts/session_flow/**", "tests/goal/**"],
        "stop_conditions": [],
    }
    policy.update(changes)
    return policy


class GoalCase(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.mkdtemp(prefix="session-flow-goal-")
        self.addCleanup(shutil.rmtree, directory, True)
        self.project = Path(directory) / "project"
        shutil.copytree(SCENARIO, self.project)
        self.payloads = 0

    def set_policy(self, policy: dict | None) -> None:
        config = json.loads((self.project / CONFIG).read_text(encoding="utf-8"))
        if policy is None:
            config.pop("continuation", None)
        else:
            config["continuation"] = policy
        (self.project / CONFIG).write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")

    def call(self, command: str, *arguments: str, payload: dict | None = None) -> dict:
        call = [sys.executable, "-B", str(ENTRYPOINT), command, "--project-root", str(self.project)]
        if payload is not None:
            self.payloads += 1
            path = self.project.parent / f"payload-{self.payloads}.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            call += ["--input", str(path)]
        completed = subprocess.run(call + list(arguments), capture_output=True, text=True, check=False)
        return json.loads(completed.stdout)

    def metadata(self, task: str | None = None) -> dict:
        arguments = ["--seq", SEQ] + (["--task", task] if task else [])
        return self.call("show", *arguments)["result"]["metadata"]

    def claim(self, task: str, paths: list | None = None, actor: str | None = None) -> dict:
        held = self.metadata(task)
        payload = {
            "coordinator": "session-delegation",
            "actor": actor or f"agent:{SEQ}/{task}",
            "seq": SEQ,
            "task": task,
            "expect_revision": held["revision"],
            "allowed_paths": held["allowed_paths"] if paths is None else paths,
        }
        return self.call("claim", "--seq", SEQ, "--task", task, payload=payload)

    def widen(self, task: str, paths: list, correction: Any = None, command: str = "revise") -> dict:
        held = self.metadata(task)
        if command == "transition":
            payload: dict = {
                "coordinator": "session-delegation",
                "changes": [
                    {
                        "seq": SEQ,
                        "task": task,
                        "expect_revision": held["revision"],
                        "metadata": {"allowed_paths": paths},
                    }
                ],
            }
        else:
            payload = {"expect_revision": held["revision"], "metadata": {"allowed_paths": paths}}
        if correction is not None:
            payload["correction"] = correction
        if command == "transition":
            return self.call("transition", payload=payload)
        return self.call("revise", "--seq", SEQ, "--task", task, payload=payload)

    def policy_citation(self, revision: str = REVISION) -> dict:
        return {
            "actor": "session-delegation",
            "authority": {"source": "continuation-policy", "revision": revision},
            "reason": "the task needs its fixture",
        }

    def assert_refused(self, response: dict, code: str, field: str | None = None) -> None:
        self.assertFalse(response["ok"], response)
        self.assertEqual(code, response["error"]["code"], response["error"])
        if field is not None:
            self.assertEqual(field, response["error"]["detail"].get("field"), response["error"])


class GuidedModeTest(GoalCase):
    """Without `autonomy`, or with `guided`, nothing changes."""

    def test_the_policy_command_reports_guided_by_default(self) -> None:
        answer = self.call("policy")
        self.assertTrue(answer["ok"], answer)
        self.assertEqual("guided", answer["result"]["autonomy"])
        self.assertIsNone(answer["result"]["goal"])

    def test_a_guided_claim_records_no_policy_stamp(self) -> None:
        self.assertTrue(self.claim("A1")["ok"])
        self.assertNotIn("policy", self.metadata("A1")["claim"])

    def test_a_guided_widening_needs_no_correction(self) -> None:
        for autonomy in (None, "guided"):
            with self.subTest(autonomy=autonomy):
                policy = goal_policy(capacity={"units": 1}) if autonomy else None
                if policy is not None:
                    policy["autonomy"] = autonomy
                self.set_policy(policy)
                paths = self.metadata("A2")["allowed_paths"] + [f"docs/{autonomy}.md"]
                self.assertTrue(self.widen("A2", paths)["ok"])

    def test_a_guided_claim_outside_any_envelope_is_unchanged(self) -> None:
        self.assertTrue(self.claim("A1", ["anywhere/at/all.py"])["ok"])

    def test_a_correction_citing_the_policy_is_refused_without_a_goal_policy(self) -> None:
        paths = self.metadata("A1")["allowed_paths"] + ["scripts/session_flow/policy.py"]
        self.assert_refused(self.widen("A1", paths, self.policy_citation()), "missing-authority")

    def test_doctor_reports_the_mode(self) -> None:
        report = self.call("doctor")["result"]["continuation"]
        self.assertEqual({"autonomy": "guided", "source": "none", "valid": True, "error": None}, report)


class PolicyValidationTest(GoalCase):
    """A goal policy is complete and well formed, or it is refused with a named error."""

    def refused(self, policy: dict, field: str) -> None:
        self.set_policy(policy)
        self.assert_refused(self.call("policy"), "invalid-policy", field)
        report = self.call("doctor")["result"]["continuation"]
        self.assertFalse(report["valid"])
        self.assertEqual("invalid-policy", report["error"]["code"])
        self.assert_refused(self.claim("A1"), "invalid-policy", field)

    def test_a_valid_goal_policy_is_reported_normalized(self) -> None:
        self.set_policy(goal_policy(envelope=["./scripts/session_flow/", "tests\\goal\\**"]))
        goal = self.call("policy", "--seq", SEQ)["result"]
        self.assertEqual("goal", goal["autonomy"])
        self.assertEqual(["scripts/session_flow", "tests/goal"], goal["goal"]["envelope"])
        self.assertEqual({"seq": SEQ, "covered": True}, goal["covers"])
        self.assertEqual(2, goal["goal"]["repair_attempts"])
        self.assertEqual({"items": None, "tasks": 2, "turns": 30}, goal["goal"]["capacity"])

    def test_an_unknown_autonomy_is_refused(self) -> None:
        self.refused(goal_policy(autonomy="turbo"), "autonomy")

    def test_a_goal_policy_without_scope_is_refused(self) -> None:
        policy = goal_policy()
        policy.pop("scope")
        self.refused(policy, "scope")

    def test_a_goal_policy_without_capacity_is_refused(self) -> None:
        policy = goal_policy()
        policy.pop("capacity")
        self.refused(policy, "capacity")

    def test_a_goal_policy_without_an_envelope_is_refused(self) -> None:
        policy = goal_policy()
        policy.pop("envelope")
        self.refused(policy, "envelope")

    def test_capacity_needs_turns_and_items_or_tasks(self) -> None:
        self.refused(goal_policy(capacity={"tasks": 2}), "capacity.turns")
        self.refused(goal_policy(capacity={"turns": 9}), "capacity")
        self.refused(goal_policy(capacity={"tasks": 0, "turns": 9}), "capacity.tasks")
        self.refused(goal_policy(capacity={"tasks": True, "turns": 9}), "capacity.tasks")

    def test_a_token_budget_is_refused_as_unobservable(self) -> None:
        self.refused(goal_policy(capacity={"tasks": 2, "turns": 9, "tokens": 500000}), "capacity.tokens")

    def test_envelope_paths_that_escape_the_project_root_are_refused(self) -> None:
        for entry in ("../elsewhere", "/etc", "C:/Windows", "src/../../out"):
            with self.subTest(entry=entry):
                self.refused(goal_policy(envelope=[entry]), "envelope")

    def test_absurdly_broad_envelope_paths_are_refused(self) -> None:
        for entry in (".", "./", "**", "*", "src/*.py", "**/tests"):
            with self.subTest(entry=entry):
                self.refused(goal_policy(envelope=[entry]), "envelope")

    def test_an_envelope_over_the_policy_records_or_instructions_is_refused(self) -> None:
        for entry in (".session-flow.json", "_devdocs/**", "_devdocs/work/seq-701", ".git", ".github/workflows", "CLAUDE.md", ".claude"):
            with self.subTest(entry=entry):
                self.refused(goal_policy(envelope=[entry]), "envelope")

    def test_delivery_and_decision_actions_are_refused(self) -> None:
        for action in ("push", "deploy", "accept", "publish", "tag", "merge"):
            with self.subTest(action=action):
                self.refused(goal_policy(scope={"seq": [SEQ], "actions": ["implement", action]}), "scope.actions")

    def test_provenance_is_not_the_policy_authority(self) -> None:
        for source in ("[auto]", "continuation-policy", "item-acceptance"):
            with self.subTest(source=source):
                self.refused(goal_policy(authority={"source": source, "revision": REVISION}), "authority")

    def test_an_unknown_key_is_refused(self) -> None:
        self.refused(goal_policy(envelop=["src/**"]), "envelop")

    def test_hard_stops_only_add(self) -> None:
        self.set_policy(goal_policy(hard_stops=["schema-migration"]))
        stops = self.call("policy")["result"]["goal"]["hard_stops"]
        self.assertEqual(list(HARD_STOPS) + ["schema-migration"], stops)


class EnvelopeTest(GoalCase):
    """Widening `allowed_paths` under goal mode is checked against the envelope by the runtime."""

    def setUp(self) -> None:
        super().setUp()
        self.set_policy(goal_policy())

    def test_a_widening_inside_the_envelope_is_recorded_with_the_policy_as_provenance(self) -> None:
        paths = self.metadata("A3")["allowed_paths"] + ["tests/goal/fixture.json"]
        answer = self.widen("A3", paths, self.policy_citation())
        self.assertTrue(answer["ok"], answer)
        metadata = self.metadata("A3")
        self.assertEqual(paths, metadata["allowed_paths"])
        self.assertEqual("continuation-policy", metadata["corrections"][-1]["authority"]["source"])

    def test_a_widening_outside_the_envelope_is_refused_and_writes_nothing(self) -> None:
        before = self.metadata("A3")
        paths = before["allowed_paths"] + ["docs/outside.md"]
        answer = self.widen("A3", paths, self.policy_citation())
        self.assert_refused(answer, "missing-authority")
        self.assertEqual("outside-envelope", answer["error"]["detail"]["stop"])
        self.assertEqual(before["revision"], self.metadata("A3")["revision"])

    def test_a_widening_without_any_authority_is_refused(self) -> None:
        paths = self.metadata("A3")["allowed_paths"] + ["tests/goal/fixture.json"]
        self.assert_refused(self.widen("A3", paths), "missing-authority")

    def test_the_users_quoted_approval_still_widens_outside_the_envelope(self) -> None:
        paths = self.metadata("A3")["allowed_paths"] + ["docs/outside.md"]
        answer = self.widen("A3", paths, 'user: "yes, A3 may edit docs/outside.md"')
        self.assertTrue(answer["ok"], answer)

    def test_a_stale_policy_revision_is_refused(self) -> None:
        paths = self.metadata("A3")["allowed_paths"] + ["tests/goal/fixture.json"]
        answer = self.widen("A3", paths, self.policy_citation("2020-01-01T00:00:00Z"))
        self.assert_refused(answer, "missing-authority")

    def test_a_narrowing_needs_no_authority(self) -> None:
        self.assertTrue(self.widen("A3", [])["ok"])

    def test_a_transition_widening_is_judged_the_same_way(self) -> None:
        paths = self.metadata("A3")["allowed_paths"] + ["docs/outside.md"]
        answer = self.widen("A3", paths, self.policy_citation(), command="transition")
        self.assert_refused(answer, "missing-authority")
        inside = self.metadata("A3")["allowed_paths"] + ["tests/goal/fixture.json"]
        self.assertTrue(self.widen("A3", inside, self.policy_citation(), command="transition")["ok"])

    def test_an_item_outside_the_scope_keeps_guided_behaviour(self) -> None:
        self.set_policy(goal_policy(scope={"seq": ["SEQ-999"], "actions": ["implement"]}))
        paths = self.metadata("A3")["allowed_paths"] + ["docs/outside.md"]
        self.assertTrue(self.widen("A3", paths)["ok"])

    def test_a_claim_outside_the_record_and_the_envelope_is_refused(self) -> None:
        answer = self.claim("A1", ["scripts/session_flow/views.py", "docs/outside.md"])
        self.assert_refused(answer, "missing-authority")
        self.assertEqual("outside-envelope", answer["error"]["detail"]["stop"])
        self.assertEqual("accepted", self.metadata("A1")["lifecycle"])

    def test_a_claim_over_the_records_own_paths_outside_the_envelope_is_refused(self) -> None:
        for paths in (None, []):  # A3's stored `tests/test_views.py`, sent in the claim or left out of it
            with self.subTest(paths=paths):
                answer = self.claim("A3", paths)
                self.assert_refused(answer, "missing-authority")
                self.assertEqual("outside-envelope", answer["error"]["detail"]["stop"])
                self.assertEqual(["tests/test_views.py"], answer["error"]["detail"]["paths"])
        self.assertEqual("accepted", self.metadata("A3")["lifecycle"])

    def test_a_quoted_approval_widens_the_record_but_only_the_envelope_admits_the_claim(self) -> None:
        paths = self.metadata("A1")["allowed_paths"] + ["docs/outside.md"]
        self.assertTrue(self.widen("A1", paths, 'user: "yes, A1 may edit docs/outside.md"')["ok"])
        self.assert_refused(self.claim("A1"), "missing-authority")
        self.set_policy(goal_policy(envelope=["scripts/session_flow/**", "docs/outside.md"]))
        self.assertTrue(self.claim("A1")["ok"])

    def test_a_claim_over_a_protected_path_is_refused(self) -> None:
        for path in (".github/workflows/ci.yml", ".session-flow.json", "/etc", "scripts/session_flow/../../.git/config"):
            with self.subTest(path=path):
                answer = self.claim("A1", ["scripts/session_flow/views.py", path])
                self.assert_refused(answer, "missing-authority")
                self.assertEqual([path], answer["error"]["detail"]["paths"])

    def test_a_claim_inside_the_envelope_is_stamped_with_the_policy(self) -> None:
        answer = self.claim("A1", ["scripts/session_flow/views.py", "tests/goal/a1.py"])
        self.assertTrue(answer["ok"], answer)
        stamp = self.metadata("A1")["claim"]["policy"]
        self.assertEqual(
            {"autonomy": "goal", "source": "maintainer-standing-policy", "revision": REVISION}, stamp
        )


class EveryAcceptedItemTest(GoalCase):
    """A scope of every accepted item covers an item only while its acceptance names its scope."""

    def setUp(self) -> None:
        super().setUp()
        self.set_policy(goal_policy(scope={"seq": "accepted", "actions": ["implement"]}))

    def covered(self) -> bool:
        return self.call("policy", "--seq", SEQ)["result"]["covers"]["covered"]

    def test_an_accepted_item_is_covered_and_its_claim_is_stamped(self) -> None:
        self.assertTrue(self.covered())
        self.assertTrue(self.claim("A1")["ok"])
        self.assertEqual("goal", self.metadata("A1")["claim"]["policy"]["autonomy"])
        self.assert_refused(self.claim("A2", ["docs/outside.md"]), "missing-authority")

    def test_a_task_of_an_item_whose_acceptance_went_stale_is_refused(self) -> None:
        item = self.metadata()
        revised = self.call(
            "revise", "--seq", SEQ, payload={"expect_revision": item["revision"], "scope": "A different scope."}
        )
        self.assertTrue(revised["ok"], revised)
        self.assertFalse(self.covered())
        for paths in (None, [".github/workflows/x.yml"]):
            with self.subTest(paths=paths):
                answer = self.claim("A1", paths)
                self.assert_refused(answer, "missing-authority")
                self.assertEqual("scope-change", answer["error"]["detail"]["stop"])
        self.assertEqual("accepted", self.metadata("A1")["lifecycle"])
        self.assertEqual({"items": 0, "tasks": 0}, self.call("policy")["result"]["goal"]["spent"])


class CapacityTest(GoalCase):
    """Tasks and items claimed under the policy revision are counted from the records."""

    def test_the_task_beyond_the_capacity_is_refused(self) -> None:
        self.set_policy(goal_policy(capacity={"tasks": 2, "turns": 30}, envelope=WIDE_ENVELOPE))
        self.assertTrue(self.claim("A1")["ok"])
        self.assertTrue(self.claim("A2")["ok"])
        answer = self.claim("A3")
        self.assert_refused(answer, "missing-authority")
        self.assertEqual("capacity-exhausted", answer["error"]["detail"]["stop"])
        self.assertEqual("accepted", self.metadata("A3")["lifecycle"])
        goal = self.call("policy")["result"]["goal"]
        self.assertEqual({"items": 1, "tasks": 2}, goal["spent"])
        self.assertEqual({"items": None, "tasks": 0}, goal["remaining"])

    def test_reclaiming_a_counted_task_spends_nothing(self) -> None:
        self.set_policy(goal_policy(capacity={"tasks": 1, "turns": 30}))
        self.assertTrue(self.claim("A1")["ok"])
        self.assertTrue(self.claim("A1")["ok"])

    def test_a_new_policy_revision_renews_the_capacity(self) -> None:
        self.set_policy(goal_policy(capacity={"tasks": 1, "turns": 30}))
        self.assertTrue(self.claim("A1")["ok"])
        self.assert_refused(self.claim("A2"), "missing-authority")
        renewed = goal_policy(capacity={"tasks": 1, "turns": 30})
        renewed["authority"] = {"source": "maintainer-standing-policy", "revision": "2026-12-20T09:00:00Z"}
        self.set_policy(renewed)
        self.assertTrue(self.claim("A2")["ok"])

    def test_the_item_capacity_counts_distinct_items(self) -> None:
        self.set_policy(goal_policy(capacity={"items": 1, "turns": 30}))
        self.assertTrue(self.claim("A1")["ok"])
        self.assertTrue(self.claim("A2")["ok"])
        self.assertEqual(1, self.call("policy")["result"]["goal"]["spent"]["items"])


ITEM_ENVELOPE = ["scripts/session_flow/**", "tests/goal/**"]
NAMESPACE = "5a3d1c78-2e64-4b09-91f7-8c0d6e42a1b3"


def item_continuation(**changes: Any) -> dict:
    continuation: dict = {
        "actions": ["implement", "verify"],
        "capacity": {"tasks": 1, "turns": 30},
        "envelope": ITEM_ENVELOPE,
    }
    continuation.update(changes)
    return continuation


class ItemGoalModeTest(GoalCase):
    """An item's own goal policy comes from its acceptance and lasts as long as that acceptance applies."""

    def accept(self, seq: str = SEQ, continuation: dict | None = None, at: str = "2026-12-21T09:00:00Z") -> dict:
        payload: dict = {
            "expect_revision": self.call("show", "--seq", seq)["result"]["metadata"]["revision"],
            "actor": "user:mats",
            "authority": {"source": "the user's own words", "revision": at},
            "scope": ["implement", "verify"],
            "decided_at": at,
        }
        if continuation is not None:
            payload["continuation"] = continuation
        return self.call("accept", "--seq", seq, payload=payload)

    def source(self, seq: str = SEQ) -> str:
        return self.call("policy", "--seq", seq)["result"]["source"]

    def capture_second_item(self) -> str:
        captured = self.call("capture", "--seq", "SEQ-702", "--namespace", NAMESPACE, payload={"scope": "A second item."})
        self.assertTrue(captured["ok"], captured)
        self.assertTrue(self.accept("SEQ-702")["ok"])
        return "SEQ-702"

    def test_a_malformed_continuation_is_refused_and_writes_nothing(self) -> None:
        before = self.metadata()
        for continuation, field in (
            (item_continuation(actions=["push"]), "actions"),
            (item_continuation(autonomy="goal"), "autonomy"),
            ({"actions": ["implement"], "capacity": {"turns": 30}, "envelope": ITEM_ENVELOPE}, "capacity"),
        ):
            with self.subTest(field=field):
                self.assert_refused(self.accept(continuation=continuation), "invalid-policy", field)
        self.assertEqual(before, self.metadata())

    def test_a_claim_on_the_item_enforces_its_envelope(self) -> None:
        self.assertTrue(self.accept(continuation=item_continuation())["ok"])
        answer = self.claim("A1", ["scripts/session_flow/views.py", "docs/outside.md"])
        self.assert_refused(answer, "missing-authority")
        self.assertEqual("outside-envelope", answer["error"]["detail"]["stop"])
        self.assertIn("re-accepting the item", answer["error"]["message"])
        self.assertTrue(self.claim("A1", ["scripts/session_flow/views.py"])["ok"])
        stamp = self.metadata("A1")["claim"]["policy"]
        self.assertEqual({"autonomy": "goal", "source": "item-acceptance"}, {k: stamp[k] for k in ("autonomy", "source")})

    def test_a_claim_on_the_item_enforces_its_task_capacity(self) -> None:
        self.assertTrue(self.accept(continuation=item_continuation())["ok"])
        self.assertTrue(self.claim("A1", ["scripts/session_flow/views.py"])["ok"])
        answer = self.claim("A2", ["scripts/session_flow/store.py"])
        self.assert_refused(answer, "missing-authority")
        self.assertEqual("capacity-exhausted", answer["error"]["detail"]["stop"])
        goal = self.call("policy", "--seq", SEQ)["result"]["goal"]
        self.assertEqual({"items": 1, "tasks": 1}, goal["spent"])

    def test_a_reacceptance_starts_a_new_capacity_count(self) -> None:
        self.assertTrue(self.accept(continuation=item_continuation())["ok"])
        self.assertTrue(self.claim("A1", ["scripts/session_flow/views.py"])["ok"])
        self.assertTrue(self.accept(continuation=item_continuation(), at="2026-12-21T10:00:00Z")["ok"])
        self.assertTrue(self.claim("A2", ["scripts/session_flow/store.py"])["ok"])

    def test_another_item_without_a_policy_stays_guided(self) -> None:
        self.assertTrue(self.accept(continuation=item_continuation())["ok"])
        other = self.capture_second_item()
        self.assertEqual("none", self.source(other))
        claimed = self.call(
            "claim",
            "--seq",
            other,
            payload={
                "coordinator": "session-delegation",
                "actor": "agent:SEQ-702",
                "seq": other,
                "expect_revision": self.call("show", "--seq", other)["result"]["metadata"]["revision"],
                "allowed_paths": ["docs/outside.md"],
            },
        )
        self.assertTrue(claimed["ok"], claimed)
        self.assertNotIn("policy", self.call("show", "--seq", other)["result"]["metadata"]["claim"])

    def test_a_scope_change_ends_the_item_policy(self) -> None:
        self.assertTrue(self.accept(continuation=item_continuation())["ok"])
        self.assertEqual("item", self.source())
        item = self.metadata()
        revised = self.call("revise", "--seq", SEQ, payload={"expect_revision": item["revision"], "scope": "A different scope."})
        self.assertTrue(revised["ok"], revised)
        self.assertEqual("none", self.source())
        self.assertTrue(self.claim("A1", ["docs/outside.md"])["ok"])

    def test_reaccepting_without_a_continuation_turns_goal_mode_off(self) -> None:
        self.assertTrue(self.accept(continuation=item_continuation())["ok"])
        self.assertEqual("item", self.source())
        self.assertTrue(self.accept(at="2026-12-21T10:00:00Z")["ok"])
        self.assertEqual("none", self.source())
        self.assertNotIn("continuation", self.metadata()["acceptance"])

    def test_the_item_policy_wins_over_the_repository_policy(self) -> None:
        self.set_policy(goal_policy(capacity={"tasks": 2, "turns": 30}, envelope=WIDE_ENVELOPE))
        self.assertEqual("repo", self.source())
        self.assertTrue(self.accept(continuation=item_continuation())["ok"])
        answer = self.call("policy", "--seq", SEQ)["result"]
        self.assertEqual("item", answer["source"])
        self.assertEqual(1, answer["goal"]["capacity"]["tasks"])
        self.assert_refused(self.claim("A3"), "missing-authority")  # outside the item's envelope, inside the repo's
        self.assertEqual("repo", self.call("policy")["result"]["source"])

    def test_policy_reports_goal_only_for_an_item_a_goal_policy_covers(self) -> None:
        self.set_policy(goal_policy())  # its scope names SEQ-701 only
        other = self.capture_second_item()
        uncovered = self.call("policy", "--seq", other)["result"]
        self.assertEqual(("guided", "none"), (uncovered["autonomy"], uncovered["source"]))
        self.assertEqual({"seq": other, "covered": False}, uncovered["covers"])
        self.assertEqual(REVISION, uncovered["goal"]["authority"]["revision"])
        covered = self.call("policy", "--seq", SEQ)["result"]
        self.assertEqual(("goal", "repo"), (covered["autonomy"], covered["source"]))
        self.assertTrue(self.accept(other, continuation=item_continuation(), at="2026-12-21T10:00:00Z")["ok"])
        item = self.call("policy", "--seq", other)["result"]
        self.assertEqual(("goal", "item"), (item["autonomy"], item["source"]))

    def test_a_widening_may_cite_the_item_policy_revision(self) -> None:
        self.assertTrue(self.accept(continuation=item_continuation())["ok"])
        revision = self.call("policy", "--seq", SEQ)["result"]["goal"]["authority"]["revision"]
        paths = self.metadata("A2")["allowed_paths"] + ["tests/goal/fixture.json"]
        self.assertTrue(self.widen("A2", paths, self.policy_citation(revision))["ok"])
        outside = paths + ["docs/outside.md"]
        self.assert_refused(self.widen("A2", outside, self.policy_citation(revision)), "missing-authority")

    def test_a_hand_edited_bad_continuation_is_refused_on_read(self) -> None:
        self.assertTrue(self.accept(continuation=item_continuation())["ok"])
        intent = self.project / "_devdocs" / "work" / "seq-701" / "intent.md"
        text = intent.read_text(encoding="utf-8")
        intent.write_text(text.replace('"actions": [\n        "implement",\n        "verify"\n      ]', '"actions": "push"'), encoding="utf-8")
        self.assert_refused(self.call("policy", "--seq", SEQ), "invalid-policy", "actions")


class DecisionsStayWithTheUserTest(GoalCase):
    """The policy is never the authority for an acceptance, a same-meaning decision or a takeover."""

    def test_the_policy_cannot_accept(self) -> None:
        self.set_policy(goal_policy())
        held = self.metadata()
        payload = {
            "expect_revision": held["revision"],
            "actor": "session-delegation",
            "authority": {"source": "continuation-policy", "revision": REVISION},
            "scope": ["implement"],
        }
        self.assert_refused(self.call("accept", "--seq", SEQ, payload=payload), "missing-authority")

    def test_the_policy_cannot_take_a_claim_over(self) -> None:
        self.set_policy(goal_policy())
        self.assertTrue(self.claim("A1", actor="agent:first")["ok"])
        held = self.metadata("A1")
        payload = {
            "coordinator": "session-delegation",
            "actor": "agent:second",
            "seq": SEQ,
            "task": "A1",
            "expect_revision": held["revision"],
            "allowed_paths": held["allowed_paths"],
            "takeover_claim": {
                "actor": "session-delegation",
                "authority": {"source": "continuation-policy", "revision": REVISION},
            },
        }
        answer = self.call("claim", "--seq", SEQ, "--task", "A1", payload=payload)
        self.assert_refused(answer, "missing-authority")
        self.assertEqual("agent:first", self.metadata("A1")["claim"]["actor"])


if __name__ == "__main__":
    unittest.main()
