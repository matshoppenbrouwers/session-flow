# Code economy audit of [scope]

Use this structure for the private `YYYY-MM-DD-<scope>.md` report. Replace the sample fields with evidence for the audited project. Name what a maintainer would change or retain and the strongest reason in the opening paragraph.

## Scope and baseline

State the request, exact source roots, revision and baseline identity. Describe included uncommitted inputs, scope boundaries and the relationship between components where applicable. Link to the private inventory and progress records. Record sampled workloads, environments, baseline checks and known failures with command and result. Identify excluded or unavailable inputs and their effects on the verdict.

| Batch | Functional area and paths | Disposition | Evidence |
| --- | --- | --- | --- |
| batch | one planned area and its path | accepted, retained, blocked or outstanding | check and result or reason |
| same batch | another area of the same path | retained | simpler alternative considered and the constraint that rules it out |
| batch | shared area and the paths one policy covers | retained | the shared policy and the check that covers every path |

Give each planned area a row. A file with several areas has several rows. A simple file has one. Paths that share a decision share a row.

Coverage: [reviewed] of [inventory] paths and [decided] of [planned] areas, with [changed] changed, [retained] retained and [outstanding] outstanding.

Reconcile the scope totals with the private inventory and the planned areas. Show completed and outstanding counts. Describe the prerequisite and next action for any outstanding work.

## Comparison for [batch or whole audit]

Use one column per substantive iteration, including rejected candidates, so each has a complete set of metrics. Add further rewrite columns as needed. For a reviewed batch without a viable experiment, show the baseline and explain why it was retained. At the end, compare the actual aggregate snapshots in the same format, with the original baseline and the recommended result. Cite batch comparisons for experiments that were never an aggregate.

| Metric | Baseline | First rewrite | Further rewrite(s) | Recommended |
| --- | --- | --- | --- | --- |
| Changed files | count and paths | count and paths | count and paths | count and paths |
| Source lines (LOC) | absolute count | absolute count | absolute count | absolute count |
| Lines added | count | count | count | count |
| Lines removed | count | count | count | count |
| Net lines | added minus removed | added minus removed | added minus removed | added minus removed |
| Function lengths | lengths of affected functions | same measure | same measure | same measure |
| Function complexity | complexity measure or branch count | same measure | same measure | same measure |
| Data and state | shape, state or rule count | same measure | same measure | same measure |
| Control flow | branches or paths | same measure | same measure | same measure |
| Dependencies and indirection | imports, layers or calls | same measure | same measure | same measure |
| Computational work | operations, scans, calls or allocations per input | same measure | same measure | same measure |
| Benchmark | time, memory, or other relevant measured unit | same measure | same measure | same measure |
| Verification | tests run and passed, commands and evidence | same checks, counts and results | same checks, counts and results | same checks, counts and results |

Explain the counting rules for path and line inclusion and use comparable project formatting across snapshots. Use the same complexity measure per language where available. State the reference point for churn. Baseline churn relative to the original input is zero. Keep the tested code bytes as the patch basis. Link to evidence for each column. Label estimated operations and live or simulated benchmarks, and give the workload, samples and variation where applicable. Mark unavailable or irrelevant measures with the reason.

| Functional area | Baseline | First rewrite | Further rewrite(s) | Recommended | Savings |
| --- | --- | --- | --- | --- | --- |
| area | LOC | LOC and churn | LOC and churn | LOC and churn | baseline LOC minus recommended LOC |
| helper or growing area, when applicable | LOC | LOC and churn | LOC and churn | LOC and churn | negative value for growth |
| Total | sum | sums | sums | sums | sum of signed savings |

Assign each changed line once, including additions for extracted helpers and code growth elsewhere. Churn is lines added and removed. Savings are positive for reductions and negative for growth. Reconcile results against the metrics table for each iteration and the combined patch. Explain any improvement that comes at a cost elsewhere.

## Iteration [batch and iteration name]

Describe the candidate, its starting point, expected gain and the test that could disprove it. Cite the comparison column. State the decision and the trade-off that governed it. Include the reason to retain the original where it wins.

### Before and after

Include excerpts of the actual code with private path and line references. Choose enough context to show what the experiment changes. With no candidate, show the preserved code and explain the constraint. Restrict excerpts to the user's authorized private environment and omit sensitive material.

Before (`<baseline path>:<line>`)

```text
<original lines as written>
```

After (`<candidate path>:<line>`)

```text
<rewritten lines as tested>
```

### Lesson and evidence

Explain how the author can recognize the pattern elsewhere, when the same change would help, how to make it, and which constraints to recheck first. Cite an actual case that exercises those constraints and state any complexity that the proposed code deliberately keeps. For rejected alternatives, show the counterexample, extra cost or unresolved evidence. For an accepted change, record the strongest challenge and how the evidence answered it. Name the independent or second-pass review and any resulting change of mind.

## Combined verification and handoff

List the recommended batches, or explain why retaining the original is best. Report the aggregate metrics and functional area reconciliation above for the combined diff. Cite the exact combined checks and replay result, which baseline they used, and whether the source was current at delivery. Note remaining opportunities, limits of the checks and relevant coverage gaps.

Link to the separate, unapplied patch when available. For multiple roots, identify each patch's baseline and any order or integration dependencies. Give the maintainer the review order, necessary fixtures or local setup, and test commands to rerun before application. If a credible change could be verified only with a missing input, say what input and check are needed. Record any follow-up transferred at the user's request.
