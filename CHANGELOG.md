# Changelog

## 3.6.3 (2026-12-23)

### Code economy audits cover every area of a batch

- `/code-economy-auditor` now names the separate jobs in each file before it experiments, such
  as a declaration, a read, a transformation or a write, and records a decision for each one.
  Before a checkpoint it compares that plan with the code no experiment touched.
- The helper has two new commands. `plan` records the areas of a path and `decide` records a
  decision for one area, for one path or for several that share a policy. `checkpoint` refuses
  a path with no planned area or with an undecided one, and saves nothing. `resume` lists
  `unplanned` paths and `outstanding` areas. `finish` checks them again before it writes a patch.
- A changed file needs an area recorded as `changed`, with its comparison and the check that
  could disprove it. A no-change audit can still finish, and a simple file needs only one area.
  An area found later can be added until `finish` and stays outstanding until it is decided.
- Before, any evidence text marked a whole batch of files as reviewed. An audit could finish
  after trying variants of a single query and leave the rest of the files unexamined.
- Limits: the helper checks that each area has a decision and never judges whether the decision
  is right. An audit directory saved by 3.6.0 to 3.6.2 has no area plan and cannot be resumed.
  Start a fresh audit and keep the old directory as evidence.

## 3.6.2 (2026-12-21)

### Goal mode only for covered items

- `policy --seq <item>` now reports `"autonomy": "goal"` only when a goal policy applies to that
  item: the item's own acceptance policy, or a repository policy whose `scope.seq` covers it. An
  item the repository policy does not cover reports `"autonomy": "guided"` and `"source": "none"`,
  and `goal` and `covers` still show the repository policy, with `covers.covered` `false`.
- Before, such an item reported `"autonomy": "goal"` with `covers.covered` `false` further down, so
  a skill that read only `autonomy` would have run an uncovered item in goal mode. The runtime's
  own checks on `claim` and on widening already treated these items as guided and are unchanged.
- `policy` without `--seq` reports what it did before.

## 3.6.1 (2026-12-21)

### Goal mode per work item

- You can now set goal mode for one work item, when you accept it, instead of only for the
  whole repository. `accept` takes an optional `continuation`: the actions the run may take,
  its capacity (tasks and turns) and the paths it may touch. The runtime validates it with the
  same rules as the repository policy and refuses a malformed one before writing anything.
- The setting is stored inside the acceptance, so it ends with it: a scope change, a deferral or a
  cancellation drops it, and accepting again without `continuation` turns goal mode off. For that
  item it wins over the repository policy; every other item stays as it was. Each acceptance
  counts its own capacity.
- `policy --seq <item>` reports whether goal mode comes from the item, the repository or neither
  (`source`), and the four skills that read goal mode now check that command instead of the
  repository file. `/session-research-design` offers goal mode when it asks for acceptance.
- Before, goal mode could only be set by editing `.session-flow.json`, for every item at once.
  The repository policy still works, and guided mode, the default, is unchanged.
- Limits: `doctor` still checks the repository policy only, so find an item's setting with
  `policy --seq`. The item's `continuation` cannot name `autonomy`, `authority` or `scope.seq`:
  the acceptance is its authority and the item is its scope.

## 3.6.0 (2026-12-21)

### Code economy

- `/code-economy-auditor` investigates files, directories, components or questions that cross
  component boundaries. It needs no work item. It inventories the whole scope, prioritizes
  batches and verifies each one in isolation. You can resume from the private audit directory.
- A dated Markdown report compares the original with competing implementations. It shows
  before and after code, measures repeated work as well as code size, and explains which
  alternatives failed and why. Verified changes come in a separate patch. The checkout
  stays untouched, including uncommitted changes.
- On supported Git checkouts the bundled Python helper records the baseline and batch
  evidence, checks that the inputs are current and replays the combined patch on a fresh
  copy. The auditor runs the tests and judges which changes preserve behavior.

### Simplify

- Simplify remains an opt-in add-on. Each pass considers how to implement the same behavior
  from scratch within the task's changes. It runs focused checks before and after edits and
  reports net changes and opportunities for a wider audit. Delegation now runs a selected
  pass before recording the task result.
- Previously an installed marketplace simplifier took precedence. The bundled
  `session-flow:code-simplifier` now runs by default unless you explicitly select another
  agent. Hosts without qualified dispatch can use a general agent with the packaged
  instructions, including in standalone skills-only installs. The report names the agent used.

## 3.5.0 (2026-12-20)

### Goal mode

- The `continuation` policy in `.session-flow.json` takes `"autonomy": "goal"`, so a strong
  coordinator can carry accepted work to a verified result without coming back to you between
  steps. It dispatches each wave as soon as its prerequisites are done, records the results, runs
  post-implementation and verification without their confirmation questions, repairs a failing
  verification up to twice, and takes the next item the policy allows. Before, every task set,
  every widening of `allowed_paths` and every verification matrix waited for you. With the
  setting absent or `"guided"`, every skill behaves as before.
- A goal policy names the items the run may take, a capacity in items, tasks and turns, and a path
  envelope. Inside the envelope a task's `allowed_paths` may be widened with the policy recorded
  as provenance, where guided mode needs your approval quoted in your words.
- The runtime validates the policy and enforces part of it. The new read-only `policy` command
  and `doctor` report it. A malformed policy is refused as the new error `invalid-policy`: an
  unknown mode, a missing scope, capacity or envelope, a token budget (the runtime cannot observe
  tokens), a delivery action such as `push` or `accept`, or an envelope that escapes the project,
  names the whole project, or covers `.git`, `.github`, `.claude`, `.codex`,
  `.session-flow.json`, `CLAUDE.md`, `AGENTS.md`, the work root or the sequence view.
- For records the policy covers, a `claim` is refused as `missing-authority` when a path it names,
  or a path in the record's own `allowed_paths`, lies outside the envelope, and when the capacity
  is spent. A `revise` or `transition` that cites the policy to widen `allowed_paths` is refused
  outside the envelope. A widening that quotes your approval is still recorded, but it does not
  admit the claim: only the envelope does, and only you edit it. Under a scope of every accepted
  item, a claim on an item whose acceptance no longer names its scope, or on one of its tasks, is
  refused as the `scope-change` stop.
- Acceptance, every push, deployment, release actions and live data writes stay with you. The run
  ends at a named hard stop with the smallest next action, and the policy is never accepted as
  the authority for an acceptance, a same-meaning decision or a claim takeover. A goal run also
  never brings back deferred or cancelled work and never defers or cancels accepted work.
- In Claude Code the coordinator writes a `/goal` condition from the records. In Codex it applies
  the same end state and turn bound itself; the Codex section could not be checked against
  OpenAI's documentation and says so.
- Everything a goal run does differently is in the new `references/goal-mode.md`. Four skills
  (`/session-delegation`, `/session-next`, `/session-verify`, `/session-post-implementation`)
  carry one identical line that points to it.

Four limits are stated in the reference. Under a scope that names its items, records of other
items keep guided behaviour, so a second session on the same work root is not bound by the run.
The runtime cannot count turns. An actor is self-declared, so the rule about quoting only
approvals you gave is an instruction to the coordinator, not a runtime check. And a claim is
checked before the work root is locked, so two claims sent at the same moment can both pass a
capacity that had room for one.

### Backlog board

- `render --html` writes a read-only HTML backlog board, `board.html` beside the generated
  sequence. It is one self-contained page that opens from disk with no build step and no network
  access, under a strict Content-Security-Policy. It has a board with a column per lifecycle
  state and a Parked section, a list you can filter and sort by state, priority, kind, origin and
  last change, search on `/`, and light and dark themes. Before, the backlog could be read only
  as the text `SEQUENCE.md` or the `/session-status` report.
- Selecting an item shows its scope and intent, links to `intent.md`, `spec.md` and `plan.md`,
  its tasks with their prerequisites and allowed paths, the current claim, results, evidence
  marked current or stale against the accepted scope, and the delivery receipt.
- In place of editing, the board offers the next command to run, such as
  `/session-delegation SEQ-042 A1 A2` or `/session-verify SEQ-042`, ready to copy. Records still
  change only through the runtime.
- Set `paths.board` in `.session-flow.json` to have every write refresh the board, and turn on
  Live in the page to watch a run as results are recorded. The runtime never commits the board;
  add it to `.gitignore`.

### Workspace awareness

