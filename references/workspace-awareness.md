# Workspace awareness

The runtime records where each task's source work happens in a structured `assignment` on
the task record. It supports the procedure in [Task workspaces and Git handoff](git-workflow.md)
and does not replace its authority rules.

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
