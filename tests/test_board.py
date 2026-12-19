"""The generated HTML backlog board.

The board is a view: `render --html` writes it from the records the sequence view loads, a
project that sets `paths.board` gets it after every write, and no operation commits it. These
cases assert that it is deterministic, that its Content-Security-Policy admits exactly its own
style and script, that hostile record text cannot leave the data block or reach a link, and that
the derived fields and suggested commands follow the records.
"""

import base64
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Optional, cast

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_ROOT = REPO_ROOT / "scripts"
ENTRYPOINT = SCRIPTS_ROOT / "session-flow.py"
ASSETS = SCRIPTS_ROOT / "session_flow" / "assets"
GIT_AVAILABLE = shutil.which("git") is not None
NEEDS_GIT = "git is required to version the work root"

if str(SCRIPTS_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT))

from session_flow import board  # noqa: E402
from session_flow._types import Request  # noqa: E402

HOSTILE_TITLE = "<img src=x onerror=alert(1)></script><script>alert(2)</script><!-- open"
HOSTILE_SCOPE = "Line\u2028separator and\u2029paragraph </SCRIPT > <!-- & javascript:alert(3)"
HOSTILE_BODY = "</script><script>alert(4)</script>"
HOSTILE_ANNOTATION = "javascript:alert(document.domain)"
DATA_RE = re.compile(r'<script type="application/json" id="board-data">(.*?)</script>', re.S)
STYLE_RE = re.compile(r"<style>(.*?)</style>", re.S)
SCRIPT_RE = re.compile(r"<script>(.*?)</script>", re.S)
CSP_RE = re.compile(r'<meta http-equiv="Content-Security-Policy" content="([^"]*)">')
HREF_RE = re.compile(r"^[A-Za-z0-9._~/%-]+$")
STAMP = "2026-11-02T09:00:00Z"


def page_data(page: str) -> dict:
    match = DATA_RE.search(page)
    assert match is not None, "the page carries no data block"
    return json.loads(match.group(1))


def sha256_source(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode("ascii") + "'"


class Project:
    """A disposable project whose work root is built through the runtime CLI."""

    def __init__(self, directory: Path, config: Optional[dict] = None):
        self.root = directory
        self.root.mkdir(parents=True, exist_ok=True)
        paths = {"work": "_devdocs/work", "sequence": "_devdocs/SEQUENCE.md"}
        paths.update(config or {})
        (self.root / ".session-flow.json").write_text(json.dumps({"paths": paths}), encoding="utf-8")
        self.payloads = 0

    def run(self, command: str, *arguments: str, payload: Optional[dict] = None) -> dict:
        call = [sys.executable, "-B", str(ENTRYPOINT), command, "--project-root", str(self.root), *arguments]
        if payload is not None:
            self.payloads += 1
            path = self.root.parent / f"{self.root.name}-payload-{self.payloads}.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            call += ["--input", str(path)]
        completed = subprocess.run(call, capture_output=True, text=True, check=False)
        return json.loads(completed.stdout)

    def ok(self, command: str, *arguments: str, payload: Optional[dict] = None) -> dict:
        answer = self.run(command, *arguments, payload=payload)
        if not answer["ok"]:
            raise AssertionError(f"{command} {arguments} failed: {answer['error']}")
        return answer["result"]

    def revision(self, seq: str, task: Optional[str] = None) -> int:
        address = ["--seq", seq] + (["--task", task] if task else [])
        return self.ok("show", *address)["metadata"]["revision"]

    @property
    def board(self) -> Path:
        return self.root / "_devdocs" / "board.html"

    def git(self, *arguments: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(self.root), *arguments], capture_output=True, text=True, check=False)


