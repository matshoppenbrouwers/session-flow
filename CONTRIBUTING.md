# Contributing to session-flow

## Skill Quality Checklist

Before submitting a skill:

- [ ] YAML frontmatter has only `name` and `description`
- [ ] Description includes what it does AND when to trigger
- [ ] SKILL.md is under 500 lines
- [ ] Opens with one sentence saying what it is about to do and what it will produce
- [ ] Cross-references other steps by name, not number
- [ ] No project-specific paths or tool references
- [ ] Uses the path resolution pattern (config → detect → suggest init)

## Agent Quality Checklist

- [ ] YAML frontmatter has `name`, `description`, `tools`, `model: inherit`
- [ ] **Use `model: inherit`** so the agent runs on the user's session model (e.g. a user running Opus 4.7 gets Opus 4.7 subagents automatically). Omitting the field defaults to Sonnet — that is *not* inheritance. Only pin a specific tier (`model: opus` / `sonnet` / `haiku`) when the agent has a hard capability requirement.
- [ ] No project-specific paths or framework assumptions
- [ ] Reads project conventions from CLAUDE.md / AGENTS.md
- [ ] Has a performance budget or scope constraint
- [ ] Output format is structured and actionable

## Testing Changes

Run the suite from the repository root:

```bash
python3 -B -m unittest discover -s tests -v
```

It needs Python 3.9+ and nothing else: no third-party packages, no network. The tests in
`tests/` cover the runtime: its records, store and generated views; the repair and continuation
paths; the packaged standalone installation; end-to-end scenarios against a temporary work root;
and the release metadata, meaning the four version strings and the two shipped descriptions.

**What it does not cover: host invocation.** Nothing in the suite starts Claude Code, loads a
skill through a host, or checks that a skill's prose actually drives an agent the way it reads. A
skill body is exercised only where a test asserts on its text. Run these by hand before submitting
a change to a skill or an agent:

1. Install to a clean `~/.claude/skills/` directory
2. Grep for project-specific paths: `grep -r "pkb/\|_devdocs/\|tauri\|WSL" skills/ agents/`
3. Verify each skill triggers correctly by invoking its slash command
4. Run through the full chain on a sample project

For Simplify and `/code-economy-auditor`, use the [code economy evaluation](dev/code_economy_eval/README.md)
to check agent choices and the evidence behind each recommendation. The installation tests cover
the packaged files, including standalone installs with a local agent of the same name.

### Measuring context cost

`tests/test_token_baseline.py` measures every skill, agent and command in bytes, with bytes/4 as a
token estimate, and the frontmatter descriptions that load in every session. It fails when a file
or the description total grows past its ceiling in the table at the top of the file. The ceilings
catch growth, they are not a budget: when the growth is intended, raise the ceiling. Print the
current numbers with `python3 tests/test_token_baseline.py --report`.

`dev/skill_usage_report.py` sums the billed usage (input, cache read, cache write, output) per
session-flow skill invocation from local Claude Code transcripts, by default those under
`~/.claude/projects`. It only reads, skips what it cannot parse, and always exits 0. It is not part
of the suite or of the installed plugin, because the transcript format is not a stable contract.

## Type Checking

The runtime is type-checked with [pyright](https://github.com/microsoft/pyright): `strict` for
`scripts/` and `skills/code-economy-auditor/audit.py`, `basic` for `tests/` and `dev/`, against
Python 3.9. `pyrightconfig.json` at the repository root holds the settings, so run it from there
with no arguments:

```bash
pyright
```

pyright is a development tool only. Installing or running session-flow never needs it, and the
runtime stays standard-library Python. Install it once with any of:

```bash
pipx install pyright          # or: uv tool install pyright
npm install --global pyright
```

The PyPI package is a wrapper that fetches Node.js on first use. `tests/test_typecheck.py` runs
pyright when it is on `PATH` and skips when it is not, so the suite still needs nothing but Python.

Conventions the configuration relies on:

- Shared types live in `scripts/session_flow/_types.py`. Modules import them under
  `if TYPE_CHECKING:` with `from __future__ import annotations`, and write a `cast` target as a
  string (`cast("Record", value)`), so the types cost nothing at run time.
- Anything decoded from JSON (a record's metadata fence, an `--input` payload,
  `.session-flow.json`) is `JSONValue` or `JSONObject` until checked. Narrow it with
  `isinstance`; cast to a `TypedDict` only where the validation that justifies it has just run.
- Only Python 3.9 typing may run: no `X | Y` outside annotations, no `typing_extensions`, and
  optional `TypedDict` keys through a `total=False` subclass. `pythonVersion` makes pyright refuse
  anything newer.
- A finding that cannot be fixed without distorting the code takes a rule-specific
  `# pyright: ignore[ruleName]` with the reason on the same line, never a bare ignore.
- `scripts/session-flow.py` must still parse on old interpreters so it can tell them to upgrade,
  so its signatures are `# type:` comments rather than annotations.

## Pull Request Guidelines

- One skill per PR (unless tightly coupled)
- Include before/after examples if changing behavior
- Update CHANGELOG.md
- Update README.md if adding new skills or changing the chain