- Task records can carry a structured `assignment`: the claim actor, source repository, target
  branch, absolute checkout, branch, base SHA, runtime project root, physical work root and
  namespace, written through `revise` and validated there. Before, these details were a free-text
  note in the record body that no check could read. A replaced assignment is kept in
  `assignment_history`. Records with only the old note stay valid, and `doctor` lists them as
  unstructured, beside any assignment it would refuse.
- The new read-only `integrated` command checks whether a task's tested commit landed in the
  target branch, including after a squash, a cherry-pick or a rebase, where ancestry gives the
  wrong answer. It
  tries same-commit, ancestor, no-added-changes, trees-match, merge-adds-nothing and
  squash-patch-id in turn, and names the check that matched, the target SHA it observed and any
  check it skipped. It takes explicit values or a task identity, and never fetches or modifies
  the repository. Before, the integrator judged this by eye.
- The new read-only `workspaces` command lists the worktrees of every assigned repository with
  their holder, branch, HEAD, dirty state, ahead and behind counts, and whether HEAD still matches
  the recorded result. It flags unassigned worktrees, assignments without a worktree, a HEAD that
  moved after the result, and workspaces ready to retire.
- The new `retire` command reports, as a dry run, whether a source workspace may be retired: one
  verdict each for integrated, unchanged, clean, not protected, no live claim and recorded
  mapping, and the exact commands an authorised holder would run. Branch deletion is reported as
  a compare-and-swap `git update-ref -d`, so a branch that moved after the check is kept. The
  runtime never removes anything, and a payload that asks it to is refused. A task named together
  with another workspace's `checkout` is refused too, and a target branch with a slash in its
  name, such as `release/1.0`, is protected like any other. Before, no procedure
  checked these conditions, and a plain `git worktree remove` with `git branch -D` could delete
  work added after the handoff.
- The new read-only `claims` command lists the live claims and checks a list of paths against
  other actors' claims, with the same overlap rule as `claim`. A sample Git pre-commit hook,
  `scripts/session_flow/pre_commit_claims.py`, uses it to warn about a commit that touches another
  actor's claimed paths, or to block it if you opt in. It is never installed automatically, reads
  the committing actor from `SESSION_FLOW_ACTOR`, and covers only commits from a checkout that
  has the hook. It also works where the project is a subdirectory of the Git repository. Before,
  nothing noticed a session writing a file another actor held.

On Git older than 2.38 `integrated` skips the merge-tree check and can answer `not-integrated`
for a merge that only that check would recognise; the skipped check is listed. A rebased branch of
several commits followed by a conflicting edit on the target also answers `not-integrated`. A
failed result's revision is still checked by `integrated` and `workspaces`; `retire` ignores it.
Past a 500-commit walk the squash check answers unknown, not false. The record format stays at 1:
a 3.4.0 runtime reads a record that carries an `assignment` but does not validate the field, so
update every installation before relying on it.

### Fixes

- Cancelling or deferring a captured work item no longer needs a claim. Before, `transition`
  refused it with `missing-authority`, and the only route was to accept, claim and then cancel,
  which recorded an acceptance for a scope that had just been rejected. A payload that names its
  `actor` now moves a captured item to `deferred` or `cancelled` directly.
- A move to `deferred` or `cancelled` releases the record's claim, so `show` no longer reports a
  holder on retired work and its paths are no longer fenced. With no claim left to hold it, a
  parked record now moves on for any payload that names its `actor`, where 3.4.0 asked for the
  claim holder.
- Parked work does not come back on the acceptance it had. A move out of `deferred` or
  `cancelled` by `transition` or `revise` drops the stored acceptance, so the record takes no
  claim until `accept` binds its scope again; `accept` moves a deferred record to `accepted`
  directly. Before, the old acceptance stayed in force, which the contract ruled out.
- A new test reads the transition table from the work-item contract and checks every pair
  against the runtime: which moves are legal, who may make them, and where a claim is released.
  The runtime does not check that a reason was recorded where the table asks for one, and the
  contract now says so.
- A claim over `.` covers the whole tree and overlaps every other claim. Before, it overlapped
  nothing, so it fenced no path.
- `capture`, `revise` and `transition` treat `scope` and `body` by one rule: a missing or null
  value means not sent, text is used, and anything else is refused as `invalid-request` naming
  the field. Before, `capture` and `transition` answered `internal` for a `body` or `scope` that
  is not text, and `revise` ignored the value and answered ok. A caller that relied on `revise`
  ignoring such a value now gets a refusal. A `transition` refuses the value before it reserves
  an identity.
- `import` refuses a payload that is not an object and a `source` that is not a path, and
  `capture` refuses a `provenance` that is not an object, each as `invalid-request`. Before, each
  answered `internal`.
- `render` and `select` no longer answer `internal` for the whole work root when one hand-edited
  record has a `title` that is not text or a `links` that is not a list. A `title`,
  `annotations`, `links`, `notes` or `priority` of the wrong type now takes the default of a
  missing field. Before, a numeric `priority` was printed as it stood and a text `annotations`
  was split into one annotation per character.
- A hand-edited `corrections` that is not a list is kept whole as one entry when `revise` or
  `transition` appends to it; `scope_checks` and `evidence` follow the same rule. Before, a text
  value was split into characters and an object was reduced to its keys. A registry document
  that is not an object reads as unregistered, and a journaled result that is not an object
  replays as empty.

An accepted item that nobody has started can still be deferred or cancelled only by claiming it
first. The contract's table and its prose disagree on that case, so the behaviour is unchanged.

### Performance

- Read-only commands start faster. `select` no longer loads the write path, and `schema` no
  longer loads the record store to describe a payload. On a 200-item work root `select` takes
  about 69 ms where it took 86, and `schema` 44 ms where it took 54. Without compiled bytecode,
  which is how an installed plugin runs, the times are about 96 ms against 140 and 56 ms against
  91. `render` and the mutating commands are 3 to 10 ms faster.
- A `claim` checks other live claims faster: the scan resolved the claimed record's own path once
  for every record in the work root, and now resolves it once.

A record cache, fewer Git calls per commit and bytecode compiled at install were measured and
left out. A mutation already reads each record once, the Git calls cost at most 6 ms, and
installs ship no `__pycache__` by design.

### Instructions

- `/session-post-implementation` no longer suggests finding an installed plugin by searching the
  filesystem, which the runtime reference forbids, and its failing-test step no longer reads as
  permission to edit an acceptance test.
- `/session-delegation` resolves the simplifier agent the way post-implementation does, and the
  workflow overview's description of delegation's pause matches the skill.
- Two read-everything-first steps are gone, and `/session-next` no longer asks for a test that
  only restates a small, reversible change an existing test already covers.
- Capitalised emphasis in five agents and skills is written in plain case.

Skill descriptions and the longer duplicated passages were left as they are: nothing here can
show that triggering and behaviour stay the same after a trim.

### For contributors

- The runtime is type-checked. `pyrightconfig.json` checks `scripts/` with pyright at `strict`
  and `tests/` and `dev/` at `basic`, against Python 3.9, so nothing newer than the supported
  floor can reach code that runs. `CONTRIBUTING.md` has the command. pyright is a development
  tool only: installing or running session-flow never needs it, and `tests/test_typecheck.py`
  runs it when it is on `PATH` and skips otherwise.
- The shapes that cross module boundaries have names in `session_flow/_types.py`. The type
  checker reads them; the runtime never loads the module.
- A new test measures every skill, agent and command, and the descriptions that load in every
  session, in bytes and estimated tokens, and fails when one grows past a ceiling about a quarter
  above today's size. `python3 tests/test_token_baseline.py --report` prints the table.
- `dev/skill_usage_report.py` sums billed input, cache and output usage per session-flow skill
  invocation from local Claude Code transcripts. It is not installed with the plugin.
- Three test modules failed to import on Python 3.9, so their 75 tests never ran on the supported
  floor. They import now.

## 3.4.0 (2026-12-07)

### Changes

- A namespace can bind an identity registry, so that two clones or parallel sessions that have not
  seen each other's commits get different `SEQ-NNN` identities. `bind-namespace` with
  `{"allocation": {"remote": "origin", "ref": "refs/heads/session-flow/ids"}}` creates one ref on
  the remote and records the binding in `namespace.json`. Each reservation then appends a commit to
  that ref and pushes it without force, so the remote accepts one of two competing reservations and
  the other reads again and retries. An optional `floor` starts the registry above identities the
  binding clone cannot see. The registry is opt-in because a reservation pushes to the remote. A
  branch cut before the binding was merged follows the binding on the remote's default branch.