def build_project(directory: Path, config: Optional[dict] = None) -> Project:
    """Three items: a hostile captured one, an active one with a task graph, one needing breakdown."""
    project = Project(directory, config)
    project.git("init", "-b", "main")
    project.git("config", "user.email", "fixture@example.invalid")
    project.git("config", "user.name", "Fixture Coordinator")
    project.ok("bind-namespace")
    namespace = json.loads((project.root / "_devdocs" / "work" / "namespace.json").read_text())["namespace"]

    def capture(seq: str, title: str, scope: str, task: Optional[str] = None, extra: Optional[dict] = None, body: str = "") -> None:
        metadata = {"title": title, "provenance": {"captured_at": STAMP}}
        metadata.update(extra or {})
        address = ["--seq", seq] + (["--task", task] if task else [])
        project.ok("capture", *address, "--namespace", namespace,
                   payload={"scope": scope, "body": body, "metadata": metadata})

    def accept(seq: str, task: Optional[str] = None) -> None:
        address = ["--seq", seq] + (["--task", task] if task else [])
        project.ok("accept", *address, payload={
            "actor": "user:owner",
            "authority": {"source": "the owner's approval", "revision": STAMP},
            "scope": ["implement"], "expect_revision": project.revision(seq, task), "decided_at": STAMP})

    def claim(seq: str, actor: str, task: Optional[str] = None) -> None:
        target = {"seq": seq, **({"task": task} if task else {})}
        address = ["--seq", seq] + (["--task", task] if task else [])
        project.ok("claim", *address, payload=dict(
            target, actor=actor, expect_revision=project.revision(seq, task),
            allowed_paths=["src/" + actor.split(":")[-1] + ".py"], claimed_at=STAMP))

    capture("SEQ-001", HOSTILE_TITLE, HOSTILE_SCOPE, body=HOSTILE_BODY,
            extra={"annotations": [HOSTILE_ANNOTATION], "priority": "P3", "order": 1})
    capture("SEQ-002", "Board view", "Render the board.", extra={"priority": "P1", "order": 2})
    accept("SEQ-002")
    capture("SEQ-002", "Data model", "Build the data.", task="A1",
            extra={"parent": "SEQ-002", "allowed_paths": ["src/a1.py"]})
    capture("SEQ-002", "Page", "Render the page.", task="A2",
            extra={"parent": "SEQ-002", "depends_on": ["SEQ-002/A1"], "allowed_paths": ["src/a2.py"]})
    accept("SEQ-002", "A1")
    accept("SEQ-002", "A2")
    claim("SEQ-002", "agent:lead")
    claim("SEQ-002", "agent:a1", task="A1")
    project.ok("record-result", "--seq", "SEQ-002", "--task", "A1", payload={
        "seq": "SEQ-002", "task": "A1", "actor": "agent:a1", "expect_revision": project.revision("SEQ-002", "A1"),
        "result": {"outcome": "passed", "summary": "done", "recorded_at": "2026-11-03T09:00:00Z",
                   "evidence": {"criteria": "tests pass", "revision": "abc"}}})
    capture("SEQ-003", "Research the rest", "Find out.", extra={"needs_breakdown": True, "order": 3})
    (project.root / "_devdocs" / "work" / "seq-002" / "spec.md").write_text("# Spec\n", encoding="utf-8")
    return project


