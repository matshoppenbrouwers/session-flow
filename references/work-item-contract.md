# Work-Item Contract

The normative record format for work items and tasks: which fields exist, who owns them, how the
envelope is delimited, which lifecycle transitions are legal, and what acceptance binds to. Skills
state a rule in a line and point here; the runtime in `scripts/session_flow/` enforces what is
written below. Read this before writing a record by hand or building a consumer of one.

Generated output — the sequence view at `paths.sequence`, task indexes, portfolio renderings — is a
projection of these records. It is read-only and never an authority: a change made only in a
generated file is lost at the next `render`.

## The directory is the item

`paths.work` (default `_devdocs/work/`) holds one directory per work item, named `seq-NNN` in lower
case for identity `SEQ-NNN`.

| Path | Role | When it exists |
|------|------|----------------|
| `seq-042/intent.md` | Original request, interpreted intent, canonical metadata and scope | Always — it carries the item's identity |
| `seq-042/spec.md` | Desired behaviour and design | Only when a separate specification is useful |
| `seq-042/plan.md` | Approach and order | Only when a separate plan is useful |
| `seq-042/tasks/A1.md` | One session-sized execution unit, identity `SEQ-042/A1` | Only when work spans tasks or sessions |
| `namespace.json` | Namespace UUID, format version, repository bindings and the optional identity-registry binding (`allocation`), at the root | Always — it is created with the work root |

There is **no `item.md` requirement**. For small clear work `intent.md` is the whole record: it
carries intent, the short approach, progress, and the verification result. As work grows, that file
keeps intent and the canonical lifecycle metadata and the other roles move into their own files,
linked rather than copied.

Empty optional sections and companion files are **never generated**. No command creates `spec.md`,
`plan.md`, or a `tasks/` directory to hold a placeholder, and no command writes a metadata field
whose stage the work has not reached. A field group appears when the work reaches it.

## The envelope

Each current record opens with one JSON metadata region and carries one scope region. Both are
delimited by explicit `session-flow` comments:

````markdown
<!-- session-flow:meta -->
```json
{
  "format": 1,
  "namespace": "8f14e45f-ceea-467a-9ba4-1e6f2b1c9a70",
  "seq": "SEQ-042",
  "revision": 3
}
```
<!-- /session-flow:meta -->

Ordinary Markdown prose. Never parsed as a field.

<!-- session-flow:scope -->
The acceptance-bearing intent and criteria text.
<!-- /session-flow:scope -->
````

Parsing rules, all enforced before any write:

- Only the two bounded regions are read as machine-owned content. No field is inferred from prose, a
  checkbox, a heading, or a file name.
- Exactly one opening and one closing marker per region, in that order. Zero, duplicated, or crossed
  markers are `unsupported-format`.
- The metadata region holds exactly one ` ```json ` fence and nothing else. Its content must be a
  JSON object.
- `format` must be an integer this runtime reads. An unknown version is `unsupported-format` and the
  instruction is to upgrade session-flow, never to edit the record.
- Region position is not load-bearing when reading; `render` writes the canonical order metadata,
  body, scope.
- Captured source text is escaped so it cannot open or close a region: `<!--`, `-->`, and the `&#45;`
  entity are replaced reversibly on write and restored on read. Escaping happens to the text the
  helper stores; it never rewrites what the reader sees.
- No record content is executed, in any command. Tests, Git, and delivery stay explicit harness and
  project operations.

## Field groups and owners

"Home" below means the record itself is authoritative for that group. The helper owns envelope
values and revisions; the agent owns the prose and invokes the helper.

