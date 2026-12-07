# Sequence Grammar

`SEQUENCE.md` is **generated output**. `session-flow.py render` writes it from the work root, and
nothing else writes it. This document describes what the runtime emits, so that a reader — a person,
session-scribe's flows, the ops portfolio script — can parse a line and know which record field it
came from.

It is not an input format. To change an entry, change the work item through the runtime
([work-item-contract.md](work-item-contract.md)); anything typed into the generated file is lost at
the next `render` and was never read in between. Hand-editing is not a supported path, and there is
no second one to fall back to.

## The marker table

The sequence is a flat list of one-line entries in stored display order, one per open work item:

```
- [ ] SEQ-007 P2: Add rate limiting to the API → work/seq-007/tasks/_index.md
```

| Token | Emitted for |
|-------|-------------|
| `[ ]` | Lifecycle `captured`, `accepted`, `active`, or `blocked` |
| `SEQ-NNN` | The record's immutable `seq` |
| `P1`/`P2`/`P3` | Its `priority`; entries sort by `order`, then identity |
| `[auto]` (after the priority) | `provenance.auto` — a skill enqueued it, not the user |
| ` (acceptance stale)` (after the title, before any ` ⇄ `) | Lifecycle `accepted` or `active`, with an acceptance block that no longer names the current scope fingerprint |
| ` ⇄ <url>` (before the trailing token) | One `annotations` entry: this item and that external item are the same work |
| ` → <link>` (trailing) | `links.breakdown`, plus `#anchor` when the link carries one. Whatever the record holds: the item's own task view, or a historical path preserved by import |
| `(needs breakdown)` (trailing) | `needs_breakdown`, when no breakdown link exists |

Comment lines beneath an entry are the record's `notes`, re-emitted in order.

**Open items first, then parked ones.** Open items are listed in stored display order. Items whose
lifecycle is `deferred` follow under a closing `## Parked` heading, marked `[DEFERRED]` with their
comment lines, so work kept for later stays visible but apart; the heading appears only when such an
item exists. Items whose lifecycle is `done` or `cancelled` keep their records, task views and
identities, but `render` leaves them out of the sequence along with their comment lines; read their
lifecycle with `show`. Import still reads `[x]` as `done` and `[DEFERRED]` as `deferred` in a
pre-import sequence; its round-trip check compares every entry, including those omitted from the
generated view. Reopening a deferred item moves it back among the open items in its stored display
order.

**The open marker is lossy, deliberately.** `captured`, `accepted`, `active`, and `blocked` all
render `[ ]`, so an open checkbox tells you an item is not finished and nothing more. It is not
eligibility: capture grants no implementation permission, and a breakdown link confers none either.
`select` is what answers whether an item can be worked, and it returns the reasons with the answer.

## One trailing status token

`render` emits at most one trailing token — the ` → <link>` or the `(needs breakdown)` marker, never
both and never a third species.

An external reader parses an entry by stripping exactly one trailing token and reading the ` ⇄ `
annotations from the tail of what remains. A second, unknown tag would block that strip and hide
every annotation behind it. That is why nothing else goes at the end of a line, and why a note is
emitted as a comment line below the entry rather than appended to it.

Position is load-bearing in both directions: an annotation after the link would make the link path
unresolvable, and an annotation after the trailing token would be unfindable. Both resolve to one
rule the renderer follows — annotations go immediately before the trailing token, or at end of line
when the entry has neither.

## The ` (acceptance stale)` marker

` (acceptance stale)` says an `accepted` or `active` item was accepted for a scope it no longer has,
so dependent work is blocked until it is accepted again. It follows the title:

```
- [ ] SEQ-012 P2 [auto]: Rename the export flag (acceptance stale) ⇄ https://github.com/o/r/issues/9 → work/seq-012/tasks/_index.md
```

It is not a trailing token. It sits before any annotations and the trailing token, so the
one-trailing-token rule above is unchanged and a reader that strips one trailing token and reads the
annotations from the tail still parses the line. The marker is absent when acceptance applies, when
the record carries no acceptance block, and for every other lifecycle. The task view marks the same
state in the lifecycle cell as `accepted (stale)` or `active (stale)`.

## The ` ⇄ <url>` source key

` ⇄ <url>` records that this entry and that external item are the same work. Zero or more per line,
each dispatched on its hostname by whoever reads it, never on position.

