---
name: code-economy-auditor
description: >
  Use /code-economy-auditor for a standalone audit of files, directories, components or a cross-component question. Test simpler implementations in isolation and deliver a teaching report and any verified, unapplied patch.
---

# Code economy auditor

Open with one sentence saying what you will audit and what you will deliver. The audit stands alone and needs no session-flow setup or work item.

## Set up the audit

Resolve the user's files, directory, component or cross-component question to source paths and behavior to preserve. Read the applicable repository instructions and test guidance. Use [the code economy method](../../references/code-economy.md) to identify and evaluate opportunities. Follow [the audit workflow](references/workflow.md) for private isolation, baseline and scope inventory. Use the helper beside this skill following [the artifact instructions](references/artifacts.md) for supported local Git checkouts.

Base the audit on current working files, including uncommitted inputs, unless the user names another revision. Treat the audited checkout as read-only. Keep progress, code excerpts, logs, experiments and patch files in private storage outside it. Run tests and edit candidates only in isolated copies, with local fixtures and live effects disabled.

## Work through the inventory

Inventory the entire scope before prioritizing. Before choosing experiments, name the areas of every path: the distinct jobs in a large file and the jobs that several files share. Include declarations, data access, transformations and side effects. Check nearby implementations, callers and relevant local history for a simpler design. Work through every entry in independently verified batches and record a decision for each area. Checkpoint each batch with its coverage, evidence and next action so an interrupted audit can resume. Retain the original when no alternative earns its risks and costs.

Try at least two substantively different candidates per batch when feasible. Variants of a single query cover only that query. The other areas of the batch still need their own review. Compare each iteration with the baseline and the strongest competing option. Challenge the apparent gain with targeted differential checks, including observable behavior, project conventions, business rules and framework reachability. Get an independent challenge for consequential or uncertain changes when authorized delegation is available. Judge gains by what a maintainer has to read and what the program has to do. Count the cost of any new abstraction and use line counts as evidence, without a target.

## Verify and deliver

Rebuild and verify the combined recommendation against the original baseline. Confirm scope and freshness again. Deliver the dated Markdown [teaching report](references/report-template.md) and a separate verified, unapplied patch when there is a supported recommendation. A no-change audit delivers the report alone. Report partial coverage, failed or unavailable checks and reasons to retain code. Cite the private artifacts and give the smallest implementation and verification steps for a maintainer. Leave application for a separate implementation request. Use `/session-add-task` for follow-up only at the user's request.