@unittest.skipUnless(GIT_AVAILABLE, NEEDS_GIT)
class BoardRenderTest(unittest.TestCase):
    """`render --html` over a work root built through the runtime."""

    @classmethod
    def setUpClass(cls):
        cls.temporary = Path(tempfile.mkdtemp(prefix="session-flow-board-"))
        cls.addClassCleanup(shutil.rmtree, cls.temporary, True)
        cls.project = build_project(cls.temporary / "first" / "proj")
        cls.result = cls.project.ok("render", "--html")
        cls.page = cls.project.board.read_text(encoding="utf-8")
        cls.data = page_data(cls.page)
        cls.items = {item["seq"]: item for item in cls.data["items"]}

    def test_the_board_lands_beside_the_sequence(self):
        self.assertEqual(str(self.project.board), self.result["board"]["path"])
        self.assertTrue(self.result["board"]["written"])
        self.assertEqual(
            board.records.digest(self.page), self.result["board"]["digest"]
        )

    def test_the_board_is_never_part_of_the_committed_views(self):
        self.assertNotIn(str(self.project.board), self.result["generated"])
        self.assertNotIn(str(self.project.board), [entry["path"] for entry in self.result["written"]])

    def test_a_second_render_holds_the_same_bytes_and_writes_nothing(self):
        again = self.project.ok("render", "--html")
        self.assertFalse(again["board"]["written"])
        self.assertEqual(self.page, self.project.board.read_text(encoding="utf-8"))

    def test_the_page_does_not_depend_on_where_the_project_lies(self):
        moved = self.temporary / "second" / "elsewhere" / "proj"
        shutil.copytree(self.project.root, moved)
        self.assertTrue(Project(moved).ok("render", "--html")["board"]["path"].startswith(str(moved)))
        self.assertEqual(self.page, (moved / "_devdocs" / "board.html").read_text(encoding="utf-8"))
        self.assertNotIn(str(self.temporary), self.page)

    def test_the_policy_admits_only_the_pages_own_style_and_script(self):
        policy_match = CSP_RE.search(self.page)
        style_match = STYLE_RE.search(self.page)
        script_match = SCRIPT_RE.search(self.page)
        assert policy_match is not None and style_match is not None and script_match is not None
        policy = policy_match.group(1).replace("&#x27;", "'")
        style = style_match.group(1)
        script = script_match.group(1)
        self.assertEqual(
            f"default-src 'none'; script-src {sha256_source(script)}; style-src {sha256_source(style)}; "
            "img-src 'none'; base-uri 'none'; form-action 'none'",
            policy,
        )
        self.assertEqual((ASSETS / "board.css").read_text(encoding="utf-8"), style)
        self.assertEqual((ASSETS / "board.js").read_text(encoding="utf-8"), script)
        self.assertLess(self.page.index("Content-Security-Policy"), self.page.index("<style>"))

    def test_hostile_record_text_cannot_leave_the_data_block(self):
        self.assertEqual(2, self.page.lower().count("</script"))
        self.assertNotIn("<!--", self.page)
        self.assertNotIn("\u2028", self.page)
        self.assertNotIn("\u2029", self.page)
        self.assertNotIn("<img", self.page)
        item = self.items["SEQ-001"]
        self.assertEqual(HOSTILE_TITLE, item["title"])
        self.assertEqual(HOSTILE_SCOPE, item["scope"])
        self.assertEqual(HOSTILE_BODY, item["body"])
        self.assertEqual([HOSTILE_ANNOTATION], item["annotations"])

    def test_every_link_is_a_relative_path_to_a_named_file(self):
        hrefs = [self.data["sequence_href"]]
        for item in self.data["items"]:
            hrefs += [href for href in item["links"].values() if href is not None]
            hrefs += [task["links"]["record"] for task in item["tasks"]]
        for href in hrefs:
            with self.subTest(href=href):
                self.assertRegex(href, HREF_RE)
                self.assertFalse(href.startswith("/"))
        self.assertEqual("work/seq-001/intent.md", self.items["SEQ-001"]["links"]["intent"])
        self.assertEqual("SEQUENCE.md", self.data["sequence_href"])

    def test_spec_and_plan_are_linked_only_when_they_exist(self):
        links = self.items["SEQ-002"]["links"]
        self.assertEqual("work/seq-002/spec.md", links["spec"])
        self.assertIsNone(links["plan"])

    def test_the_item_carries_its_claim_tasks_and_evidence(self):
        item = self.items["SEQ-002"]
        self.assertEqual("active", item["lifecycle"])
        self.assertEqual("tasks", item["kind"])
        self.assertEqual("agent:lead", item["claim"]["actor"])
        self.assertEqual(STAMP, item["claim"]["claimed_at"])
        self.assertEqual({"total": 2, "done": 1}, item["task_counts"])
        first, second = item["tasks"]
        self.assertEqual(("SEQ-002/A1", "done"), (first["name"], first["lifecycle"]))
        self.assertEqual("passed", first["result"]["outcome"])
        self.assertIsNone(first["claim"], "a claim whose result is recorded no longer holds")
        self.assertEqual([("tests pass", "pass", True)],
                         [(entry["criteria"], entry["result"], entry["applies"]) for entry in first["evidence"]])
        self.assertEqual(["SEQ-002/A1"], second["depends_on"])
        self.assertEqual([], second["waiting_on"])
        self.assertEqual(["src/a2.py"], second["allowed_paths"])
        self.assertTrue(second["ready"])
        self.assertEqual("2026-11-03T09:00:00Z", item["last_change"])
        self.assertTrue(item["acceptance"]["applies"])

    def test_commands_follow_each_items_state(self):
        self.assertEqual(["/session-delegation SEQ-002 A2"], [c["command"] for c in self.items["SEQ-002"]["commands"]])
        self.assertEqual(["/session-groom"], [c["command"] for c in self.items["SEQ-003"]["commands"]])
        self.assertEqual(
            ["/session-research-design SEQ-001", "/session-next SEQ-001"],
            [c["command"] for c in self.items["SEQ-001"]["commands"]],
        )

    def test_items_keep_the_sequence_order(self):
        self.assertEqual(["SEQ-001", "SEQ-002", "SEQ-003"], [item["seq"] for item in self.data["items"]])
        self.assertEqual(["captured", "accepted", "active", "done"], [c["id"] for c in self.data["columns"]])
        self.assertEqual(["deferred"], self.data["parked"]["states"])