- A `transition` that creates several records reserves all of their identities in one step, after
  its changes to stored records have been checked. A refused change in the same operation no longer
  costs an identity.
- A reservation in a bound namespace fails with the new error `allocation-unavailable` when the
  remote does not answer, refuses the push, pushes to another URL than it fetches from, or no longer
  holds the registry ref. No identity is taken and nothing is written. There is no offline override.
- Every reservation, bound or not, also counts the item directories on all local and
  remote-tracking refs as taken, without network access. An item on a fetched branch is no longer
  allocated a second time before it merges.
- `doctor` reports `storage.allocation`, and names local allocation beside a configured remote as
  a limitation. A `transition` that reserves through a registry lists the registry commit under
  `allocation` in its result.

Before this release the allocator read only the checked-out records and the local tombstone index,
so parallel sessions allocated the same identity. A runtime older than 3.4.0 ignores the binding:
update every installation before relying on the registry. Identities that already collide are not
changed, and the runtime has no renumber command.

## 3.3.0 (2026-12-03)

### Changes

- The generated sequence ends with a `## Parked` section that lists deferred items with their
  `[DEFERRED]` marker and notes. Before, `render` dropped them, so parked work was visible only
  through `show` or a separate backlog file. Done and cancelled items still leave the view, and
  the section appears only when a deferred item exists. Import and its round-trip check are
  unchanged, because the parser already reads `[DEFERRED]` lines.

## 3.2.0 (2026-10-24)

### Changes

- Task sessions resolve one physical runtime work root and use isolated source workspaces,
  distinct actors and exact-commit handoffs. Delegation pins independent acceptance tests and
  verifies that they inspect the assigned source checkout.
- Integration and release use one bounded integration owner per repository. The procedure
  checks publishable ancestry and applicable evidence, preserves other sessions' unfinished
  work, revalidates after remote advancement and builds from a recorded canonical revision.
- State-layout guidance separates runtime history and generated views from clean integration.
  Routine state backup requires its own repository; enclosing application history follows the
  integration path. Migration preserves namespace, history, pinned references and hosted access.
- Twelve disposable Git/runtime fixtures cover context, ownership races, preservation, stale
  evidence, remote advancement and backup limits. Thirteen independent acceptance checks and a
  manual plan cover the workflow contract. Required evidence reports ship with the test inputs.

These are instructions for cooperating sessions, not new runtime Git enforcement. Live recovery,
branch-protection validation and release-cycle adoption in external repositories remain separate
work; this plugin release does not establish those outcomes.

## 3.1.0 (2026-10-23)

### Changes

- `/session-verify` has no modes, assesses first by mapping existing applicable evidence to each
  accepted criterion, and reuses applicable results: it runs only the checks that are missing,
  failing or stale. An evidence entry can carry `reused_from`, and a passing full-suite result is
  reused instead of rerun when it still applies to the current fingerprint and the tested paths are
  clean. An explicit request for exhaustive verification still runs everything.
  `/session-delegation` records its suite run as an evidence entry so verify can reuse it.
- The known-failure baseline is one project file, `{paths.testing}/known-failures.md`, a table of
  test id, reason, owner and review date. `/session-verify` compares failing tests with it: a
  failure not listed is a `fail` entry, a listed test that now passes is reported for removal, and
  the evidence entry cites the file as `baseline`. A baseline is never recorded as `waived`.
- `/session-post-implementation` no longer simplifies by default. Simplify is an add-on in every
  preset, and the add-on question is asked for every preset. The checkpoint commit message is now
  `fix: address review feedback`.
- The reviewer's `Note` severity is removed from `code-reviewer`, and the verdict counts only
  critical and warning findings. `/session-post-implementation` asks the reviewer to report only
  findings that affect correctness or the accepted requirements.
- The sequence marks an `accepted` or `active` item whose acceptance no longer names the current
  scope fingerprint with ` (acceptance stale)` after the title. The task view shows the same state
  as `accepted (stale)` or `active (stale)`. The marker is not a trailing token.
- The `paths.runbook` key in the project config is optional. It points at the file that says how
  the project commits, pushes and deploys. `/session-next` has a section for when the user asks to
  commit, push or deploy: it finds the runbook, commits only the item's paths, checks the hooks,
  pushes, checks the deployed revision and its health, and records a receipt of the revision,
  target and health result. An item that stores a `delivery` requirement keeps it in
  `delivery.receipt`, with the stored keys resent unchanged. An item with no `delivery`
  requirement gets a `Delivery receipt` evidence entry instead, so its acceptance stays current.
- `/session-delegation` and `/session-next` state the widening sequence for `allowed_paths`: with
  the user's approval quoted as provenance, `revise` changes the list and the same actor re-claims
  with the full new list. Each task has its own actor, `agent:<task ID>`, and no two mutating
  calls for the same record run at once. Mutating calls for different records also run one at a
  time, because the runtime refuses a second writer on the work root with `root-busy`.
- `/session-task-planning` searches for the tests, schema baselines and docs that reference each
  changed symbol and lists the ones a task edits in its `allowed_paths`. A file shared by every
  item stays out of every task's `allowed_paths`.

## 3.0.0 (2026-10-22)

### Breaking changes

- A decision `scope` in `accept` payloads, and in the `same_meaning`, `preparation` and
  `takeover_claim` decisions, must be a list of strings. A plain string is refused, and the error
  shows the list form.
- `capture`, `accept`, `revise`, `transition`, `claim` and `record-result` refuse unknown top-level
  payload keys, and the error lists the valid keys for that command.
- The completion gate now also requires at least one evidence entry that applies to the current
  fingerprint, refuses a latest `fail` entry for any criterion, and requires acceptance that still
  applies. An applicable entry's `result` must be `pass`, `fail`, `waived` or `unverified`; a
  missing or other value is refused. Waived and unverified entries still count as recorded evidence.
- `accept`, `revise` and `capture` now take the work-root lock and commit their own paths. A caller
  that holds the lock elsewhere gets `root-busy` where it used to succeed. `render` and
  `bind-namespace` also take the lock, and `render` does not commit.
- `claim` now starts work: a successful claim on an `accepted` item or task also moves it to
  `active`. A `transition` to `active` sent after claiming is now redundant: it succeeds and changes
  nothing.
- `record-result` on a task can close or block it. A `passed` result adds an evidence entry and
  moves the task to `done` when the completion gate passes, and a `blocked` result moves it to
  `blocked`. When the gate refuses, the task stays `active` and the response has
  `result.not_closed`. On an item, `record-result` still never changes the lifecycle.
- `record-result` on a task settles only when the task is `active`. On a task in any other state,
  such as `blocked` or `done`, the result is recorded without an evidence entry and without a
  lifecycle move, and a `passed` result returns `not_closed` saying so. To resume a blocked task,
  the claim holder sends a `transition` to `active` and records the result again.
- `result.evidence` is optional. On a `passed` result for an `active` task, `criteria` must be a
  non-empty string when evidence is present, or the call is refused and nothing is recorded. Other
  outcomes and non-active tasks store `result.evidence` as sent. The built evidence entry carries
  `source: "record-result"`, the claiming `actor` and `recorded_at`, which marks it as the claiming
  agent's own report. Leaving `evidence` out closes the task only when an applicable evidence entry is
  already recorded on it; otherwise the result is recorded and the task stays `active`.
- `record-result` decides task versus item by the record's path. New records created by `capture`
  or `transition` get `task` only from the path (a `task` in the supplied metadata is dropped), and
  `revise` and `transition` patches can no longer set or change a record's `task` or `seq`.
- `claim`, `result` and `corrections` are written only by their own commands (`claim`,
  `record-result` and the `correction` key). A `revise` metadata edit or a `transition` change to an
  existing record that differs from the stored value is refused as `invalid-request`, naming the
  command to use. A value equal to the stored one is accepted, so a payload built from `show`'s
  `metadata` still works.
- `evidence` is append-only in `revise` and `transition`: the stored entries must come first,
  unchanged and in order. Removing, editing or reordering one, or sending `null`, is refused as
  `invalid-request`. `session-verify` still records evidence with `revise`. A new record from
  `capture` or `transition` drops `claim`, `result`, `evidence` and `corrections`.
- `format`, `namespace`, `seq`, `task`, `revision`, `acceptance` and `scope_checks` refuse a change
  in a `revise` edit or a `transition` change to an existing record instead of dropping it. The
  identity fields (`format`, `namespace`, `seq`, `task`) answer `invalid-identity` and the rest
  `invalid-request`. A `transition` change can no longer write `acceptance` into a record.