| Field group | Owner and behaviour |
|-------------|---------------------|
| `format`, `namespace`, `seq`, `revision`, `repositories` | Helper. Identity and version. `format`, `namespace`, and `seq` are immutable; a changed record increments `revision`. |
| `title`, `lifecycle`, `priority`, `order`, `provenance` | Home. Stable sort by priority, then order, then identity. |
| `source`, `capture_id`, `original_request`, `corrections` | Home. The original request stays distinguishable from the agent's interpretation; corrections append, never overwrite. |
| Scope region, `scope_fingerprint`, `acceptance` | Home. See *Acceptance and fingerprints*. |
| `approach`, `next_action`, `decisions`, `evidence`, `links` | Home for small work; moves to `plan.md` and evidence files when they exist. |
| `parent`, `task`, `depends_on`, `allowed_paths`, `claim`, `result` | Task records. Parent counts and indexes are derived, never stored. |

### Identity

| Field | Type | Rule |
|-------|------|------|
| `format` | integer | The record format version. Current value `1`. |
| `namespace` | string | The UUID from the work root's `namespace.json`. Immutable. A record addressed under another namespace is `invalid-identity`. |
| `seq` | string | `SEQ-NNN`, three to six digits. Immutable. Retired IDs stay taken; nothing is ever reused. |
| `revision` | integer | Starts at 1. Every mutation passes the revision it expects; a mismatch is `stale-revision`. |
| `repositories` | list | Bindings, each `{"name": ..., "path": ...}`. A shared root's bindings are validated on every mutation. |
| `task` | string | Task records only. Alphanumeric segments joined by hyphens, such as `A1`. Full identity is `SEQ-042/A1`. |

### Lifecycle, ordering, and provenance

| Field | Type | Rule |
|-------|------|------|
| `title` | string | One line. Excluded from the fingerprint, so a retitle never invalidates acceptance. |
| `lifecycle` | string | One of `captured`, `accepted`, `active`, `blocked`, `done`, `deferred`, `cancelled`. |
| `priority` | string | `P1`, `P2`, or `P3`, as in [sequence-grammar.md](sequence-grammar.md). |
| `order` | integer | Tiebreaker within one priority. Ordering fields are excluded from the fingerprint. |
| `provenance` | object | `{"origin": "user"` or `"auto"`, `"actor": ..., "captured_at": ...}`. `[auto]` in a generated view maps to `origin: "auto"` — provenance, never authority. |
| `source`, `capture_id` | string | The external item this record mirrors and the intake key that deduplicates it. |

### Tasks, claims, prerequisites, and write scope

| Field | Type | Rule |
|-------|------|------|
| `parent` | string | The `SEQ-NNN` this task belongs to. Task records only. |
| `depends_on` | list | Prerequisite identities, each `SEQ-NNN` or `SEQ-NNN/TASK`. Enforced when the record is claimed. |
| `allowed_paths` | list | The write scope the record declares. What the runtime compares is the copy the claim carries. |
| `claim` | object | The live assignment: `actor`, `coordinator`, `host`, `claimed_at`, and the claim's own `allowed_paths`. Under a goal-mode `continuation` policy that covers the record, also `policy` (`autonomy`, `source`, `revision`), which the runtime counts against the policy's capacity. One per record. Written only by `claim`, and dropped by a move to `deferred` or `cancelled`. |
| `result` | object | The claimed work's outcome, written only by `record-result`. Recording it ends the claim's hold on its paths. |
| `assignment` | object | Where and by whom the task's source work happens: actor, repository, target, checkout, branch, base SHA, runtime project root, physical work root, namespace, and optionally worker, prerequisites and the canonical result mapping. Written through `revise`, validated, outside the fingerprint. See [workspace awareness](workspace-awareness.md). |
| `assignment_history` | list | Replaced assignments, each with `replaced_at`. Written only by the runtime when `revise` replaces or removes an `assignment`. |

