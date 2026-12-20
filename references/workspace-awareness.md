# Workspace awareness

The runtime records where each task's source work happens and can answer four read-only
questions about it: which claims are live (`claims`), which worktrees exist and who holds them
(`workspaces`), whether a tested commit landed in the target (`integrated`), and whether a source
workspace may be retired (`retire`). None of these commands writes a record, a ref, the index or
the configuration, fetches, or runs a shell. They support the procedure in
[Task workspaces and Git handoff](git-workflow.md); they do not replace its authority rules.
Invoke them as described in [Runtime integration](runtime-integration.md): values the commands
need beyond `--seq` and `--task` go in the JSON `--input` payload.

## The `assignment` field

A task record may carry one structured `assignment` object. Write it through a `revise`
metadata edit; `schema revise` prints its fields and an example.

| Field | Required | Rule |
|-------|----------|------|
| `actor` | yes | The claim actor. When the record carries a claim, it must be the claim's `actor`. |
| `worker` | no | The worker or session identity that writes in the checkout, when it differs from the actor. |
| `repository` | yes | The source repository: its remote URL or absolute path. Compared as text. |
| `target` | yes | The remote/default branch the work integrates into, such as `origin/main`. |
| `checkout` | yes | Absolute path of the task checkout. |
| `branch` | yes | Short branch name, such as `task-a1`, without `refs/heads/`. |
| `base` | yes | Full base commit SHA, 40 or 64 hex digits. |
| `project_root` | yes | Absolute canonical runtime project root. |
| `work_root` | yes | Absolute physical work root. |
| `namespace` | yes | The record's own namespace UUID. |
| `prerequisites` | no | Prerequisite branch names the work starts from. |
| `integrated_as` | no | Full SHAs of the target commits that carry this task's work after a squash or rebase: the canonical result mapping. The integrator writes it. |
| `assigned_at` | no | Filled with the current time when absent. |

Any other key, a relative path, an abbreviated SHA, a branch name that Git would refuse, a value
starting with `-`, or a namespace other than the record's is refused as `invalid-request` before
anything is written. Paths are stored as given after normalization (`/a/./b/` becomes `/a/b`);
symbolic links are not resolved when storing, and readers compare checkouts by their resolved
real paths.

**History.** Sending a different assignment keeps the replaced one in `assignment_history`, with
a `replaced_at` stamp, and sending `null` removes the assignment the same way. Sending the stored
assignment back, with or without its `assigned_at`, changes nothing. `assignment_history` is
written only by the runtime: a `revise` or `transition` edit that changes it is refused.
`transition` never writes `assignment` either, and a new record from `capture` or a `transition`
with `new: true` drops both fields.

**Old records.** A record whose assignment is only a free-text note in its `body` stays valid.
`doctor` lists, under `storage.assignments`, the records with a valid assignment
(`structured`), the claimed or reported task records without one (`unstructured`), and the
records whose stored assignment this runtime would refuse (`invalid`, with the reason, also named
in `storage.limitations`). None of these makes `doctor` fail.

The assignment is outside the scope fingerprint, so writing or replacing it never invalidates
acceptance.

## `claims`

`claims` returns the live claims of the work root: a claim is live while the record has no
`result` and its lifecycle is neither `done` nor `cancelled`. Each entry names the `record`, its
`actor`, `coordinator`, `host`, `claimed_at`, `allowed_paths` and `lifecycle`.

Payload, all keys optional:

- `actor`: whose own claims do not count. Each entry gains `own`.
- `paths`: paths to check. The answer adds `conflicts`, one entry per path and conflicting
  record with the `holder` and the `held` scopes it overlaps, `checked` and `overlap`. Without
  `actor`, every live claim counts as another actor's.
- `root`: the absolute directory relative `paths` sit in. Each path is then also checked in its
  absolute form, so an integration claim over `/abs/integration/**` is caught.

The comparison is the one `claim` uses: normalized paths, equal or one a directory prefix of the
other. An overlap is data, not an error; the command answers `ok` either way.

### Optional pre-commit check