- `claim` is refused as `missing-authority` when the record's acceptance does not name its current
  scope fingerprint, which includes a `captured` record. Accept the record, or record a same-meaning
  decision, first.
- Every argument error, such as a stray positional word, an unknown option or a missing command, now
  answers with one JSON object on stdout (`ok: false`, `error.code` `invalid-request`) and exits with
  code 2. `--help` and `-h` still print the usage text and exit 0.
- A `transition` change with `new: true` now handles metadata like `capture`: the lifecycle is always
  `captured`, and `claim`, `result`, `evidence`, `corrections`, `acceptance`, `scope_checks` and a
  delivery receipt are dropped. A new record can no longer be written with another lifecycle, such
  as `done`.
- A move to `done` through `revise` or `transition` is judged by the completion gate on the record as
  it would be written, with its new scope, delivery and evidence, not on the stored record. A `revise`
  that changes the scope and sets `done` in one payload is refused.
- `claim` is refused as `missing-authority` unless the record is `accepted`, `active` or `blocked`.
  `captured`, `deferred`, `cancelled` and `done` records are refused before any write, so a stored
  result on a closed task is never cleared.
- An evidence entry appended through `revise` or `transition` may not carry
  `source: "record-result"`. The marker is reserved for entries `record-result` builds, and a patch
  that carries it is refused as `invalid-request`.

### Changes

- `session-flow.py schema <command>` prints the required fields, the optional fields and an
  example payload for `capture`, `accept`, `revise`, `transition`, `claim` and `record-result`.
  Skills point to it instead of repeating payload shapes, and `session-delegation` and
  `session-next` keep one example each and close a task with `claim` then `record-result`. The
  `record-result` example includes evidence and the `capture` example includes task metadata.
- `show` also returns the record `body`, the current `fingerprint`, the `acceptance` status and the
  per-entry `evidence` status.
- `transition`, `claim` and `record-result` generate an operation id (`op-<uuid4>`) when the payload
  has none, and return it under `operation`. Re-sending the same payload with that id replays the
  earlier result; a retry without it is a new operation. A caller that may need to retry after an
  interruption should send its own `operation` id in the first call, because the generated id is
  lost when the call does not return. `import` still requires an id.
- Every operation commits only the records it wrote and the views it changed, with
  `git commit -- <paths>` and literal pathspecs. Another session's staged or unstaged changes in
  the work root are left alone. Paths that Git does not track and a `.gitignore` rule ignores are
  left out of the commit. A file changed between the write and the commit stops the commit, and the
  result names it under `changed`. A failed commit returns `committed: false` with `reason`, `paths`
  and a `command` that commits exactly those paths; the records stay written. Do not run `command`
  without review when the result has a `changed` key, because it commits the files as they are now.
  A held `index.lock` is retried three times first.
- `capture`, `revise` and `accept` accept `coordinator` and `takeover` like the other locked
  commands, and payload keys are validated before the lock is taken.
- Operations re-render the sequence and only the task views of the items they touched, and skip
  views whose text is unchanged. `render` still re-renders every view, now serialized under the
  root lock, so `/session-task-planning` no longer asks for it after `capture`, `revise` or
  `accept`.
- `doctor` reports `storage.commit_readiness`: whether the work root is versioned, its Git
  directory and whether that is writable, the hooks path, and hook files that are not executable.
  Git skips such a hook and the commit succeeds, so the checks it was meant to run silently do not.
- `references/runtime-integration.md` states the supported setup, several sessions on one machine
  sharing one work root, and lists several machines, network-synchronized work roots and records
  edited outside the runtime as unsupported.
- `expect_revision` is the one revision key. The records layer still accepts `expected_revision` as
  a deprecated alias for one release, and refuses a payload that carries both with different
  values. `claim` and `record-result` accept only `expect_revision`.
- The latest evidence entry per criterion decides. Older entries stay in the record as history and
  no longer block completion. `metadata.evidence` replaces the whole list on `revise`, so send the
  existing entries followed by the new one.
- Claiming a record clears its old result in the same change, so the new claim reserves its paths
  again. The old result stays in the operation journal.
- Task planning no longer offers line-range boundaries such as `file:100-200`, because the runtime
  compares whole paths.
- `/session-post-implementation` allows one review plus at most two fix-and-re-review rounds per
  work unit, and records open findings as blockers at the cap instead of shipping them.
- `/session-next` records acceptance for a direct user instruction to implement a captured item.
- `/session-delegation` states that a dependent unblocks only when its prerequisite is `done`, and
  gives the close-out order.

## 2.0.3 (2026-10-15)

### Fixed

- `render` omits deferred and cancelled items from `SEQUENCE.md`, along with their comment
  lines, so the backlog lists only open work. Their records, task views and identities remain
  intact. Import still accepts legacy `[DEFERRED]` rows and verifies every imported entry.

## 2.0.2 (2026-10-13)

### Changed

- `render` leaves done items out of `SEQUENCE.md`, so the backlog lists only unfinished and
  retired work instead of growing with every closed item. Done items keep their records, task
  views and identities; read their lifecycle with `show`. Import still reads `[x]` in a pre-import
  sequence, and its round-trip check still compares every entry.
- `/session-repair` reconcile counts a done item still listed as drift, and no longer counts a done
  item without a row.

## 2.0.1 (2026-09-08)

### Fixed

- `/session-repair` can survey a legacy backlog without a work root or namespace. Approved migration
  now includes Git and namespace setup before the existing import transaction, with separate commits.
  Ignored work roots retain their ignore rules and use local Git history without creating a remote.
- Import rejects a conflicting namespace, a source that is also the generated output, and changes
  to a supplied approved survey fingerprint. Missing namespaces beside existing state require recovery.
- Added migration coverage starting without a namespace; the previous legacy fixture already had one.

## 2.0.0 (2026-09-08)

Work items, their state, and the sequence are now owned by a local runtime instead of by
hand-edited Markdown. That breaks every existing installation: the plugin needs a Python
interpreter, the configuration keys change, and `SEQUENCE.md` stops being a file you edit.
`/session-repair` is the only supported way from an existing repository into the new layout.
Run it before anything else.

### Breaking

- **Python 3.9+ is a hard prerequisite.** Every record read or written goes through
  `scripts/session-flow.py`; there is no hand-editing path beside it and no legacy mode to fall
  back to. Without an interpreter the plugin does not run — `doctor` fails with an install
  instruction rather than a traceback. Machines without Python, chiefly native Windows outside
  WSL, cannot run this release.
- **`paths.work` is new.** `.session-flow.json` gains a work root, `_devdocs/work/` by default.
  One work item is one directory under it, holding `intent.md` and, when the work warrants them,
  `spec.md`, `plan.md`, and `tasks/`. `namespace.json` at the root carries the namespace identity
  and its repository bindings, so several repositories can share one root.
- **`paths.sequence` moves to `_devdocs/SEQUENCE.md`.** It used to live inside `_devdocs/todo/`,
  which is now an archive; leaving the live sequence there would misdescribe both.
- **`SEQUENCE.md` is generated output.** It is rendered from the work items and must not be
  hand-edited. An edit changes no record and the next render drops it. `/session-repair` in
  reconcile mode reports a hand-edited sequence as drift instead of silently overwriting it.
- **The legacy execution path is removed, not deprecated.** There is no dual-format mutation
  path, no mixed-version negotiation, and no rollback to the old layout. The plugin had no
  active installed users to preserve one for.
- **`_devdocs/todo/` is a pre-import archive.** Historical phase and task files keep their names
  and stay where they are; import links them where they lie rather than moving, renaming, or
  renumbering them. Nothing new is written there, and `/session-init` no longer creates the
  directory.

### Upgrading

`/session-repair` is the only supported path from an existing repository into the work-root
contract, and it is the sixteenth skill in the package. It runs five stages in order: survey
read-only, refuse unsafe ground, plan, apply, verify.

Planning is the default. The plan prints the per-item transformation — which SEQ becomes which
directory, which files are linked, which IDs become tombstones, which annotations carry across —
and writes nothing. Applying takes explicit confirmation. Repair refuses to write at all when the
work root is not a Git repository, when the project tree or work root has uncommitted changes,
when a prior operation sits unapplied in the journal, when another coordinator holds the lock, or
when the survey found a shape it cannot classify. Each refusal names the condition and the
command that clears it. There is no `--force`.

