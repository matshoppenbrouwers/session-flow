# Code economy

Start with the behavior the code owes its callers. Trace the normal entry points and supported
inputs to observable results, including errors, side effects, their order, and compatibility with
existing data and callers. Identify the invariants and read the tests that cover them. Check for
existing primitives and callers outside the files in scope before deciding what can change.

Ask how you would implement that contract from scratch today. See if a more direct data
representation can remove redundant state, translations, or branches. Look for computation that
can be removed or performed once, and use existing code with the same contract. Check both direct
and indirect callers before dropping an apparently unused branch, parameter, export, or helper.

Trace one real input through the whole path. Which rules are repeated across declarations or
consumers? Which intermediate collections exist only to be scanned again? Count work per item,
per distinct key and per request. Before combining reads or streaming a result, check the last
item, duplicate keys, partial failures, ordering and side effects. Work that appears redundant
may detect an error or enforce a business rule.

Compare the clearest alternatives with the existing code. Read the resulting path from input to
output, including callers and any helper a reader now has to open. Extract a helper only when the
whole change reduces total reading or work, with one responsibility and a shared contract. Prefer
ordinary language constructs and clear names. Keep the existing code when the gain is cosmetic
or the simpler design would weaken a contract.

Use the smallest change that gets the benefit. Compare the relevant before and after measures,
such as states, branches, dependencies, indirection, or repeated work. If reporting size, give
changed files, lines added and removed, and net lines. Count edits against the pre-pass snapshot
and label estimates as such. Line count describes the change and carries no target.

Check the proposal against the original contracts and the project conventions. Use focused tests or
an equivalent check of observable behavior, including the edge cases the change touches. Record
what the check establishes and what remains uncertain.