**Why it is emitted.** A second importer must be able to see the item is already tracked.
session-scribe's `/scribe-pull` imports GitHub issues and excludes any candidate whose URL already
appears as an annotation; without the key it imports the issue a second time under a second
identity, after which the mirror files a third item for the duplicate. Reading the key therefore
comes before capturing: a capture path that knows a URL greps the existing annotations before
allocating identity, and treats a hit as already-captured work. The record keeps the same fact as
`source` and `capture_id`; the view carries it for readers that have only the file.

**Titles are not a fallback.** Capture rewrites a raw issue title into task phrasing, so an entry's
title never matches its source's, and near-matches across unrelated entries do. No URL, no dedup —
which is why a caller that knows the URL must pass it, and why nobody may invent one to fill the
slot.

## The `[auto]` marker

`[auto]`, rendered immediately after the priority, says a skill captured the entry on the user's
behalf rather than the user asking for it:

```
- [ ] SEQ-011 P3 [auto]: Retry failed webhook deliveries → work/seq-011/tasks/_index.md
```

Nothing else about the entry changes. The marker exists so an unattended capture is visible as one:
it is the veto handle that buys propose-don't-execute without asking the user to approve every item
up front. It records provenance and is never authority — an `[auto]` item is as unexecutable as any
other captured item until an authority accepts it.

Consumers: `select` never lets `[auto]` outrank a manual item of the same priority; `/session-groom`
grooms marked items normally but reports them separately; `/session-status` counts them.

## `[DEFERRED]` and identities that are never reused

`[DEFERRED]` in a pre-import sequence retires an item without doing it. Generated sequences list
deferred items under `## Parked` and omit cancelled ones; either way their identities stay taken. Nothing is ever reused,
including the identity of a reservation whose operation crashed.

Allocation does not read this file. The runtime reserves the next `SEQ` under the work-root lock,
against the retained item directories, the `.state/tombstones` index and the item directories on
every other ref of the repository, and writes the reservation durably before the record exists.
Scanning the sequence view for the highest identity is not how an id is minted and would miss a
reservation that has not rendered yet.

The lock and the index belong to one clone. A namespace bound to an identity registry also takes
each identity through one ref on a shared remote, so two clones that have not seen each other's
commits cannot hold the same one, and a reservation fails with `allocation-unavailable` when that
remote cannot be reached ([runtime-integration.md](runtime-integration.md), Identity allocation
across clones).

## Coordination: one root, one coordinator

The generated view has no coordination role. It is the work root that is coordinated, and the
contract is this:

- **One authoritative local root, one coordinator at a time.** Several agents may execute
  independent tasks, but every state transition is serialized through the root lock.
- **The lock is a directory,** `.state/lock/`, taken by exclusive creation and owned by a recorded
  host, coordinator, pid, and token. Only the matching token releases it.
- **An expired timestamp never releases a lock.** Recovery inspects owner liveness and the actual
  state before an explicit takeover, and a takeover refuses while prepared operations remain — run
  `reconcile` first.
- **Every mutation is journalled.** A prepared operation records before/after content hashes, the
  records are replaced, the operation is marked applied, the views are regenerated, and the work
  root is committed. Retrying an applied operation returns its prior result; reusing its id with a
  different payload fails. A crash leaves a reconcilable operation, never an instruction to repeat
  its effects.
- **The lock serializes participating local writers only.** It cannot stop another permitted tool,
  or an editor on the Windows side, from writing into the work root — one more reason a hand edit to
  a generated file is not an input. Network or cloud-synchronized roots, editing one root from
  another operating system, and multi-host mutation are unsupported
  ([runtime-integration.md](runtime-integration.md)).

## HTML comments for everything else

Anything that does not fit on the entry line is emitted below it as an HTML comment, from the
record's `notes`:

```
<!-- session-flow: SEQ-NNN escalated to research-design YYYY-MM-DD -->
```

Comment lines are invisible to every `SEQUENCE.md` parser, so a note costs a reader nothing and a
parser nothing. The escalation line above is the format `/session-groom` writes into the record and
reads back from the view: an item carrying that note is waiting on a research-design session and is
skipped by the next groom pass. A comment typed straight into the generated file is not a note — it
disappears at the next `render`.