Apply is one journalled operation under the root lock, ending in a single commit. Every SEQ ever
seen is retired in `tombstones`, including identities surviving only in an archived file, so no
ID is ever reused against a live scribe mirror. The ` ⇄ <url>` annotations and `[auto]` markers
carry across verbatim. Nothing is deleted, nothing external is created, and nothing becomes done
that was not already done. The run then re-derives the sequence from the stored records and
compares it entry by entry against the original; any mismatch fails the run and leaves a commit
to revert. Success is never declared from an exit code. A second run is a no-op, and an
interrupted run resumes from the journal.

The same skill's second entry condition is reconciliation: a current layout that has drifted — a
hand-edited sequence, an item with no row or a row with no item, an unapplied operation, a stale
claim, a missing tombstone. It repairs only what is unambiguous and escalates anything needing
judgement with both versions shown. Migration happens once; drift recurs, which is why this is a
skill and not a one-off script.

### Added

- **A local transition runtime.** `scripts/session-flow.py` and the `session_flow` package
  provide `doctor`, `show`, `capture`, `revise`, `accept`, `select`, `claim`, `record-result`,
  `transition`, `render`, `import`, `reconcile`, and `backup`/`restore`. Identity is immutable,
  scope is bound by a normalized fingerprint with an explicit same-meaning decision for
  reflows, the root lock is an exclusive directory creation, IDs are reserved against tombstones,
  and every mutation is a journalled prepared operation with idempotent retry and atomic replace
  writes. Reconciliation finishes a known partial application and stops on unexplained divergence
  rather than overwriting it. History is Git's: an applied transition ends in a commit, restore is
  a checkout, backup is a push. `doctor` reports an integer protocol version, which is what the
  companion plugins check rather than the release number.
- **Bounded dispatch and truthful completion.** `/session-next` selects, claims, and works one
  bounded unit; `/session-delegation` dispatches exactly the named task IDs plus their permitted
  prerequisite closure and stops before dispatch on a missing or ambiguous ID, an unknown
  prerequisite, a cycle, an overlapping write scope, a stale claim, or changed accepted scope.
  `/session-verify` targets the accepted scope by fingerprint and work-root commit. A parent whose
  tasks all pass but whose required delivery is unmerged is not reported as complete, and stale
  evidence or an unknown outcome does not authorize completion. Most of those refusals are the
  runtime's rather than the skills': `claim` refuses an unknown, cyclic, or unfinished prerequisite
  and a write scope overlapping another actor's live claim, and `done` is refused while evidence is
  inapplicable, a required delivery has no receipt, or a task is still open. A claim on an identity
  with no record is refused too. An ambiguous ID, a stale claim, and changed accepted scope stay
  skill-level judgements. See **Where enforcement lives** below for the boundary.
- **The work-root versioning question.** `/session-init` asks once whether the work root is
  tracked in the repository or gets its own private repository, and acts on the answer, including
  running the private-repository setup. The answer decides a capability and not only privacy: a
  hosted ops job can read only committed files, so ignoring the work root keeps execution local.
  Declining every option is allowed; `doctor` then reports the unversioned root as a limitation.
- **A test suite.** `python3 -B -m unittest discover -s tests -v` covers the records, store,
  views, dispatch scope, installation, repair, scenario, continuation, and release-metadata
  checks. The project had
  no test command before this release. It does not exercise host invocation.

### Continuation

Continuation over several units is off unless something outside the run authorizes it: an
invocation naming the further units, or a `continuation` policy in `.session-flow.json` naming
authority, capacity, scope, and stop conditions. A block missing a key, or naming a stop
condition the skill does not define, authorizes nothing. Authority is re-resolved before every
dispatch. A unit already claimed finishes and records its result even when the policy is
withdrawn mid-run — revocation blocks the next dispatch, it does not erase an effect that already
happened. Six named stops say why a run ended. A bounded request from ops is a candidate, not an
assignment: with no standing policy covering that identity it starts nothing.

That limit is prose-enforced, not code-enforced. The capacity and stop-condition checks live in
`skills/session-next/SKILL.md` prose, and `tests/test_continuation.py` verifies that the text says
the right thing and that a runner following it stops where the scenario expects. Nothing in the
runtime blocks an agent that reads the instruction and keeps going anyway.

### Where enforcement lives

Continuation is not the only thing enforced in prose, and a pre-release hand-check found the
boundary wider than the design text implied. Most of it has since been moved into the runtime. Read
this before relying on any guarantee in the two sections above.

**The runtime enforces record integrity.** Identity allocation against the tombstone index, the
exclusive root lock, expected-revision checks, atomic writes, the prepared-operation journal and
its idempotent replay, scope fingerprints, and the round-trip comparison in `import` are all real,
tested, and hold against a caller that ignores every instruction.

**The runtime also enforces work governance, on the records it mutates.** These refusals happen
before any write, and hold against a caller driving `scripts/session-flow.py` directly:

- A lifecycle change outside the legal transition table is refused, on every planned change and not
  only on `revise` and `accept`. Reopening still needs its recorded correction.
- A lifecycle change from an actor that does not hold the record's claim is refused, and an
  unclaimed record cannot change lifecycle at all. `captured → accepted`, which precedes any claim,
  is the one exemption.
- `done` is refused while an evidence entry belongs to a fingerprint the record no longer carries,
  while a required delivery has no receipt, or while the item owns a task that is neither `done` nor
  `cancelled`. Each refusal names the clause and what would satisfy it.
- `claim` is refused when the record's `depends_on` names an identity with no record, closes on
  itself in a cycle, or names work that is not `done` — over the whole transitive closure, not the
  direct entries, bounded at 64 records deep. Only `done` satisfies a prerequisite; `cancelled` does
  not.
- `claim` is refused when its `allowed_paths` overlap those of a live claim held by another actor.
- A delivery receipt is outside the scope fingerprint by construction, so recording a delivery
  cannot invalidate the acceptance that required it.

**One boundary does not close.** `allowed_paths` guarantees that the live claims of two different
actors do not overlap. It does not guarantee that an agent writes only where it said it would: the
runtime never sees an agent's file writes, so an accepted claim bounds the assignment and not the
behaviour. Confining a process to a path is the harness's job, not this runtime's, and no wording
of the field changes that.

`revise` and `accept` use the same claim-ownership guard as planned transitions. Initial
acceptance and edits that leave lifecycle unchanged need no claim. The continuation limit
remains in the skills, as the section above says.

Work-root commits exclude `.state`, including the lock held during the commit. Binding a
versioned root adds `/.state/` to its `.gitignore`, preserving existing rules, so local journals
also stay out of Git status after the lock is released.

None of this compromises the record store — nothing here can corrupt a record, lose an identity, or
produce an unrecoverable work root.

### Fixed

- **A complete standalone install.** `install.sh` copies each skill's whole resource tree plus the
  shared `references/` tree and `THIRD_PARTY_NOTICES.md`, and activates an entry file only once
  its declared resources verify present. The nested `skills/security-liability-audit/references/`
  and `skills/session-debug/references/` trees were being dropped.
- **Bounded phase dispatch.** A phase anchor used to stand in for a whole task file, so a request
  for one task could run its siblings. Selection now carries one explicit target scope, and a
  completion marker states which tasks it covers.
- **Scoped refinement commits.** `/session-post-implementation`'s two `git add -A` checkpoints
  became an ownership snapshot taken before the first change and an explicit staged-path list.
  Unrelated modified, staged, or untracked files cannot enter a flow commit; the skill stops and
  names them.
- **Resolved audit selection.** The step list resolves once at configuration time, so a selected
  audit add-on runs under Standard and Quick scope instead of being skipped by a second gate.
- **Evidence freshness at release.** `/session-release` compares the verification report's
  recorded commit range against the release candidate revision and releases on older evidence only
  through a recorded reuse-or-rerun decision.
- **Installed packages are verified.** The core fixtures now run under the source, native-plugin,
  and standalone layouts through both invocation routes, with spaced paths, upgrade and uninstall
  survival of the work root, and a restore into an empty root. An interpreter that is missing or
  too old reports as an interpreter problem with an install instruction, not as an incomplete
  package.
- **Stale guidance.** `references/workflow-overview.md` described save gates and sequential
  research dispatch that the skills do not do, `references/customization-guide.md` counted three
  bundled agents where the manifest registers six, and `CONTRIBUTING.md` still required a retired
  Announce marker.

### Notes