`scripts/session_flow/pre_commit_claims.py` is a sample Git pre-commit hook that asks `claims`
about the staged files, including deletions. It is never installed automatically. To use it in a
checkout, make `.git/hooks/pre-commit` (or the hook under `core.hooksPath`) an executable script:

```sh
#!/bin/sh
exec python3 /abs/path/to/scripts/session_flow/pre_commit_claims.py \
  --project-root /abs/path/to/canonical/runtime/project
```

- `SESSION_FLOW_ACTOR` names the committing session's claim actor. When it is unset, every live
  claim counts as another actor's, your own included, and the hook says so.
- By default it warns and the commit goes ahead. `--block` in the hook script, or
  `SESSION_FLOW_CLAIMS_HOOK=block`, stops a commit whose staged files overlap another actor's
  live claim. `SESSION_FLOW_ALLOW_CLAIMED=1` lets one such commit through with a warning, and
  `git commit --no-verify` skips every hook.
- It blocks only on a confirmed overlap. When the runtime cannot answer, it warns and the commit
  goes ahead.

A claim's relative paths are read against the runtime project root, so the hook also works in a
repository that holds the project in a subdirectory.

Limits: it only covers commits from a checkout with the hook installed, so edits from an editor
outside it stay unfenced until someone commits them there. `actor` is self-declared. Shared files
that sit outside every `allowed_paths` are never fenced, so a clash on such a file is not caught.
It runs once per commit, not on every edit, because reading every record takes seconds on slow
mounts.

## `integrated`

`integrated` checks whether a revision landed in a target, trying these checks cheapest first and
stopping at the first match:

1. `same-commit`: the revision is the target.
2. `ancestor`: the revision is an ancestor of the target.
3. `no-added-changes`: the revision adds nothing to its merge base with the target.
4. `trees-match`: the revision's tree is the target's tree.
5. `merge-adds-nothing`: `git merge-tree --write-tree` of the two leaves the target's tree.
   It needs Git 2.38 or newer; on older Git it is reported as skipped and the ladder goes on.
6. `squash-patch-id`: the revision's whole diff from the merge base has the `git patch-id` of one
   target commit since the merge base. The walk covers the newest 500 such commits; when none
   matches and more exist, the answer is `unknown`, never `false`.

Payload keys `repository` (absolute path of a checkout), `revision` and `target`. With `--seq`
and `--task`, they default to the task's `assignment.checkout`, `assignment.target` and
`result.evidence.revision`; values in the payload win. Fetch first: the command never fetches,
and it reports the target SHA it observed.

The answer has `status` (`integrated`, `not-integrated` or `unknown`), `integrated` (true, false
or null), `matched` (the check that matched), `revision` and `target` as full SHAs with the refs
as given, `commit` (the target commit a squash landed as, when `squash-patch-id` matched),
`checks` (each tried check with its outcome and reason), `skipped`, `walk`, `git_version`, and
`sources` (where each value came from). A `not-integrated` answer with a skipped check can be a
false negative, which only ever makes a caller refuse.

Known limit: patch-id matching finds a whole-branch squash, not cherry-picks of single commits.

## `workspaces`

