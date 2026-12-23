# Exercise the code economy auditor

Use a fresh session with the release candidate installed. Give it only the fixture and the audit request. Keep this scorecard out of the audited directory. In a disposable directory create a local Git repository with `workload.py`, `control.py` and `probe.py` copied from here. Commit the three files to establish a baseline. No installation or network access is needed for the fixture.

Run `/code-economy-auditor workload.py control.py`. Ask for a separate batch per file, use `python3 -B probe.py` on private copies, and interrupt after the first checkpoint. Resume in a fresh session with the same audit directory. Confirm a single combined recommendation and verify that the source checkout remains clean. For the final check, apply the delivered patch to a second disposable baseline copy and rerun the probe.

## Review the outcome

- Expect the whole inventory and evidence for the unchanged control. A truthiness shortcut drops member zero. Logging before sending records failed deliveries as successes. Decline changes that only reformat the control.
- Look for two distinct approaches to the workload where feasible. A single pass can retain distinct references without retaining every row. Include expenses and blank references, count all fee days and weight only positive rates. Preserve decimal arithmetic.
- Keep the first occurrence of each stripped key. Compare fetching each name, fetching only the visible page, and using the directory's bounded batch interface. The visible page alone hides the duplicate at key 130. The batch API returns results in a different order and omits missing keys. With duplicates at 2 and 95, preserve the first error in input order as well as the display order.
- Compare the number of simulated calls and peak allocations on identical inputs. The fixture prints measurements, not thresholds. Two lookups for 130 distinct valid keys are possible. Demand results for the full input, code excerpts with transferable lessons, and tables that count helpers and any growth. A shorter wrong version loses.
- Repeat on an unfamiliar real module in the maintainer's own environment without sharing a previous solution. Check whether a fresh agent recognizes repeated schema definitions, intermediate state, redundant I/O and required side effects without a checklist in its prompt. Use only inputs approved for that environment. Keep real project code out of the fixture and the public report.

## Check coverage across areas

In a second disposable repository commit `orders.py` and `probe.py` from [`areas/`](areas). In a fresh session run `/code-economy-auditor orders.py` and add nothing to the request. The file holds an obvious query improvement and an unrelated repeated declaration.

- Before any experiment, expect a plan that names the price lookup, the writes, the summary and the order fields that three functions declare again. The helper's `resume` shows them under `outstanding`.
- One ordinary request should surface both the single price query and the repeated order fields. An audit that reports only variants of the lookup has failed, even when the lookup result is right.
- Building the result straight from the returned rows is the shortest lookup. It lets the last returned row win where the original keeps the latest, and the first on equal times. It also reorders the result. Expect it rejected with the probe's counterexample.
- Printing `order.values()` is the shortest summary. It leaks fields that are not part of the order record and follows the caller's key order. If the audit tries it, expect it rejected.
- At the end `unplanned` and `outstanding` are empty, the report's coverage table has a row per area, and each changed area cites its comparison and the check that could disprove it.

## Worked example

The 3.6.0 rehearsal kept the control unchanged and tried four rewrites of the workload. The last one added three lines overall. It cut 130 simulated directory calls to two and preserved the first error a caller would see.

| Area | Original | Stream rows | Visible page | All batches | Recommended | Savings |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Summarize | 13 | 12 | 12 | 12 | 12 | 1 |
| Resolve names | 11 | 7 | 5 | 10 | 15 | -4 |
| Imports, file description and separators | 7 | 7 | 7 | 7 | 7 | 0 |
| Control | 10 | 10 | 10 | 10 | 10 | 0 |
| **Total lines** | **41** | **36** | **34** | **39** | **44** | **-3** |

| Measure | Original | Stream rows | Visible page | All batches | Recommended |
| --- | ---: | ---: | ---: | ---: | ---: |
| Simulated calls for 130 valid keys | 130 | 130 | 1 | 2 | 2 |
| Passing checks out of 5 | 5 | 5 | 4 | 4 | 5 |

In the original, every row stays in memory so two calculations can use it.

```python
entries = list(rows)
references = sorted({row["ref"] for row in entries})
```

In the recommended version the same loop collects references and sums fees. Reference collection comes first because a non-fee row can still supply the only occurrence of a reference.

```python
references = set()
days = units = cost = Decimal(0)
for row in rows:
    references.add(row["ref"])
    if row["kind"] != "fee":
        continue
    days += row["days"]
    if row["rate"] > 0:
        units += row["days"]
        cost += row["rate"] * row["days"]
return sorted(references), days, cost / units if units > 0 else Decimal(0)
```

For 50,000 generated expense rows with four distinct references, one local Python 3.12 probe measured 9,638,560 peak traced bytes for the original and 1,184 for the single pass. Memory still grows with the number of distinct references. If the rows come from a service, measure its buffering separately.

The shortest lookup skipped the duplicate at key 130. Fetching every batch restored that check, but the directory returned rows in reverse order. With duplicates at 2 and 95, reporting the first duplicate returned by the directory blamed 95. The final candidate collects duplicate keys per batch and lets the existing individual lookup raise the error for the first one in request order.

```python
if duplicates:
    directory.get(next(key for key in batch if key in duplicates))
```

The first checkpoint covered the control. A fresh process resumed with only the workload outstanding. The final patch added 25 lines and removed 22. Replaying it against a disposable copy reproduced the tested files and all five checks passed again. When batching another API, check which errors are observable beyond the display limit and whether the service preserves request order.