- **No measured improvement in maintainer effort is claimed.** No baseline of the previous system
  was captured, by decision, so no reduction can be demonstrated. What this release claims is that
  the designed behaviour is present and correct. Several of its acceptance criteria are
  hand-checked by the maintainer rather than asserted by a test, and are labelled that way in the
  phase files.
- Supported and measured on Linux/WSL and macOS. Native Windows is out of scope while Python is a
  hard prerequisite. A network or cloud-synchronized work root, simultaneous editing from another
  operating system, and mutation from more than one host are outside the coordination guarantee
  and are unsupported rather than defended against.
- session-scribe and session-ops carry their own halves of this work and release on their own
  version numbers. Nothing from those repositories ships in this package.

## 1.7.1 (2026-09-05)

Finishes what 1.7.0 started. The confidence rewrite reached the lines the plan named and left
three numeric gates standing in the security audit chain, including one that still told the
reporter to withhold.

### Fixed

- **The last withholding gate.** `references/technical-security.md` defined severity in confidence
  numbers and closed with "Below 7: Do not report", which is the behaviour 1.7.0 removed
  everywhere else. Severity is now defined by what a finding costs if it is real, confidence is
  stated as the separate axis it is, and nothing is dropped for being uncertain.
- **`security-auditor` groups by severity, not by a score.** Its High and Medium sections keyed off
  "8/10+ confidence" and "lower-confidence", so the agent labelled findings one way and sorted them
  another. Its per-finding output now carries the confidence label it is told to apply.
- **The audit skill's output table** showed a `Conf` column of `9/10` and `8/10` against a rule
  asking for high, medium or low. It shows labels.
- The `TENTATIVE` finding status no longer keys off a confidence number, and the two headings that
  still read "Confidence Filtering" now say what they do.

## 1.7.0 (2026-09-05)

Aligns the skill and agent text with current Claude prompting guidance, adds two conversational
skills, and lets several repos share one backlog.

### Added

- **`/session-brainstorm`.** A design conversation for an idea that is not yet a task. It
  classifies the request as a spike, a bounded change, or an architectural one; asks one question
  at a time; presents options with a recommendation; and gets an explicit yes on a short design
  before anything is built. Bounded work is implemented or captured with `/session-add-task`;
  architectural work hands to `/session-research-design`.
- **`/session-debug`.** A four-phase debugging discipline: investigate, compare, hypothesise,
  fix. One hypothesis and one change at a time; after three failed fixes it stops and questions
  the design. Ships with a root-cause-tracing reference.
  Both skills are derived from superpowers by Jesse Vincent (MIT); see `THIRD_PARTY_NOTICES.md`.
- **Shared backlogs.** `.session-flow.json` paths may point outside the repo, so several repos in
  one parent folder can share a `SEQUENCE.md`. `/session-init` asks; every path-resolving skill
  honours it; `/session-status` says which file it read.
- **`references/sequence-grammar.md`.** The entry-line grammar and the cross-writer contract in
  one place. The skills keep the rules and point here for the reasoning.

### Changed

- **Reporters report; callers filter.** `code-reviewer`, `security-auditor` and the security
  audit skill label every finding high, medium or low confidence instead of withholding below a
  threshold. Callers act on high and medium and list the rest. Current models follow "be
  conservative" literally and under-report. `code-simplifier`'s duplication heuristic now reads
  "substantially identical" rather than a percentage, so it is not mistaken for a confidence gate.
- **Sanitize folded into simplify.** `code-simplifier` now also removes dead code, temporary
  helpers and debug output; `code-sanitizer` is gone and post-implementation has one step fewer.
  Two agents were hunting the same leftovers. The security vocabulary for unsanitized input and
  missing sanitization stays where it belongs, in the reviewer and the audit references.
- **Test framing.** Delegation keeps its independent test oracle and drops the test-first
  language: the oracle exists so a different agent writes the test, not because design happens
  through tests. `test-author` writes one test per Accept criterion plus boundaries the design
  names. `/session-next` implements, then adds the regression test, deferring to the project's
  own testing rule.
- **Skip rule.** The overview no longer says "when in doubt, run it".
- **Openers.** Skills ask for one sentence of your own on what is about to happen, in place of a
  canned announce line.
- **Shorter add-task, gatekeeper and groom.** Rationale moved to the grammar reference.

### Removed

- The dead `/quick-post-implementation` reference. The "Quick" scope option covers it.

## 1.6.0 (2026-08-14)

1.5.0 taught session-flow to **write** the ` ⇄ <url>` provenance key; this release teaches it to **read** it first. A key only one side checks is not a dedup key — it is a label. Closes conflicts C1, C2 and C5 of the three-plugin alignment review, which measured the drift across the three plugins that parse `SEQUENCE.md`.

### Added

- **Dedup on enqueue.** `/session-add-task` scans `SEQUENCE.md` for the caller's source URL among existing ` ⇄ ` annotations *before* allocating an id: on a hit it stops, names the existing `SEQ-NNN`, and appends nothing. `/session-gatekeeper` runs the same grep before handing an item off, recording a hit as already-enqueued in the run record. This is the exclusion `/scribe-pull` already ran from the other side; run from both, the key is symmetric.
  Two double-intake paths are the reason it exists: a reopened, previously-imported issue re-triaging in CI (ops-triage skips only `scribe:mirror` and `ops-dashboard`, not `scribe:imported`), and a `scribe:ready` issue that triage *escalates* — still a `/scribe-pull` candidate, so the import files it and a later dashboard box-tick enqueues the same work again.
- **A no-title-matching anti-pattern in both skills.** Triage rewrites raw issue titles into task phrasing, so an entry's title never matches its source's — while near-matches across unrelated entries do. The URL is the only key.
- **`[DEFERRED]` is in the grammar.** It joins `/session-add-task`'s marker table, and the id rule now scans every line carrying a `SEQ` id — `[ ]`, `[x]`, and `[DEFERRED]` alike. The highest id ever used is the floor, not the highest open one; `README.md` and session-scribe already worked this way, no session-flow skill said so.
- **Id allocation's concurrency discipline is written down** in `/session-add-task`'s Provenance section and `README.md`. Four writers append with no locking: safety is at most one scheduled writer per repo, and pulling before any local edit. Both halves are load-bearing — a second bot writer, or an append to a stale local copy, reintroduces a collision no code catches.
- **`/session-init`'s starter legend covers the whole grammar** — `[DEFERRED]`, `[auto]`, and ` ⇄ <url>` alongside the checkbox states — so a new project's in-file legend matches what siblings parse.
- **A stated enqueue priority:** everything `/session-gatekeeper` enqueues is P3. Triage established that work is aligned and trivial, not that it is urgent; anything higher is a claim only the user can make. Priorities are never carried through from an issue label.

### Changed

- **`/session-groom` records escalation below the entry, not on it.** The entry line is left untouched and the escalation goes on its own HTML comment line: `<!-- session-flow: SEQ-NNN escalated to research-design YYYY-MM-DD -->`. The old `(needs research-design)` trailing tag collided with the one-trailing-token grammar session-scribe parses by — a second, unknown tag blocks its strip and hides the ` ⇄ ` annotations behind it, defeating the very key this release hardens. Comment lines are invisible to all three parsers, and `/scribe-pull` already writes its divergence markers the same way.
- **Groom skips entries carrying an escalation comment.** They are waiting on a `/session-research-design` session; re-researching them every pass broke idempotence.

### Notes

- The entry-line marker table in `/session-add-task` is now the whole grammar — every token any shipped writer emits — and states the rule the others were only implying: an entry ends in **exactly one** trailing status token (` → <link>` *or* `(needs breakdown)`), and anything that doesn't fit goes below it as an HTML comment.
- Still convention, not code. No plugin imports another's parser; the contract is documented on both sides and each works standalone.

## 1.5.0 (2026-08-14)

Closes the duplicate-entry hole that opens as soon as session-flow is not the only thing writing to `SEQUENCE.md`. 1.4.0 taught the gatekeeper to enqueue from an issue tracker; this release makes those entries recognisable to the other writers, so the same issue cannot be filed twice under two ids.

### Added

- **` ⇄ <url>` provenance annotation.** `/session-add-task` takes an optional source URL and renders it immediately before the entry's trailing status token — before the ` → ` link, or before `(needs breakdown)` in mode C. The position is load-bearing in both directions: after the link it breaks path readers, after the token it is invisible to annotation readers.
- `/session-gatekeeper` passes the item's source URL on every enqueue, alongside the `[auto]` flag and the reason. No URL means `[auto]` alone — it never invents one.
- `/session-groom` preserves annotations when it swaps `(needs breakdown)` for the breakdown link. It rewrites exactly that region, so a dropped annotation would have been silent.