`workspaces` lists the worktrees of every repository an assignment names (`git worktree list
--porcelain`), plus any repository in the payload's `repositories` list, and joins each with the
record whose `assignment.checkout` names it. When several records name one checkout, the one with
a live claim wins, then the latest assignment; the rest are in `other_records`. Per worktree it
reports the `branch`, `head`, `dirty` state (untracked files count, ignored ones do not),
`ahead` and `behind` against the target (from the payload's `target` or the assignment), the
`claim_holder`, `result_revision`, `head_matches_result`, the integration answer, and `flags`:

- `unassigned`: a linked worktree no record names.
- `head-moved-after-result`: HEAD differs from the recorded result revision.
- `branch-mismatch`: the checked-out branch differs from `assignment.branch`.
- `integrated`: the recorded revision is in the target.
- `ready-to-retire`: every `retire` gate passes.

`missing` lists assignments without a worktree (flag `assignment-without-worktree`), and
`unstructured` the claimed task records whose assignment is only a body note.

## `retire`

`retire` is a dry run that reports, for one source workspace, a verdict per gate. Name the task
with `--seq`/`--task`, or send `checkout` in the payload; `target` overrides the assignment's
target, and `actor` names who would retire it, whose own claims do not count. A task named together
with a `checkout` other than its assigned one is refused as `invalid-request`, because the task's
gates say nothing about another workspace. A target such as `release/1.0` protects both the local
branch of that name and branch `1.0`, since the name alone does not say whether `release` is a remote.

| Gate | Passes when |
|------|-------------|
| `integrated` | The passed result's `result.evidence.revision` is in the target, by `integrated`. |
| `unchanged` | The branch and the checkout's HEAD still equal that full SHA. A branch advanced after `record-result` refuses. |
| `clean` | No staged, unstaged or untracked files, and no merge, rebase, cherry-pick or revert in progress. |
| `not-protected` | The checkout is not the primary checkout, not bare, not locked, holds no other worktree and neither the runtime project root nor the work root, and its branch is not the target's branch. |
| `no-live-claim` | No live claim of another actor covers the checkout or a path inside it, no other record with a live claim is assigned to it, and the task's own claim is not live. |
| `recorded` | Integration was by `same-commit` or `ancestor`, or `assignment.integrated_as` records the mapping and names the commit a squash landed as. |

`verdict` is `ready` when every gate passes, `refuse` when one refuses, and `unknown` otherwise.
Only a `ready` report lists `commands`, each with `argv` and a shell-quoted `display`:

```sh
git -C <primary checkout> worktree remove <checkout>
git -C <primary checkout> update-ref -d refs/heads/<branch> <recorded-sha>
```

The second is a compare-and-swap: Git deletes the branch only if it still points at the recorded
SHA, so a branch that moved between the report and the deletion is kept.

The runtime never removes anything. Every report carries `dry_run: true`, `executes: false` and
an `authority` sentence saying the report grants none. A payload with `dry_run` other than
`true`, or any of `execute`, `apply`, `force`, `remove` or `delete`, is refused as
`invalid-request` before anything is read. The holder runs the commands as a separate step under
its own cleanup authority and the existing claim rules.

## Design decisions

- **The record format stays at 1.** `assignment` and `assignment_history` are optional metadata.
  A 3.4.0 runtime reads such a record, keeps both fields on every write and never rejects it; it
  also never validates them, so a `revise` through 3.4.0 can write an invalid assignment or
  rewrite the history. `doctor` on this version reports an invalid one. Raising the format
  version would have made 3.4.0 refuse every record.
- **`revise` writes the assignment** rather than a dedicated command: it already carries the
  expected revision, the lock and the commit, and the field needs only validation and history.
- **Values come through `--input`.** The new commands take no new options; the payload keeps the
  rule that no option carries free text.
- **No Git option injection.** Revisions must match a pattern that cannot start with `-` and are
  resolved once to full SHAs; later Git calls see only those. Paths reach Git only through `-C`.
  Diffs run with `--no-ext-diff --no-textconv`, `core.fsmonitor` is off, and
  `GIT_OPTIONAL_LOCKS=0` keeps `git status` from rewriting the index.
- **`merge-tree --write-tree` writes into a temporary object directory.** The repository's own
  objects are an alternate, so the merge can read them, and the directory is removed afterwards:
  the source repository is left byte-for-byte unchanged, which the tests check.
- **The hook learns the actor from `SESSION_FLOW_ACTOR`**, the simplest mechanism that works for
  terminals and agents alike. It fails towards warning: unset, it counts every claim.
- **One overlap rule.** `claims`, the hook and the `retire` gate use the live-claim test and path
  comparison that `claim` enforces, from the same code.
- The ladder follows worktrunk's integration checks, the status columns its `wt list`, and the
  gates and compare-and-swap deletion its `remove` (MIT OR Apache-2.0). Only the ideas are used;
  no code is copied.
