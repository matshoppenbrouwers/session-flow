# Goal mode

How a coordinator carries accepted work to a verified result without returning to the user between
steps, and where it still stops. Read this file only when goal mode is set for the work: `policy --seq <item>` reports `"autonomy": "goal"`, because the item's acceptance carries a `continuation` ("Per-item goal mode" below) or the `continuation` policy in `.session-flow.json` sets `"autonomy": "goal"` and its `scope.seq` covers the item. Without either the run is guided: every skill
behaves as its own text says, and nothing here applies.

Goal mode changes when the coordinator asks the user. It does not change what the runtime allows,
who decides acceptance, or who authorizes delivery. One actor per task, a claim before every
dispatch, and one mutating runtime call at a time hold exactly as in guided mode.

## The policy

The mode lives in one place, the `continuation` object:

```json
"continuation": {
  "autonomy": "goal",
  "authority": {"source": "maintainer-standing-policy", "revision": "2026-12-19T09:00:00Z"},
  "scope": {"seq": ["SEQ-042"], "actions": ["implement", "test", "refine", "verify", "commit"]},
  "capacity": {"items": 1, "tasks": 8, "turns": 40},
  "envelope": ["src/feature/**", "tests/feature/**"],
  "stop_conditions": [],
  "hard_stops": []
}
```

| Key | Meaning |
|-----|---------|
| `autonomy` | `guided` (the default when absent) or `goal`. Any other value is refused. |
| `authority` | Who set the policy and its `revision`. The user renews or changes the policy by editing it and giving it a new revision. |
| `scope.seq` | The SEQ identities the run may take, or `"accepted"` for every item whose acceptance applies now. |
| `scope.actions` | Drawn only from `implement`, `test`, `refine` (post-implementation), `verify` and `commit` (a local commit). |
| `capacity` | `turns` (required) bounds the `/goal` condition. `items` and `tasks` (at least one) are counted and enforced by the runtime. |
| `envelope` | Paths inside which a task's `allowed_paths` may be widened without asking. |
| `stop_conditions` | The guided tokens `result-not-passed` and `delivery-outstanding`; may be empty. |
| `hard_stops` | Optional extra stops. They add to the fixed stops below and never remove one. |

Check the policy before the run and before each dispatch:

```bash
python3 -B "$ENTRYPOINT" --project-root "$PROJECT_ROOT" policy --seq SEQ-042
```

`policy` is read-only. It returns the validated policy, the capacity `spent` and `remaining`, the
effective `hard_stops`, and whether the policy `covers` the named item. With `--seq`, `autonomy` and
`source` are that item's mode: an item the repository policy does not cover reports `"autonomy":
"guided"` and `"source": "none"`, while `goal` still shows the repository policy and
`covers.covered` is `false`. A malformed goal policy is
refused as `invalid-policy`, and the message names the field and the fix; report it to the user and
stop. The runtime refuses, among others, an unknown `autonomy`, a missing `scope`, `capacity` or
`envelope`, a `tokens` capacity (the runtime cannot observe tokens), an action such as `push`,
`deploy` or `accept`, and an envelope entry that is absolute, escapes the project root, names the
whole project or a wildcard pattern, or covers `.git`, `.github`, `.claude`, `.codex`,
`.session-flow.json`, `CLAUDE.md`, `AGENTS.md`, the work root or the sequence view.

## Per-item goal mode

Goal mode can be set for one work item, when the user accepts it, instead of for the whole
repository. The `accept` payload takes an optional `continuation`: the policy above without
`autonomy`, `authority` and `scope.seq`, with `actions` at the top level.

```json
{"expect_revision": 5, "actor": "<who decided>",
 "authority": {"source": "<the user's approval>", "revision": "<timestamp>"},
 "scope": ["implement", "verify"],
 "continuation": {
   "actions": ["implement", "test", "refine", "verify", "commit"],
   "capacity": {"tasks": 8, "turns": 40},
   "envelope": ["src/feature/**", "tests/feature/**"]
 }}