@unittest.skipUnless(GIT_AVAILABLE, NEEDS_GIT)
class BoardOptInTest(unittest.TestCase):
    """Without `paths.board` nothing changes; with it every write refreshes an uncommitted board."""

    def setUp(self):
        self.temporary = Path(tempfile.mkdtemp(prefix="session-flow-board-opt-"))
        self.addCleanup(shutil.rmtree, self.temporary, True)

    def test_without_opt_in_render_writes_no_board(self):
        project = build_project(self.temporary / "plain")
        result = project.ok("render")
        self.assertNotIn("board", result)
        self.assertFalse(project.board.exists())

    def test_the_configured_board_follows_every_write_and_is_never_committed(self):
        project = build_project(self.temporary / "opted", {"board": "_devdocs/board.html"})
        self.assertIn("Research the rest", project.board.read_text(encoding="utf-8"))
        answer = project.ok("revise", "--seq", "SEQ-003", payload={
            "expect_revision": project.revision("SEQ-003"), "metadata": {"title": "Retitled item"}})
        self.assertTrue(answer["views"]["render"]["board"]["written"])
        self.assertIn("Retitled item", project.board.read_text(encoding="utf-8"))
        tracked = project.git("ls-files").stdout.split()
        self.assertNotIn("_devdocs/board.html", tracked)
        self.assertNotIn("board.html", project.git("log", "--name-only", "--format=").stdout)

    def test_the_html_flag_is_refused_on_other_commands(self):
        project = Project(self.temporary / "refused")
        answer = project.run("select", "--html")
        self.assertFalse(answer["ok"])
        self.assertEqual("invalid-request", answer["error"]["code"])

    def test_a_board_that_cannot_be_written_is_reported_not_raised(self):
        project = build_project(self.temporary / "blocked")
        (project.root / "_devdocs" / "blocked").mkdir()
        Project(project.root, {"board": "_devdocs/blocked"})
        result = project.ok("render")
        self.assertFalse(result["board"]["written"])
        self.assertIn("could not be written", result["board"]["reason"])


class EmbeddingTest(unittest.TestCase):
    """The embedding and the page assets, without a work root."""

    def test_embedded_json_cannot_close_a_script_or_open_a_comment(self):
        hostile = {"text": "</script><!--\u2028\u2029&<>", "key</script>": ["<!--"]}
        encoded = board.embed_json(hostile)
        for fragment in ("<", ">", "&", "\u2028", "\u2029"):
            self.assertNotIn(fragment, encoded)
        self.assertEqual(hostile, json.loads(encoded))

    def test_the_script_uses_no_html_sink(self):
        script = (ASSETS / "board.js").read_text(encoding="utf-8")
        for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "import("):
            with self.subTest(sink=sink):
                self.assertNotIn(sink, script)

    def test_the_assets_name_no_external_resource(self):
        for name in ("board.html", "board.css", "board.js"):
            text = (ASSETS / name).read_text(encoding="utf-8")
            with self.subTest(asset=name):
                urls = re.findall(r"(?:https?:)?//[A-Za-z0-9.-]+\.[a-z]{2,}", text)
                self.assertEqual([], [url for url in urls if url != "http://www.w3.org"], urls)
                self.assertNotIn("@import", text)
                self.assertNotRegex(text, r"\bsrc\s*=")

    def test_the_template_fills_each_placeholder_once(self):
        template = (ASSETS / "board.html").read_text(encoding="utf-8")
        self.assertEqual(
            ["CSP", "TITLE", "STYLE", "DATA", "SCRIPT"], board.PLACEHOLDER_RE.findall(template)
        )
        self.assertNotIn('style="', template)
        self.assertNotRegex(template, r"\son[a-z]+=")

    def test_commands_for_each_state(self):
        def view(lifecycle, tasks=(), stale=False, needs=False):
            return {"seq": "SEQ-042", "lifecycle": lifecycle, "tasks": list(tasks), "needs_breakdown": needs,
                    "acceptance": {"stale": stale}}

        def task(name, lifecycle, ready=False):
            return {"task": name, "lifecycle": lifecycle, "ready": ready}

        cases = [
            (view("captured", needs=True), ["/session-groom"]),
            (view("accepted"), ["/session-next SEQ-042"]),
            (view("active"), ["/session-verify SEQ-042"]),
            (view("active", [task("A1", "accepted", True), task("A2", "accepted", True)]),
             ["/session-delegation SEQ-042 A1 A2"]),
            (view("active", [task("A1", "done"), task("A2", "done")]), ["/session-verify SEQ-042"]),
            (view("active", [task("A1", "active")]), ["/session-status SEQ-042"]),
            (view("active", [task("A1", "accepted", True)], stale=True), ["/session-status SEQ-042"]),
            (view("blocked"), ["/session-status SEQ-042", "/session-debug SEQ-042"]),
            (view("done"), ["/session-status SEQ-042"]),
            (view("deferred"), []),
            (view("cancelled"), []),
        ]
        for item, expected in cases:
            with self.subTest(lifecycle=item["lifecycle"], tasks=item["tasks"]):
                self.assertEqual(expected, [entry["command"] for entry in board.suggested_commands(item)])

    def test_a_board_is_wanted_only_on_request_or_opt_in(self):
        base = {"sequence_path": "/p/_devdocs/SEQUENCE.md"}
        self.assertIsNone(board.board_path(cast("Request", base)))
        self.assertEqual(Path("/p/_devdocs/board.html"), board.board_path(cast("Request", dict(base, html=True))))
        self.assertEqual(
            Path("/p/out/b.html"), board.board_path(cast("Request", dict(base, board_path="/p/out/b.html")))
        )


if __name__ == "__main__":
    unittest.main()
