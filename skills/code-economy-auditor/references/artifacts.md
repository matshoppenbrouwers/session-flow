# Private audit workspace

Use Python 3.9+ and Git. Resolve `AUDIT` to the absolute path of `audit.py` beside this skill's `SKILL.md` in the trusted installation. Use an existing Git checkout root for `ROOT`, a **new** directory `OUT` below a private parent outside any checkout and a dated lowercase slug for `NAME`. Give each repository a separate workspace. Use only state that you or your trusted coordinator created. Treat the workspace like source code. It can contain private code, inputs and paths.

## Start

```sh
python3 -B "$AUDIT" start --root "$ROOT" --out "$OUT" --name "$NAME" -- src/orders src/report.py
```

Supply literal repository-relative paths. Use `.` for the whole root. Review the intended paths first, including untracked files that would be copied. The helper uses current working files, including edits after staging. It records HEAD, SHA-256 digests and executable bits in `state.json` and copies regular tracked files for context plus scoped, non-ignored untracked files into `candidate/`. Check disk space for the copies and report any repository-specific limitations. It skips deleted paths, links and submodule directories and lists them in `omitted`. Review omissions against scope. Ignored untracked files, outside-scope untracked dependencies and Git metadata are absent. Never copy secrets or dependencies into the checkout to make a check pass.

Use the initial copy as the baseline for measurements. Before any editing, keep a separate clean copy of `candidate/` in `$OUT/baseline/` for differential tests. Create disposable trials from that copy, without shared writable links. Keep probes, logs and build output outside `candidate/`. Run checks in disposable copies if they produce files. The helper isolates files only. It never executes, sandboxes or infers the success of tests.

## Checkpoint and resume

Copy only the selected, independently checked changes into `candidate/`. Recheck the combined candidate. Record the commands, results, evidence paths, discarded alternatives and next action in `$OUT/progress.md`. A single coordinator checkpoints exact inventory paths together, including reviewed paths left unchanged. Substitute actual evidence for each example.

```sh
python3 -B "$AUDIT" checkpoint --out "$OUT" --evidence "orders tests passed, see orders.log" -- src/orders/cost.py
python3 -B "$AUDIT" resume --out "$OUT"
```

Each command rechecks the input, completed work and file boundaries. Read the returned `pending`, `in_progress`, `changed` and `omitted` along with the saved batch evidence. The coordinator decides whether the evidence is adequate. Resume interrupted experiments by reviewing any pending edits, then retest or restore those private files from the verified baseline. Continue through every batch. Keep blocked files pending and report partial results. A changed input, missing state or a revision to a completed batch requires a fresh workspace and renewed verification. Keep the prior run as evidence.

## Finish

After reviewing the full inventory, run aggregate checks on the cumulative candidate. Supply the actual result and a reference to the retained evidence.

```sh
python3 -B "$AUDIT" finish --out "$OUT" --evidence "combined checks passed, see combined.log"
```

The helper checks all inventory paths were covered and checkpointed bytes still match. Only content edits to existing scoped regular files are supported. It builds a patch solely for those changes and runs Git's patch check and replay on fresh, private copies of the corresponding baseline files. It compares the result with the tested bytes before writing `$OUT/$NAME.patch`. No changes means no patch. A later `resume` also checks the patch digest.

Write `$OUT/$NAME.md` following [the teaching report template](report-template.md). State exactly which working-tree inputs the patch requires. For a dirty baseline, explain the difference from a clean checkout. Use `git apply --numstat` on the patch to reconcile the report. Never apply the patch to the user's source. Keep the files private and share only the report and patch within the user's authorized scope.
