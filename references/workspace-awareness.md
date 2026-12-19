# Workspace awareness

The runtime records where each task's source work happens and can answer a read-only
question about it: whether a tested commit landed in the target (`integrated`). None of these commands writes a record, a ref, the index or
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
- The ladder follows worktrunk's integration checks (MIT OR Apache-2.0). Only the ideas are used;
  no code is copied.