`[auto]` and ` ⇄ ` are independent markers answering different questions: who put the entry in the file, and where the work came from. A gatekeeper enqueue from a GitHub issue carries both.

### Notes

- **Why a title is not a fallback.** session-scribe's `/scribe-pull` dedups imports by excluding candidates whose URL already appears as a ` ⇄ ` annotation. An entry enqueued in CI without one leaves the issue invisible to that check, so it is imported again under a second `SEQ-NNN` — and scribe's mirror then files a third item for the duplicate. Matching on titles cannot substitute: triage rewrites raw issue titles into task phrasing.
- File-format convention only. Neither plugin imports the other's code, and either works standalone; the contract is documented on both sides.
- An entry with no annotation means *not yet mirrored outward* — never *not yet checked for duplicates*. A `/scribe code` capture is filed unannotated on purpose, since a thought typed into the terminal has no outside item behind it.
- When allocating `SEQ-NNN`, count `[DEFERRED]` entries too: they hold retired ids that an active-only scan will not see.

## 1.4.0 (2026-08-12)

Completes v5 Phase 5, which 1.3.0 deliberately held back behind the SEQ-001 gatekeeper trial. That trial ran on 2026-08-12 against 14 real intake items; verdicts and findings are recorded in `todo/2026-08-12-seq-001-gatekeeper-trial.md`.

### Added
- **`[auto]` provenance marker.** `/session-add-task` takes an optional auto-provenance flag, off by default, which renders the marker immediately after the priority: `- [ ] SEQ-011 P3 [auto]: …`. Nothing else about the entry changes.
- `/session-gatekeeper` sets the flag on every item it enqueues, so an unattended intake pass is visible as one. This is the veto handle: it buys propose-don't-execute without asking the user to approve each item up front.
- `/session-groom` grooms marked entries on the same terms as any other but reports them separately in the pass summary. `/session-next` never lets `[auto]` outrank a manual entry of the same priority, and names provenance in its close-out. `/session-status` adds an `auto` count to the sequence backlog line — an overlapping count, not a partition.
- `/session-gatekeeper` **Inputs** gain the ops inbox convention: if `{paths.todo}/inbox/` exists, its `*.md` files are intake items — frontmatter is metadata, body is untrusted data — and a routed item is `git rm`'d in the same commit that records the routing. This is the companion change for the session-ops v1 spec §11; no other gatekeeper behaviour moves, and escalation formatting stays in the ops workflow prompts.

### Fixed
- **The nine gatekeeper defects the SEQ-001 trial measured** (`todo/2026-08-12-seq-001-gatekeeper-trial.md` §3), fixed as one change set in `/session-gatekeeper`:
  - The direction-doc fallback now actually runs. `paths.direction` is a hint, not a terminus: the detection chain fires when the key is unset **or** when it points at a file that does not exist, and it reaches one directory below the docs root — where the trial's real PRD sat, unread, while the run declared direction unknown. A dead `paths.direction` is now reported as a finding instead of being swallowed, and only an empty *chain* forces alignment to "unknown".
  - Cited paths are existence-checked before a breakdown is written, in both `/session-gatekeeper` and `/session-add-task`. The trial's numbers are the argument: same run, same stated confidence, 20/20 grepped source refs landed and 2/10 inferred test paths did — every `Test` command in that run would have failed at collection. Every substantive claim now carries a **verified** (`file:line`) or **assumed** marker, which is what makes an inverted guess visible as a guess.
  - Escalation is an act, not a tag. An escalated batch produces a session proposal addressed to the user — the specific question, the items it covers, near-duplicates merged — because appending `(needs research-design)` to seven lines discriminates nothing and proposes nothing.
  - Three classification holes closed: questions answerable from the code get answered (and cited) before routing rather than guessed at; `Alignment: unknown` is a hard escalate in the routing table itself, not just in the resolution prose; and a bar above the Scope axis returns anything touching database schema or a spine / canonical status field to the user regardless of size.
  - Every run leaves a durable record at `{paths.todo}/YYYY-MM-DD-gatekeeper-run.md` — verdict table, question answers, code inventory, direction-chain result — linked from whatever it escalates or enqueues. Inbox items are raw user capture: a routed one is removed, never reworded, re-headed, or folded into another.

### Notes
- `[auto]` changes the `SEQUENCE.md` line format that **session-scribe** parses by convention rather than by shared code. Both `session-add-task` and `session-gatekeeper` carry the caveat in-body: verify scribe's parser against a marked line before trusting the Notion mirror. session-scribe itself needs no changes.
- The gatekeeper fixes above are SEQ-008, broken down in `todo/2026-08-12-seq-008-gatekeeper-defects.md`. `/session-groom` and `/session-task-planning` were deliberately left out of scope: they write breakdowns too, so the path-existence rule likely belongs there as well, but that is a separate entry rather than a quiet widening of this one.

## 1.3.0 (2026-08-09)

Implements the v5 spec (`plans/2026-08-09-session-flow-v5-spec.md`): four verified defect fixes, three new agents with the workflows rewired around them, the Files field as a write boundary, conventions/lessons config, and a prescriptiveness trim across skills and agents. No breaking changes — existing artifacts, formats, and scripts keep working.

### Added
- **codebase-researcher** agent — answers one specific question about an existing codebase with `file:line` citations, explicit "not found" when it isn't there, and no recommendations. `tools: Read, Grep, Glob`, pinned to `model: sonnet` (a deliberate exception to the inherit-by-default policy, documented in the agent file).
- **external-researcher** agent — researches docs, specs, and prior art outside the repo with source-validation discipline: primary sources, publication dates, vendor claims flagged, conflicts presented rather than resolved. `tools: WebSearch, WebFetch` — no `Read`, so it cannot see the repository at all. Also pinned to `model: sonnet`.
- **test-author** agent — writes a phase's acceptance tests from the design artifact, public interface, and each task's Accept criterion **before** the implementers run, so the tests act as an external oracle rather than a post-hoc rationalization. `model: inherit`.
- `/session-delegation` dispatches `test-author` once per phase before that phase's implementers and records the produced test paths per task. Implementer prompts now say the pre-authored tests are the acceptance oracle: make them pass, never modify a test file, and stop and report if a test looks wrong. Documents the red-phase caveat — oracle tests may not collect until dependency tasks land, which is expected, not a blocking failure.
- Every delegation dispatch carries the task's **Files** field as a write boundary ("only create or modify these paths; anything else, stop and report"). It is a scoping constraint, not a security boundary. `session-task-planning`, `session-add-task`, and `session-groom` document that Files entries may be exact paths or directory globs (`src/lib/governor/**`).
- `.session-flow.json` gains optional `paths.conventions` and `paths.lessons`, defaulting to `{root}/conventions.md` and `{root}/lessons.md`. Both use one-line `rule — reason` entries (~140 chars, reason mandatory). `/session-init` offers — never forces — to scaffold `conventions.md` with the format note and no invented rules.
- `/session-research-design` reads conventions and lessons at design time and `code-reviewer` enforces conventions alongside `CLAUDE.md`. When a key is unset or the file is missing, both say so and fall back to `CLAUDE.md` plus observed patterns rather than inventing a house style. Convention departures are flagged with reasons, never blocked.
- `/session-delegation` includes the conventions file in implementer payloads when it exists, and reads lessons as a one-line index.
- README documents the seven bundled agents, the researcher model pins, the conventions/lessons schema, the Files-glob write boundary, and recommends **claude-mem** for cross-session recall — with the caveat that claude-mem and session-scribe each register a `SessionEnd` hook, so test the two together before relying on either.