**Field ownership.** `claim`, `result` and `corrections` are written only by their own commands: `claim`, `record-result`, and the `correction` key, which appends. In a `revise` metadata edit or a `transition` change to an existing record, a value that differs from the stored one is refused as `invalid-request`, naming the command to use. `evidence` is append-only there: stored entries come first, unchanged and in order, and removing, editing, reordering or nulling one is refused. `format`, `namespace`, `seq` and `task` refuse a change as `invalid-identity`, and `revision`, `acceptance` and `scope_checks` refuse it as `invalid-request`. A value equal to the stored one is a no-op. `evidence: null` is refused as `invalid-request`, and an entry appended through `revise` or `transition` may not carry `source: "record-result"`, which only `record-result` writes. A new record from `capture`, or from a `transition` with `new: true`, is always `captured` whatever the payload says, and drops `claim`, `result`, `evidence`, `corrections`, `acceptance`, `scope_checks` and a delivery receipt.

**Goal mode bounds widening.** When the `continuation` policy sets `"autonomy": "goal"` and covers the record, adding a path to `allowed_paths` needs a `correction` holding either the user's approval in their words or the policy's provenance (`authority.source` `continuation-policy` at the policy's current revision) with every added path inside the policy's envelope, and a `claim` may not name a path outside the envelope, nor be made on a record whose own `allowed_paths` leave it. Both refusals are `missing-authority`. See [runtime-integration.md](runtime-integration.md), Goal mode, and [goal-mode.md](goal-mode.md).

**A claim needs an open lifecycle and applicable acceptance.** `claim` is refused as `missing-authority` unless the record is `accepted`, `active` or `blocked`, so a `captured`, `deferred`, `cancelled` or `done` record is refused before any write. It is also refused when the record's acceptance does not name its current scope fingerprint. Accept the record, or record a same-meaning decision, first.

**Argument errors answer in JSON.** An unknown option or a stray positional argument writes one JSON object with `ok: false` and `error.code` `invalid-request` to stdout and exits with code 2.

**Prerequisites are checked at claim time, over the transitive closure.** `claim` walks
`depends_on` from the claimed record through the prerequisites of its prerequisites, so an
indirect entry blocks as a direct one does. Three refusals, each naming the identity at fault:

- A prerequisite with no record at the resolved path is `invalid-identity`. The runtime never
  guesses which identity was meant.
- A closure that has no possible ordering is a cycle and is `invalid-identity`, reported rather
  than recursed into. A record naming itself is the smallest case.
- A prerequisite whose lifecycle is anything but `done` is `invalid-request`. Only `done`
  satisfies a prerequisite; `cancelled` does not, because cancelled work produced no outcome to
  depend on. Drop the entry instead.

The walk is bounded at 64 records deep; a longer chain is refused as one to flatten. A `depends_on`
that is not a list, and an entry that is not one of the two identity forms, are `invalid-identity`
as well.

**`allowed_paths` is enforced as disjointness between the live claims of different actors, and as
nothing else.** The runtime never sees an agent's file writes, so an accepted claim is not a
guarantee that the agent wrote only inside its paths. A claim is refused as `invalid-request` when
one of its paths and a path held by another actor's live claim are equal, or either is a directory
prefix of the other. Four consequences follow, each of them deliberate:

- The same actor never conflicts with itself.
- A claim declaring no paths conflicts with nothing, in either direction. An empty list is an
  undeclared scope, not a claim over the whole tree.
- A claim stops fencing its paths once its record reaches `done` or `cancelled`, or once a
  `result` is recorded on it — whichever comes first. A move to `deferred` or `cancelled` drops the
  claim altogether.
- Comparison is by normalized path: `./src/a`, `src/a/` and `src/a/**` are the same entry, `src/a/b.py`
  is inside `src/a`, and `src/ab` is not. `.` is the whole tree and overlaps every path. A `path:lines` entry compares as its own string, so it
  does not overlap the plain file — narrow to line ranges only when nobody else claims the file.

The read-only `claims` command lists the live claims and checks a list of paths against other
actors' claims with this same rule. A sample pre-commit hook built on it can warn about, or block,
a commit that touches another actor's claimed paths; it is opt-in and has the limits described in
[workspace awareness](workspace-awareness.md).

## Lifecycle states and legal transitions

Capture, acceptance, and action eligibility are three separate things. A new work item grants no
implementation permission, and neither does a linked breakdown file.

| State | Meaning |
|-------|---------|
| `captured` | Recorded and identified. Not accepted, never eligible for execution. |
| `accepted` | An authority accepted a named scope revision. Eligible to be claimed. |
| `active` | Claimed and being worked. |
| `blocked` | Work started and stopped for a recorded reason. |
| `done` | Applicable evidence covers the accepted outcome. |
| `deferred` | Retired without being done. The ID stays taken. |
| `cancelled` | Retired and not to be resumed under this identity. |

Every other transition is refused and fails before any write: `invalid-identity` through
`transition`, `claim`, and `record-result`, and `invalid-request` through `revise` and `accept`,
which raise the transition table's own error rather than the store's.

| From | To | Requires |
|------|----|----------|
| `captured` | `accepted` | An acceptance record: fingerprint plus authority provenance |
| `captured` | `deferred`, `cancelled` | A decision actor |
| `accepted` | `active` | A claim naming the coordinator and the expected revision |
| `accepted` | `blocked` | A recorded reason |
| `accepted` | `deferred`, `cancelled` | A recorded reason; an existing claim is released |
| `active` | `blocked` | A recorded blocker |
| `active` | `done` | Applicable evidence, a receipt for every required delivery, and no open task |
| `active` | `deferred`, `cancelled` | A recorded reason; an existing claim is released |
| `blocked` | `active` | The blocker resolved and a current claim |
| `blocked` | `deferred`, `cancelled` | A recorded reason; an existing claim is released |
| `done` | `active` | A correction record naming the premature closure. Reopening keeps the same identity |
| `deferred` | `accepted` | Re-acceptance against the current fingerprint by a decision actor. The old acceptance is not carried forward: a move out of `deferred` or `cancelled` by any command but `accept` drops it, so the record takes no claim until it is accepted again |
| `deferred` | `captured`, `cancelled` | A recorded reason and a decision actor |
| `cancelled` | `captured` | A correction record naming the premature cancellation, and a decision actor. The identity is kept |

The runtime checks which moves are legal, who may make them, the claim release and the dropped
acceptance. It does not check that a reason was recorded where a row asks for one: that stays with
the caller.

`cancelled` reopens only as `captured`, and only with that correction. An incident found after valid
delivery becomes linked successor work under a new `SEQ`, not a reopening of the delivered one.

Only the actor holding the record's claim moves it between lifecycle states. An unclaimed record
cannot change lifecycle at all, and a change from an actor that is not the holder is
`missing-authority`. Three kinds of change are exempt: `captured → accepted`, which legitimately
precedes a claim; any edit that leaves lifecycle unchanged; and the moves out of a state that takes
no claim (`captured`, `deferred`, `cancelled`) that the table marks with a decision actor. An
unclaimed record makes those moves when the payload names its `actor`, the decision actor; the
`coordinator` fallback does not count as one, and the change is otherwise `missing-authority`. A
record in one of those states that still carries a claim is moved only by that claim's holder. The
same claim guard runs on `transition`, `claim`, `record-result`, `revise`, and `accept`. The acting
identity is the payload `actor`, falling back to `coordinator` and then `session-flow` when no actor
is supplied.

A move to `deferred` or `cancelled` releases the record's claim: the runtime drops `claim` in the
same write, so a retired record is held by no one and fences no paths. The work root's history and,
for `transition`, the operation journal keep who held it.

**Reaching `done` is gated on the record itself**, and the gate runs before any write, on the record as it would be written (new scope, delivery and evidence included), not on the stored one. For each
`criteria` value only the latest evidence entry in list order counts. `metadata.evidence` is
append-only on `revise` and `transition`: the stored entries are sent first, unchanged and in order,
and a new entry follows them. The older entries stay as history. It refuses when acceptance is absent or no longer names the current fingerprint, when no
evidence entry applies to the current fingerprint, when the latest entry for a criterion was
gathered against another fingerprint (`inapplicable-evidence`: re-run the check and resend the list
with a new entry for the current fingerprint; a same-meaning decision rebinds acceptance only, never
an evidence entry), when the latest applicable entry for a criterion has
`result: fail`, when an applicable entry's `result` is missing or not one of `pass`, `fail`,
`waived`, `unverified`, when `delivery.required` is true and no `delivery.delivered_at` is recorded, or when
the item owns a task that is neither `done` nor `cancelled`. Entries with `result` of `waived` or
`unverified` count as recorded evidence. Each refusal names the clause and what satisfies it.

Task records use the same state names. Tasks can reach `done` while the parent still needs
integration or delivery: completing every task does not by itself move the parent to `done`, which
also needs applicable evidence and any required delivery. A record that is itself a task, and an
item with no `tasks/` directory, owns no tasks and passes that clause.

## Evidence entries

Each entry in `metadata.evidence` is an open object. The completion gate reads only `criteria`, `result` and `fingerprint`; the other fields record what the check ran against and whether its result was reused.

| Field | Rule |
|-------|------|
| `criteria` | The accepted criterion the entry covers. Only the latest entry per value counts. |
| `fingerprint` | The record's `scope_fingerprint` when the check ran. An entry for any other fingerprint does not apply. |
| `result` | `pass`, `fail`, `waived` or `unverified`. |
| `revision` | The code or artifact revision the check ran against. |
| `environment` | Where it ran. |
| `limitations` | A list of what the check does not cover. |
| `reused_from` | Optional, and only on a `pass` entry that cites an earlier result instead of rerunning it. An object with the `commit` the result ran at, a statement that the tested paths were clean (`git status --porcelain -- <paths>` printed nothing), the `command`, the interpreter and lockfile hash, and the environment variables that matter. |
| `baseline` | Optional. `{path, commit}` of the known-failure file the failing test ids were compared with. A baseline is never recorded as `waived` and never authorizes shipping a blocker. |

**The known-failure baseline** is one project file, `{paths.testing}/known-failures.md`. The project owns it; session-flow ships only this format: a Markdown file with one table, the review date in ISO form (`YYYY-MM-DD`).

```markdown
| Test id | Reason | Owner | Review date |
|---------|--------|-------|-------------|
| tests/test_export.py::test_large_file | Times out on the CI runner | @platform-team | 2026-12-01 |
```

A failing test that is not listed is a `fail` entry. A listed test that now passes, and an entry past its review date, are reported for removal or review.

## Acceptance and fingerprints

Acceptance binds to a normalized fingerprint of what was accepted, not to a file name and not to a
revision number.

**What is fingerprinted**, in this order:

1. The scope region text, normalized.
2. The repository bindings, as `name=path` pairs sorted by name.
3. The delivery requirement, as the `repository`, `required`, and `target` keys the record
   carries, and nothing when it declares no `delivery`. The repository is part of what was
   required, not a receipt for it, so it is fingerprinted with the other two.
4. Each explicitly referenced behaviour or criteria document as `path@commit`, using its work-root
   commit, sorted by path. A mutable file name alone is not sufficient.

**What is excluded**: `title`, `lifecycle`, `priority`, `order`, `revision`, progress and next-action
fields, evidence, links, claims, and results. A status-only edit therefore retains acceptance.
Delivery receipts are excluded by construction rather than by name: the three requirement keys are
projected out of `delivery` and everything else in it is dropped, so recording `delivered_at` —
or any receipt field added later — cannot invalidate acceptance. Changing `repository`,
`required`, or `target` still does, because that changes what was required.

**Normalization**, applied to the scope text before hashing:

- Line endings to `\n`.
- Unicode NFC.
- Markdown list markers to a single form.
- Runs of whitespace collapsed to one space; trailing spaces stripped.

Reflowing a paragraph produces the same fingerprint and does not invalidate acceptance.

The value is written with its algorithm named, `"scope_fingerprint": "sha256:<64 hex>"`, so a later
change of algorithm is detectable rather than silent.

**The acceptance record** names that fingerprint plus trusted authority provenance:

```json
"acceptance": {
  "fingerprint": "sha256:4f2c1b90a7d3e5f6082a4c1d9e7b3f5a2c8d0e1f4a6b8c9d0e2f4a6b8c9d0e1f",
  "actor": "maintainer",
  "authority": {"source": "_devdocs/PRD.md", "revision": "9829a5b"},
  "scope": ["implement", "verify"],
  "accepted_at": "2026-09-07T10:14:00Z"
}
```

Re-resolve that authority before dispatch and before any consequential effect. Revocation blocks new
dependent actions; effects already completed stay recorded, and rolling one back needs its own
authority.

**Changed scope.** A meaning-changing scope edit invalidates dependent acceptance and the
applicability of evidence gathered against the old fingerprint. The runtime detects that content
changed; it does not decide semantic equivalence. Two paths follow from that:

- A `same_meaning` decision in a `revise` payload records the actor, the authority, and both fingerprints in one step and
  keeps acceptance, without opening a review cycle. Benign re-invalidation is the common case, and
  this is its answer.
- A meaning-changing edit takes the full applicability path: acceptance is invalidated and a new
  decision is required.

Task preparation changes may proceed under accepted intent or standing authority when they preserve
the outcome, with the scope check recorded on the task.

## Worked example: a compact item

`_devdocs/work/seq-042/intent.md`, the whole record for a small clear fix. No `spec.md`, no
`plan.md`, no `tasks/`.

````markdown
<!-- session-flow:meta -->
```json
{
  "acceptance": {
    "authority": {"revision": "9829a5b", "source": "_devdocs/PRD.md"},
    "accepted_at": "2026-09-07T10:14:00Z",
    "actor": "maintainer",
    "fingerprint": "sha256:4f2c1b90a7d3e5f6082a4c1d9e7b3f5a2c8d0e1f4a6b8c9d0e2f4a6b8c9d0e1f",
    "scope": ["implement", "verify"]
  },
  "evidence": [
    {"check": "python3 -B -m unittest -v tests.test_records", "criteria": "stale writes fail",
     "environment": "WSL2 ext4", "fingerprint": "sha256:4f2c1b90a7d3e5f6082a4c1d9e7b3f5a2c8d0e1f4a6b8c9d0e2f4a6b8c9d0e1f",
     "result": "pass", "revision": "62ede10"}
  ],
  "format": 1,
  "lifecycle": "done",
  "namespace": "8f14e45f-ceea-467a-9ba4-1e6f2b1c9a70",
  "order": 10,
  "priority": "P2",
  "provenance": {"actor": "maintainer", "captured_at": "2026-09-06T18:02:00Z", "origin": "user"},
  "repositories": [{"name": "session-flow", "path": "/home/m/repositories/session-flow"}],
  "revision": 4,
  "scope_fingerprint": "sha256:4f2c1b90a7d3e5f6082a4c1d9e7b3f5a2c8d0e1f4a6b8c9d0e2f4a6b8c9d0e1f",
  "seq": "SEQ-042",
  "title": "Reject a stale expected revision instead of overwriting"
}
```
<!-- /session-flow:meta -->

## Original request

> revise keeps clobbering my edits when I have two sessions open

## Interpreted intent

Two coordinators write the same record; the second write wins silently. A mutation must carry the
revision it expects and fail when the stored record has moved on.

## Approach

Compare the expected revision under the root lock, before the prepared operation is written.

## Result

`stale-revision` is raised before any write. Regression test added.

<!-- session-flow:scope -->
A mutation that names an expected revision must fail with the named stale-revision error when the
stored record carries a different revision, and must not write any file. A mutation that names no
expected revision is rejected as a malformed request rather than applied.
<!-- /session-flow:scope -->
````

## Worked example: an expanded item

`_devdocs/work/seq-043/` holds `intent.md`, `spec.md`, `plan.md`, and `tasks/A1.md`, `tasks/A2.md`.
`intent.md` keeps identity, lifecycle, and the accepted scope, and links the rest rather than
repeating it. Its metadata region alone, with the prose and the scope region omitted here:

````markdown
<!-- session-flow:meta -->
```json
{
  "format": 1,
  "lifecycle": "active",
  "links": [
    {"role": "specification", "target": "spec.md"},
    {"role": "plan", "target": "plan.md"},
    {"backend": "github", "observed_revision": "2026-09-07T09:00:00Z", "role": "mirror",
     "target": "https://github.com/o/r/issues/58"}
  ],
  "namespace": "8f14e45f-ceea-467a-9ba4-1e6f2b1c9a70",
  "priority": "P1",
  "revision": 7,
  "seq": "SEQ-043",
  "title": "Serialize local record transitions"
}
```
<!-- /session-flow:meta -->
````

`spec.md` and `plan.md` are ordinary Markdown, reached through those links. They carry no envelope,
because the runtime addresses records by identity and resolves exactly two paths per item —
`intent.md` for `SEQ-043` and `tasks/<task>.md` for `SEQ-043/A1`. Acceptance-bearing text therefore
lives in `intent.md` and in each task record, nowhere else. A task record adds the task group:

````markdown
<!-- session-flow:meta -->
```json
{
  "allowed_paths": ["scripts/session_flow/store.py", "tests/test_store.py"],
  "claim": {"actor": "agent:store-implementer",
            "allowed_paths": ["scripts/session_flow/store.py", "tests/test_store.py"],
            "claimed_at": "2026-09-07T11:00:00Z", "coordinator": "local-1", "host": "wsl-dev"},
  "depends_on": ["SEQ-043/A1"],
  "format": 1,
  "lifecycle": "active",
  "namespace": "8f14e45f-ceea-467a-9ba4-1e6f2b1c9a70",
  "parent": "SEQ-043",
  "repositories": [{"name": "session-flow", "path": "/home/m/repositories/session-flow"}],
  "revision": 2,
  "scope_fingerprint": "sha256:9d1a7e4c30b8f2a5610d3c9e8b7f4a2d5c0e1f3a6b9c8d0e2f4a6b8c9d0e1f37",
  "seq": "SEQ-043",
  "task": "A2",
  "title": "Add crash reconciliation"
}
```
<!-- /session-flow:meta -->

## Task

Reconcile prepared operations on start-up: finish known partial applications, stop on unexplained
divergence.

<!-- session-flow:scope -->
Every interrupted operation either completes or remains explicitly blocked. Unexplained divergence
between a prepared operation's before-hashes and the files on disk stops reconciliation instead of
overwriting them.
<!-- /session-flow:scope -->
````

The task's `scope_fingerprint` covers its own scope region, so a parent scope edit and a task scope
edit invalidate different things. The claim repeats the record's `allowed_paths` because the claim's
copy is the one the runtime compares against other live claims; the record-level field is the
declaration a planner writes and is not itself read at claim time.

An unknown prerequisite, a cycle, an unfinished prerequisite, and an `allowed_paths` overlap with
another actor's live claim each refuse the `claim` command outright, as described under *Tasks,
claims, prerequisites, and write scope*. A stale claim and changed accepted parent scope are not
refused there. The runtime refuses a claim whose expected revision no longer matches the stored one
(`stale-revision`), but it does not judge whether a live claim has gone stale or whether the parent's
accepted scope still holds; a coordinating agent stops dependent dispatch on those.