```

`capacity`, `envelope`, `stop_conditions` (default none) and `hard_stops` mean what they mean in the
repository policy, and the same validators refuse a malformed one as `invalid-policy` before
anything is written. Any other key is refused.

- **Precedence.** For that item, its own `continuation` wins over the repository policy. Other
  items keep the repository policy, or guided mode when there is none.
- **Lifetime.** The `continuation` is stored inside the acceptance, so it applies only while the
  acceptance names the item's current scope. A scope change ends it with the acceptance, and so does
  `deferred` or `cancelled`. A same-meaning decision keeps both.
- **Capacity.** Each acceptance starts its own count: claims are stamped with the item and the
  acceptance time, and re-accepting renews the capacity.
- **Turning it off.** Re-accept without `continuation`.
- **Authority.** Only the user's own words set it. The runtime reports the claim stamp's source as
  `item-acceptance`, and, like `continuation-policy`, it is never authority for an acceptance, a
  same-meaning decision or a takeover.

Claims, widening corrections and `policy --seq` use it as the repository policy is used; a widening
correction cites source `continuation-policy` with the `revision` that `policy --seq <item>` reports
(`<item>@<accepted_at>`). `policy` reports `"source"`: `item`, `repo` or `none` (no goal policy
applies to the item). `doctor` checks the
repository policy only, so find an item's goal mode with `policy --seq <item>`.

### What the runtime enforces

For records the policy covers:

- **Capacity.** A `claim` is refused as `missing-authority` with `detail.stop` `capacity-exhausted`
  once the tasks or items claimed under the current policy revision reach the capacity. A re-claim
  of an identity already counted spends nothing. Each claim made under the policy records the policy
  as `claim.policy`, which is what the count reads. A record moved to `deferred` or `cancelled` drops
  its claim, so it stops counting; that is a decision about scope, not a way to renew capacity.
- **The envelope.** A `claim` is refused as `missing-authority` with `detail.stop`
  `outside-envelope` when a path it names, or a path in the record's own `allowed_paths`, lies
  outside the envelope. The envelope cannot cover a protected path, so such a path is always
  outside. A `revise` or `transition` that widens `allowed_paths` needs authority in its
  `correction`: either the policy's provenance, with every added path inside the envelope, or the
  user's approval quoted in their words, as in guided mode. A widening with neither, or one citing
  the policy outside the envelope, is refused the same way. A quoted approval records the wider
  path on the record; it does not admit the claim. Only the envelope does, and only the user edits
  it.
- **A scope of every accepted item.** With `scope.seq` set to `"accepted"`, a `claim` on an item
  whose acceptance does not name its current scope, or on one of its tasks, is refused as
  `missing-authority` with `detail.stop` `scope-change`.
- **Decisions.** `continuation-policy` is never accepted as the authority of an acceptance, a
  same-meaning decision or a claim takeover.

Under a scope that names its items, records of other items keep guided behaviour, so another
session on the same work root is not bound by this run's capacity or envelope. Scope is therefore
checked by the coordinator with `policy --seq`, not refused by `claim`. Turns are not observable by
the runtime; they bound the run through the `/goal` condition. The runtime cannot tell a quoted
approval the user gave from one they did not, so never write an approval the user did not give.
A claim is checked before the work root is locked, so two claims sent at the same moment can both
pass a capacity that had room for one: dispatch the claims of a wave one after another.

## What goal mode allows

Inside the policy's scope, actions and capacity, the coordinator may, without asking, do the
following. Each step needs its action in `scope.actions`: `implement` and `test` for dispatching,
`refine` for post-implementation, `verify` for verification, `commit` for a local commit. A step whose
action the policy does not name is left for the user and listed in the final report.

- Dispatch the accepted tasks of an item in dependency order, wave after wave, as soon as each
  wave's prerequisites are `done`. When the user names an item rather than task IDs, the set is
  every `accepted` task of that item; echo it in the report instead of asking for confirmation.
- Dispatch `test-author` before the implementers and the implementers on cheaper models, as
  `/session-delegation` describes. Delegation is the default for any task that saves time.
- Widen a task's `allowed_paths` to paths inside the envelope, with the policy as provenance:

  ```json
  {"expect_revision": 4, "metadata": {"allowed_paths": ["src/feature/a.py", "src/feature/b.py"]},
   "correction": {"actor": "<coordinator>",
                  "authority": {"source": "continuation-policy", "revision": "<policy authority.revision>"},
                  "reason": "<why the task needs the path>"}}
  ```

  Then the same actor re-claims with the full new list, as guided mode does.
- Run `/session-post-implementation` with the preset its own rule recommends for the work's
  consequence, and with the add-ons that rule implies, instead of asking the configuration
  questions. Paths not authored by this run stay unrelated.
- Run `/session-verify` with the six-row matrix proposed and used without confirmation. Show the
  matrix and the hypothesis list in the final report instead of waiting on them.
- Repair: when verification or a task fails, re-claim the failing task and dispatch a fix, then run
  the failing checks again. Verify itself still patches nothing.
- Commit locally, on the working branch, the paths this run authored, by the staging rule of
  `/session-post-implementation`.
- Take the next item the policy allows once the current one is verified, until the goal is met, the
  capacity is spent or a stop holds.

## Hard stops

These go to the user. When one holds, finish recording the units already dispatched, print the
status, and end the run with the stop's name and the smallest next action the user can take.

| Hard stop | When it holds | Smallest next action to report |
|-----------|---------------|-------------------------------|
| `scope-change` | An item's acceptance no longer names its fingerprint, the work needs a change to accepted scope, a captured item would need acceptance, a `deferred` or `cancelled` item would have to be brought back, accepted work would have to be deferred or cancelled, or a same-meaning decision is needed | The two fingerprints or the proposed change, for the user to accept or decline |
| `outside-envelope` | A write, a widening or a claim outside the envelope, or the runtime refused one | The path, the task, and why it is needed, for the user to add to the policy's envelope |
| `push-default-branch` | Any push to the default branch | The commit range to push, for the user to authorize |
| `deploy` | Any deployment or release to an environment | The revision and target |
| `live-data-write` | A write to data the user cannot recreate: production databases, live services, user files outside the repository | The operation and its target |
| `release-action` | A tag, a publish, an announcement, or any push | The action, as `/session-release` prints it |
| `verify-failed-after-repairs` | `/session-verify` still fails after two repair attempts | The failing criteria, both attempts, and the evidence |
| `capacity-exhausted` | The runtime refused a claim for capacity | Units run and the next candidate, for the user to renew the policy |
| `invalid-policy` | The runtime refused the policy | The runtime's message |

The guided stops in `/session-next` (`stop-condition-met`, `missing-authority`, `no-candidate`)
still end the run, and so does any extra stop named in `hard_stops`. A stop is not a failure to work
around: do not re-scope, re-split, re-assign or re-word work to get past one.

## What goal mode never does

- **Acceptance stays with the user.** Goal mode never accepts a captured item, never records a
  same-meaning decision, and never takes over another actor's claim. `scope: "accepted"` means items
  the user already accepted.
- **Parked and retired work stays where the user left it.** Goal mode never moves a `deferred` or
  `cancelled` record back to `captured` or `accepted`, and never defers or cancels accepted work.
  The runtime lets a named decision actor make those moves, so nothing but this rule stops a
  coordinator from naming itself; each one is a `scope-change` stop.
- **Delivery authority is unchanged.** A passing task, a verified item, a commit or this policy
  grants no push, merge, pull request, deployment or external post. `/session-next`'s delivery
  section applies as written, and its steps start only on the user's own instruction.
- **Release actions stay separate.** `/session-release` is not part of a goal run. Its tag, push,
  publish, deploy and announce steps each need their own authority, which this policy cannot give.
- **The test-author separation holds.** Acceptance tests are written by `test-author` before the
  implementers start, implementers never edit them, and a test that looks wrong is a `scope-change`
  stop, not a repair.
- **The policy and the instructions are out of reach.** The run never edits `.session-flow.json`,
  CLAUDE.md, AGENTS.md, the installed skills it runs from, hooks or host settings, and never writes
  records except through the runtime.

## The coordinator loop

Used by `/session-delegation` and `/session-next` when the policy is in goal mode.

1. Run `doctor` and `policy`. Stop on `invalid-policy`. Pick the items: the one the user named if the
   policy covers it, otherwise `select` candidates the policy covers, one item at a time.
2. For the item, resolve the set: every `accepted` task, plus the permitted prerequisite closure.
   Apply `/session-delegation` Step 1's stop table; each of its stops is a hard stop here.
3. Dispatch `test-author` once for the set, then run the waves: claim, dispatch, record each result
   as it returns, `render`. One actor per task, one mutating runtime call at a time.
4. Record the full-suite evidence entry, run `/session-post-implementation`, then `/session-verify`.
   On a failing verdict, run at most two repair attempts, each a re-claim, a fix and a re-run of the
   failing checks; a third failure is `verify-failed-after-repairs`.
5. Before each dispatch and each consequential effect, re-run `policy`: a changed revision, a scope
   that no longer covers the item, or spent capacity ends the run with the matching stop.
6. At the end of every turn, print the runtime status the goal is judged on (below).

The run ends when the goal's end state holds, a stop holds, or the turn bound is reached.

## The `/goal` condition (Claude Code)

Claude Code's `/goal` command keeps a session working until a condition holds: after each turn a
separate evaluator model reads the transcript and judges the condition met, not yet met, or
impossible. It does not run commands or read files, so the condition must be something the
coordinator's own printed output demonstrates. `/goal` does not change the permission mode; run it in
auto mode so turns do not wait on tool approvals. A turn that ends with a sub-agent or background
command still running is not evaluated until a later turn finishes with none running. These details
follow the Claude Code documentation at https://code.claude.com/docs/en/goal; check it for the current
behaviour.

Generate the condition from the records, after step 2 of the loop, and show it to the user in the
first turn. It has four parts:

- **One measurable end state**: the named tasks are all `done`, the item carries a passing full-suite
  evidence entry and the `/session-verify` verdict entries at fingerprint `<fingerprint>`.
- **A stated check**: the `policy --seq` and `show --seq` output printed at the end of the turn.
- **The constraints that matter**: no write outside the envelope, no acceptance test edited, no hard
  stop crossed.
- **A bound**: `or stop after <capacity.turns> turns`, and stop at any hard stop.

For example:

```text
/goal SEQ-042 tasks A1, A2 and A3 are all `done` and SEQ-042 carries a passing full-suite evidence
entry and /session-verify verdict entries at fingerprint sha256:4be1…, as shown by the output of
`session-flow.py policy --seq SEQ-042` and `session-flow.py show --seq SEQ-042` printed at the end of
the turn; no file outside src/feature/ and tests/feature/ is modified and no acceptance test is
edited; or stop when a hard stop is reported by name, or after 40 turns.
```

Keep the condition under the documented 4,000-character limit. A goal over several items names each
item's end state, or names the policy scope and requires `policy` to report every covered item
verified. When the run ends at a stop, say so plainly: the evaluator should judge the condition met
by the stop clause, not by the end state.

To watch a run, a project that opts into the generated HTML backlog view can re-render it after each
recorded result.

## Codex

A Codex session resolves the runtime as `runtime-integration.md` describes for Codex, reads the same
policy, and is bound by the same runtime checks, because they live in the runtime rather than in a
host. The policy, the allowed actions, the hard stops and the loop above apply unchanged.

Codex has no `/goal` command, so nothing outside the coordinator re-checks completion after each
turn. In its place the coordinator applies the end state and the bound itself: it writes the same
condition at the start of the run, runs the loop until the end state holds, a stop holds or the turn
bound is reached, and prints the `policy` and `show` output at each unit boundary and at the end so
the user can check the result against the condition. Whether a given Codex release offers its own
completion check, sub-agent dispatch or unattended approval mode is not verified here: where it
dispatches sub-agents, use them as delegation describes; where it does not, run the tasks one after
another under their own claims and actors. Check the host's own documentation before relying on any
of these.

## Two sessions on one work root

Two goal runs, or a goal run and a guided session, share one work root through the rules that
already hold: claims, the disjointness of live claims' `allowed_paths`, the single-writer root lock,
and a unique actor per task and session. A claim another actor holds is a `missing-authority` stop;
never take it over. Give each run its own policy scope where you can. The read-only `claims` command
lists live claims and the opt-in pre-commit hook guards commits; use them to see what another session
holds, without depending on the exact shape of their output.

## The final report

End every run with:

1. The stop or the goal reached, by name, and the smallest next action for the user.
2. Each item and task run, its recorded outcome, and the verify verdict with the matrix and the
   hypothesis list it used.
3. Every decision taken under the policy: the task sets resolved from item names, each widening and
   its paths, the post-implementation preset and its reason, each repair attempt, and each commit.
4. The capacity spent and remaining, from `policy`.
5. What still needs the user: acceptance, delivery, release actions, and anything a stop names.