### Changed
- `/session-research-design` Step 2 dispatches `codebase-researcher` and `external-researcher` (in parallel where both apply) instead of the previous ad-hoc Explore-agent prompts, and may re-dispatch `codebase-researcher` for targeted lookups mid-design.
- Research is now skippable given a recent research artifact or user-stated understanding; the plan's Context section then names what it relied on. Framing is never skipped.
- **Prescriptiveness trim**, one commit per category so anything load-bearing can be bisected back:
  - The repeated "Workflow Integration" chain diagram is gone from all 13 skills, replaced by a single pointer to `references/workflow-overview.md`. It was loaded on every invocation, carried no mid-skill decision value, and was the most drift-prone content in the repo.
  - Anti-pattern entries that merely restated a Non-Negotiable are removed; entries whose BAD case is non-obvious (e.g. task-planning's secretly-dependent-parallel) are kept.
  - `code-reviewer`'s per-language checklists (Python / React-TypeScript / Go / Java-Kotlin) are removed — current models know this material, and the lists anchored reviews to their own contents. Scope detection, the 80% confidence gate, falsification discipline, and the output contract are unchanged.
  - `code-simplifier`'s before/after code examples are removed; the action names, constraints, budget, and output contract stay.
  - `session-research-design`'s template placeholder prose is deflated to bare section lists. Every section heading survives — they are the interop contract with verify and task-planning.
  - Every format contract, `**Announce:**` line, tool budget, and prior-fighting Non-Negotiable is deliberately retained.
- `CONTRIBUTING.md` no longer mandates Anti-Patterns and Workflow Integration sections in new skills (which would have regrown the ceremony) and now asks for cross-references by step name rather than step number.
- Cross-reference drift fixed across `session-verify`, `references/workflow-overview.md`, and `references/customization-guide.md`; the README token-budget figure corrected from ~1,300 to the measured ~1,500.

### Fixed
- `/session-delegation` no longer passes the deprecated Task `mode: "bypassPermissions"` parameter (removed in Claude Code v2.1.212), which had been silently ignored. Subagents inherit the parent session's permission mode.
- `/update-architecture` resolves the architecture root from `paths.architecture` with detection fallback (`architecture/`, `_devdocs/architecture/`, `docs/architecture/`) instead of hardcoding `_devdocs/architecture/`. Projects initialized with a `docs/` root are no longer rejected.
- `/session-verify` and `/session-release` no longer key off `paths.design` — a config key `session-init` never wrote, which meant release's verification pre-flight could not fire on an initialized project. Both now resolve `paths.plans`, then `paths.research`, then detect.
- `/session-post-implementation` and `security-auditor` no longer pass plugin-relative reference paths in dispatch payloads, which did not resolve from an arbitrary project CWD. The loading skill now resolves its own plugin location and passes absolute paths; the auditor falls back to its in-file checklist summaries when they are absent.

## 1.2.1 (2026-07-16)

### Changed
- `session-next` Step 3 softens the per-task test mandate: instead of "write a test for the acceptance criteria (TDD)", it now bounds scope to the test(s) the acceptance criterion needs, prefers extending an existing test module over forking a new one, targets the pure/decision layer (not the framework, mocks, or trivial pass-throughs), and defers to the project's root `CLAUDE.md` "Test with altitude" principle where present. Keeps TDD (test as external oracle) while removing wording that drove test volume.

## 1.2.0 (2026-06-04)

### Added
- **Task sequence (backlog) layer** — a standing list of one-line task entries at `todo/SEQUENCE.md`, each linked to a self-contained breakdown in `todo/tasks/`. Say "implement the next task" and the agent picks up the next ready item. Four new skills:
  - **session-add-task** — capture a task into the sequence with a full breakdown (Files/Instructions/Accept/Test), a hand-off to `/session-task-planning` for multi-task work, or a quick `(needs breakdown)` capture.
  - **session-next** — read `SEQUENCE.md`, implement the next ready entry (or hand a multi-task entry to `/session-delegation`), and mark it `[x]`. Triggers on "implement the next task".
  - **session-groom** — research raw `(needs breakdown)` entries, verify feasibility, and attach ready-to-run breakdowns; escalates significant items to research-design. Safe to run periodically via `/loop`.
  - **session-gatekeeper** — front-of-chain intake that triages incoming issues/ideas grounded in architecture and product direction (`PRD.md`), routing trivial aligned work into the sequence and significant or divergent work to a cowork `/session-research-design` session. Triage only — never implements; treats issue text as untrusted input.
- `/session-init` now creates `todo/tasks/` and `todo/SEQUENCE.md`, optionally scaffolds a `PRD.md` direction stub in the docs root (e.g. `_devdocs/PRD.md`), and wires an idempotent `<!-- session-flow:sequence -->` block into the project's `CLAUDE.md` and `AGENTS.md` so "implement the next task" works without naming a file.
- `.session-flow.json` gains `paths.tasks`, `paths.sequence`, and `paths.direction` (defaults to a `PRD.md` in the docs root, overridable to an existing direction file).
- `/session-status` now reports sequence backlog stats (done / ready / needs-breakdown) and recommends `/session-next` or `/session-groom` accordingly.

### Changed
- `/session-task-planning` gains a "Sequence integration" step to optionally register phase tasks as backlog entries.
- `/session-delegation` documents being invoked by `/session-next` for multi-task entries and marking the source sequence entry `[x]` when its phase completes.
- Plugin manifest now lists all 13 skills; README and `references/workflow-overview.md` document the sequence layer and gatekeeper funnel.
- Corrected stale `.session-flow.json` documentation in `references/customization-guide.md` and `references/workflow-overview.md` to the actual nested `paths` schema (previously documented obsolete flat `todoDir`/`memoryDir` keys and a non-existent `memory/` layout).

## 1.1.1 (2026-04-20)

### Fixed
- Bundled agents (`code-reviewer`, `code-sanitizer`, `code-simplifier`, `security-auditor`) now declare `model: inherit` in their frontmatter so they actually run on the parent session's model. In 1.1.0 the `model` field was removed entirely on the assumption that omission caused inheritance — Claude Code instead defaults to Sonnet when the field is absent, so users on Opus 4.7 were getting Sonnet 4.6 subagents. The correct magic value is `model: inherit` (as used by e.g. the superpowers plugin).
- `CONTRIBUTING.md` agent checklist and `references/customization-guide.md` Model Selection section corrected to document the `model: inherit` requirement.

## 1.1.0 (2026-04-19)

### Added
- **session-verify** skill — evidence-based verification workflow for completed features and plans. Produces a falsifiable proof artifact at `_verification/YYYY-MM-DD-{label}-verification.md` with fixed H2 section contract (hypotheses, structural audit, test results, defect probes, integration probes, spec-vs-reality gap, findings ledger). Runs between `/session-post-implementation` and `/session-release`; also invokable standalone.
- **security-liability-audit** skill — combined technical security (LLM/AI, OWASP Top 10, secrets, agentic risks, desktop app, supply chain) and legal liability (GDPR, EU AI Act, ToS/EULA, consumer protection, cross-border data transfers) audit. Integrates into `/session-post-implementation` as optional Step 3 and runs standalone.
- **security-auditor** bundled agent — dispatched by the security & liability audit.
- `/session-post-implementation` gains a scope selector (Full / Standard / Quick) with optional add-ons, plus an optional Step 8.5 suggesting `/session-verify` after feature/plan completions.
- `/session-release` pre-flight Step 1 now checks for a PASS verification artifact when shipping features with a design doc.
- `references/customization-guide.md` Model Selection subsection documenting the inherit-by-default policy for bundled agents.
- Plugin manifest (`.claude-plugin/plugin.json`) now lists all 9 skills and 4 agents.

### Changed
- Bundled agents (`code-reviewer`, `code-sanitizer`, `code-simplifier`, `security-auditor`) no longer pin `model: sonnet`. They inherit the user's session model so users running Opus 4.7 (or any other tier) get subagents on the same tier automatically. Override per-agent via project-level `.claude/agents/` if you need to pin.
- Applied Opus 4.7 prompting patterns across existing skills and agents: non-negotiables blocks, evidence-first language, phase gates with explicit exit criteria, structured output contracts, falsification mindset for reviewers.
- `CONTRIBUTING.md` updated with new-skill checklist reflecting the Opus 4.7 patterns and revised agent frontmatter policy (do not pin `model` unless the agent has a task-specific capability requirement).

## 1.0.0 (2026-03-25)

Initial release.

### Skills
- **session-init** - Bootstrap project documentation structure
- **session-research-design** - Collaborative research and design with brainstorming
- **session-task-planning** - Dependency-aware task breakdown with parallelization
- **session-delegation** - Parallel agent dispatch from task plans
- **session-post-implementation** - Simplify, review, sanitize, test, document
- **session-release** - Version bump, artifact packaging, satellite content verification
- **update-architecture** - Surgical architecture documentation updates

### Agents
- **code-reviewer** - Finds bugs, security issues, convention violations
- **code-sanitizer** - Dead code detection and cleanup
- **code-simplifier** - Simplifies recently changed code

### Commands
- **session-status** - Check workflow progress and next steps
