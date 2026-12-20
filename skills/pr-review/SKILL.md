---
name: pr-review
description: >-
  Reviews Ballerina Nutcracker PRs (ballerina-nutcracker/ballerina). Starts with
  what the fix is, example Ballerina code, and a point-form implementation summary,
  then Conventional Commits, no Co-authored-by / AI authors, Go quality, unused
  code, Codecov gaps, skips concerns already raised by humans/CodeRabbit/bots,
  optional jBallerina parity against a local ballerina-lang clone, plus
  companion checklists for stdlib and language server PRs. Use when the
  user pastes a GitHub PR URL for ballerina-nutcracker/ballerina, asks to review
  a Nutcracker PR, or mentions nutcracker PR review / codecov / coderabbit on that repo.
---

# Ballerina Nutcracker PR Review

## Runner

Review rounds run in a Claude Code cloud session set up by `skills/pre-pr-review/references/cloud-round.md`; an interactive local review uses the same rules. Do **not** use CI, Codecov or other bots as the review runner.

- Checkout and build/test in the session's Nutcracker clone (or a `git worktree` under `/tmp`).
- Use the session's `gh`, `go`, `bal`, and its jBallerina source clone.
- Deliver the report in chat only. Do **not** post GitHub comments unless the user explicitly asks.

Local roots:

| Role | Path |
|------|------|
| Nutcracker (Go) | this repo's root (`git rev-parse --show-toplevel`) |
| jBallerina source | `$JBALLERINA_SRC`, a local clone of `ballerina-platform/ballerina-lang` (ask the user for the path if unset) |
| jBallerina CLI | `bal` on PATH (`bal run` / `bal build`) |
| Review tooling | `$TOOLS`, the ballerina-nutcracker-review checkout (scripts under `$TOOLS/skills/*/scripts/`) |

Repo rules: read `AGENTS.md`, `CONTRIBUTING.md` and `doc/guides/CODING_STYLE.md` in the Nutcracker root before judging style/tests. Corpus layout, naming and golden rules live in `.agents/skills/manage-corpus-tests/SKILL.md`; subset doc rules in `.agents/skills/filling-subset-doc/SKILL.md`.

Deliver the report using [output-template.md](output-template.md).

## Trigger

When the user gives `https://github.com/ballerina-nutcracker/ballerina/pull/<N>` (or equivalent), run the full workflow below immediately. Do not ask whether to review.

## Workflow

Copy and track:

```
Review progress:
- [ ] 0. Mergeability gate — conflicts with its base? stop and report only the conflict
- [ ] 1. Fetch PR metadata + checkout
- [ ] 2. Initial understanding (fix / example .bal / impl summary) — write this first in the report
- [ ] 3. Commits / authors / trailers
- [ ] 4. Diff + design review (approach, root-cause design checks, security, agent failure modes, unnecessary / large comments (`check_comment_blocks.py`), names)
- [ ] 5. Go validation + data races (static review and `-race`)
- [ ] 6. Unused / unneeded files, unused and test-only symbols, license headers (`check_license_headers.py`), duplicate tests, test locations, skip-list entries (issue open + test still fails)
- [ ] 7. Subset doc updated for support / restriction / deviation changes
- [ ] 8. Codecov coverage gaps
- [ ] 9. Prior review overlap (skip duplicates)
- [ ] 10. jBallerina parity (if needed)
- [ ] 11. Write full report (template)
```

### 0. Mergeability gate

Before any review work, check that the PR merges cleanly into its base:

```bash
gh pr view "$PR" --repo ballerina-nutcracker/ballerina --json mergeable,mergeStateStatus,baseRefName,headRefOid
```

`mergeable` can be `UNKNOWN` right after a push; confirm locally with `git merge-tree --write-tree <base> <head>` (non-zero exit = conflict). For a stacked PR, check against its base branch, and also note if the stack conflicts with main.

If it conflicts: **stop**. Don't review, don't run tests, don't post findings or update an existing summary with new findings. The whole report (and, when posting, the only comment) is a short conflict note: the conflicting files, the base commit(s) it conflicts with, and "please rebase; full review once it merges cleanly". Re-run the full review after the author rebases.

### 1. Fetch PR metadata + checkout

```bash
PR=<N>
REPO=ballerina-nutcracker/ballerina
ROOT=$(git rev-parse --show-toplevel)

gh pr view "$PR" --repo "$REPO" --json title,body,author,baseRefName,headRefName,commits,files,url,labels,isDraft
gh pr diff "$PR" --repo "$REPO"
gh api "repos/$REPO/pulls/$PR/comments" --paginate
gh api "repos/$REPO/issues/$PR/comments" --paginate
gh api "repos/$REPO/pulls/$PR/reviews" --paginate
```

Skip the PR if it is a draft or carries a "don't merge" label.

Prefer reviewing in `$ROOT` (fetch PR branch with `gh pr checkout` into a worktree if the main tree is dirty). If the chat workspace is already a PR checkout of that repo, use it.

### 2. Initial understanding (do this before issue hunting)

After reading the PR title, body, and diff, produce the **Initial understanding** block first in the report (before verdict / findings). Required contents:

1. **What is the fix** — 2–4 sentences: problem being solved, user-visible / language / runtime effect, and why this change exists (link issue if present).
2. **Example Ballerina code** — a short, runnable-looking `.bal` snippet that shows the behavior this PR enables or fixes. Prefer:
   - A corpus test added/changed in the PR, trimmed to the essential lines, or
   - A minimal illustrative example derived from the diff
   - Label expected output / error / panic when relevant (`@output`, compile error, etc.)
3. **Implementation summary** — point form only (bullets), covering the main pipeline touchpoints, e.g.:
   - Which stages / packages changed (parser, AST, semantics, BIR, runtime, stdlib, …)
   - Key types / functions / control-flow changes
   - Tests added (corpus paths)
   - Notable non-goals or follow-ups called out in the PR

Do not skip this section for “small” PRs; shorten it instead.

For language server PRs (`ls/`), item 2 is an example LSP exchange instead of `.bal` code; see [ls-review.md](ls-review.md).

### 3. Commits / authors / trailers

For every non-merge commit on the PR:

1. **Conventional Commits** — CI (`lint-pr.yml`) runs `.github/scripts/validate_commits.py` on the PR title and every non-merge commit, and `fixup!`/`squash!` subjects fail it too. Don't re-run it or raise what it reports. Until #1992 is on main, that workflow ends in `startup_failure` and validates nothing: run `$TOOLS/skills/pr-review/scripts/check_commit_trailers.py <base> --pr <N> --conventional` and raise its `SUBJECT`/`PR-TITLE` hits as Commit/PR findings. Once it is on main, a queued or missing `Validate PR Title`/`Validate Commit Messages` check (a first-time contributor's run waits for approval) is not a pass.
2. **Atomic commits, no unsquashed corrections** — each commit is one coherent change with its tests and docs; flag commits that mix unrelated changes. Each commit builds on its own (AGENTS.md; every merge method can land commits as-is): for a PR with more than one commit, run `git rebase -x 'go build $(go list -m -f "{{.Dir}}/...")' <merge-base>` in your worktree (a plain `go build ./...` at the root builds only the root module and skips `cli` and the other workspace modules); a commit that doesn't build is a PR-level finding naming the SHA
   - A correction does not need a `fixup!` subject to be one. For each ordinary commit, check whether it corrects an earlier commit **on the same PR** by the same author: it touches the same files or symbols and its subject fixes, narrows, reverts or rewords what that commit added (e.g. `fix(x): reset the alias budget for each document` after `fix(x): bound nesting and aliases`; `docs(x): drop the trailing space…` after a `docs(x)` commit). Flag each as an unsquashed correction naming the target SHA (AGENTS.md: `git commit --fixup=<target>`, autosquash before merge). Commits made in reply to review findings, including ours, count. On a re-review, check the commits added since the last round.
3. **No Co-authored-by, no AI authorship, PR author only** (team policy, not a repo rule; **Important, blocks merge**) — every commit must be authored by the human who opened the PR. Fail any commit whose message contains `Co-authored-by:` (any co-author, including bots, except the reviewer's own noreply address, which GitHub adds when the author commits our suggestion), any trailer or body line naming an AI tool (Claude, Cursor, Codex, Copilot, …), or whose GitHub author isn't the PR's author.
   Run `python3 "$TOOLS/skills/pr-review/scripts/check_commit_trailers.py" <base> --pr <N>` for rules 3 and 4: trailers are in the commit body, which the Conventional Commits validator never reads (missed on #1508, where one commit carried `Co-Authored-By: Claude`).
4. **No AI agent author** (team policy, as above) — flag if author/committer name or email matches AI tooling, e.g.:
   - `cursor`, `copilot`, `chatgpt`, `openai`, `anthropic`, `claude`, `gemini`, `devtools@`, `noreply` AI bots
   - Trailers like `Generated-by:`, `Assisted-by:`, `Signed-off-by: Cursor`, `Co-authored-by: Cursor`, `GPT`, `Claude`
   - Commit body claiming the change was generated by an AI agent
5. **Type matches behaviour** — a `refactor`/`perf`/`test` commit or PR title whose change alters accepted programs, diagnostics or runtime behaviour should be `fix`/`feat` (Commit/PR finding; see step 7, #1201)
6. **PR body follows the template** (`.github/pull_request_template.md`; the root `pull_request_template.md` is a stale copy, ignore it). Run `$TOOLS/skills/pr-review/scripts/check_pr_body.py <PR number>` and raise what it reports as one PR-level Commit/PR finding; it checks the sections, the issue line (a `Fixes` naming an already-closed issue is `CLOSED`), the ticked boxes against the diff, backticked paths the PR doesn't add or change (`PATH`: read each, since a body may name an unchanged file on purpose), test counts the body gives for a named test file that differ from the file at head, or from the tests the PR adds for a count of new tests (`COUNT`: parametrized cases and subtests aren't counted, so read the file first), case counts for a named `.bal` fixture that differ from its `@output` markers (`CASES`), and links pinned to a commit outside the PR and main or to a path missing at head (`LINK`), so only judge what it can't (whether Purpose and Approach describe this PR): Purpose and Approach are filled in; the `Fixes #<Issue Number>` placeholder is replaced or removed with a reason; each ticked checkbox matches the diff (subset doc ticked but no `doc/lang/subset<N>.md` change; corpus tests ticked but none added). Each mismatch is a PR-level Nit.
   Before agreeing with a body that says no issue exists, or before raising NO-ISSUE, search open and closed issues for one that already tracks the change. Search issue bodies as well as titles (`gh api 'search/issues?q=repo:ballerina-nutcracker/ballerina+is:issue+<terms>+in:title,body'`) with two or three term sets: the user-visible symptom, and the component, file or command. Open every issue CodeRabbit's walkthrough lists under "Possibly related issues" too. An open issue that lists this fix, even as one item among several, makes the body's line a Commit/PR finding: `Part of #N` when the issue has other open items, `Fixes #N` when this PR closes all of it. An issue in the same area about a different problem is not a finding (#1766: the body said none existed, but #1485's first item was this fix)

Report each violation with SHA + subject. When posting, commit, PR title and PR body problems (including a missing issue-closing keyword such as `Fixes #N`) are PR-level findings (`"anchor": "pr"`), counted in the summary status line — never plain summary bullets, and never file comments on an unrelated file.

### 4. Diff + design review

**Base check, before any finding is posted:** confirm the problem is introduced by the PR. Run the repro, or read the code, on the base as well. If the same problem exists on main, it is pre-existing. Report it under pre-existing issues in the chat report, with a repro, its output on main and a duplicate search, so it is filed as an issue (an existing issue gets a comment only if the repro adds a case). Don't post it as a PR finding, even when the PR moved, renamed, re-indented or restructured the code so that the lines show up in the diff.

The base check doesn't apply to the behaviour the PR sets out to add or fix (its title, its body's goals, its linked issue, and the subset doc entries it edits). A gap there is a PR finding even when the base fails the same way. Whatever a new feature or fix gets wrong usually also fails on the base, because the base never had the feature or fix. Only problems outside that scope are pre-existing. Anything the body explicitly leaves out (a non-goal, or a known remaining gap it says main already has) is outside that scope too, even where the title would cover it: it goes to an issue, not on the PR. **Boundary probes** (nil-lifted operands) and **A form that starts compiling** are cases of this rule.

**Out of scope never goes on the PR.** Anything the PR didn't introduce (a pre-existing bug, a gap in a clause or position the PR doesn't touch, a looser check elsewhere that lets a test pass) becomes an issue, never a PR comment: not an inline finding, not a `summary.items` entry, and not a "related" or "FYI" sentence inside an in-scope finding. When an in-scope finding has an out-of-scope cause (e.g. a fixture that passes only because of a pre-existing bug), the comment states the in-scope problem and fix only; the cause goes to its issue.

Findings the PR does introduce are still worth raising even if the author may reject them. A Nit the author declines is resolved with a reply.

**Relaxed checks.** When the PR removes or loosens a check (a rejection, a validation, a lenient or permissive mode, a wider set of accepted input), or a fix you suggest would, prototype it and probe it with the malformed inputs the old check rejected. If any of them now passes, the finding (or your suggested fix) names what has to check those inputs instead; never prescribe a relaxation on its own.

**Suggested fixes.** Any code you put in a suggestion is prototyped and run before posting, not only design-level fixes. When it changes an algorithm (ordering, scheduling, interval or lane assignment, matching), probe ties and touching boundaries between unrelated items, and compare output quality before and after (counts, sizes, order) on the same inputs, not just test pass/fail. When it adds an exception or special case to an existing rule (for one method, status, type or mode), probe the cases the rule already excludes, which the new branch may now reach first, and an input that can take both the new path and the old one (e.g. a handler that serves both kinds), and check that the two still agree. A fix that makes any of those measures worse isn't suggested as is: look for a variant that fixes the bug without the cost, and only if none exists, post it with the cost measured in the body. Check each suggestion the way the author will apply it: a suggested test or test case must fail with the fix reverted or mutated (a value that passes either way is a blind test); a suggested `t.Parallel()` must pass `go test -race -count=50 -parallel 16` on its package; and a suggested new corpus case includes its regenerated golden lines as a second suggestion on the golden file, since applying the `.bal` suggestion alone fails CI. A suggestion never adds a test or appends a case to a released subset, since doing so is itself blocking (Test locations). To cover what a released fixture misses, suggest a new fixture in the open subset; edit an existing released case in place only where Test locations allows it. When the failure a suggestion fixes shows on only one OS (a Windows-only or macOS-only CI job), check the fix against that OS's rules, not your host's: what counts as an absolute path there (`filepath.IsAbs`; on Windows a rooted path without a volume is not absolute), separators, case, line endings, open-file locking. If you can't run it on that OS, trace each value the fix changes through that OS's rules, and say in the body what stays unverified there. Wording you suggest for a doc entry or comment gets the same check: list each syntactic form the sentence covers (each variant of the construct it names, and each optional keyword, clause or annotation that changes the result), probe the claim on each, and narrow the sentence to the forms it holds for.

#### Boundary probes

For each size, length, count or index the PR reads from a type or input, run the boundaries, not just the happy path:

- Closed lists and tuples at length **0**, 1 and the declared length, and input that is shorter and longer than the type, each with projection (or the equivalent option) on and off.
- Empty collections, empty strings and empty documents as input and as output.
- A bound the PR adds on one side: also try past the other side (e.g. a negative value when only `> max` is checked).
- A check the PR adds over a caller-supplied list (an allow-list, required members, "all of these or none"): also pass the same entry more than once, since a count of matches isn't a count of distinct members. Example (#1704): one TLS 1.3 cipher suite listed three times passed the all-three-or-none check.
- Every guard like `n > 0`, `len(x) >= 1` or `size != -1` is a candidate bug: find what happens to the excluded value (here `0`) and check it against jBallerina. Example (#1422): `rowShapeOf` recorded a closed array's size only when `FixedLength() > 0`, so `int[0]` from `[1]` became an open array of `never` and failed instead of projecting to `[]`.
- Operator and expression typing: when the PR changes the static type of an operator's or expression's result, also probe nil-lifted operands (`T?`, including one that is `()` at runtime). Per the spec's nil lifting, the result type is the lifted operator's result type plus `()`: check the PR gives that type and not a narrower one (e.g. a singleton carried over from the non-nil operand). A gap the base also has is still in scope when the PR's title, body or linked issue says it fixes this operator's result typing: raise it as a finding, not as out-of-scope.

#### Commands that write files

When the PR adds or changes a CLI command that writes reports, caches, rerun data or other files, a single run from a clean directory isn't enough:

- **State across runs.** Run the command twice in the same project with different selections. Make the second one match nothing (a filter naming no test, an empty group). Check that the second run's output files describe only that run, and compare them with jBallerina's after the same two commands. Example (#1508): `bal test --test-report --tests missing` printed `No tests found` but republished the earlier run's passing test, because the early return left `module_status.json` in place.
- **Output-location flags.** List every place the command builds an output path (`rg 'TargetDir|filepath.Join'` in the new code). Each one must use the resolved location from flags like `--target-dir`, including flags the command already accepted before the PR. Probe with a non-default value and check that no file lands in the default directory. Example (#1508): `--target-dir` reached the build options, but reports, module status and rerun data were still written under `<project>/target`.

#### Shared state, input forms and ordering

Apply each bullet only when its trigger is in the diff. Probe on the PR head and compare with jBallerina (`bal`) and, for behaviour that existed before, with the base. A difference jBallerina shares is a note, not a finding; a difference the spec doesn't settle is a `verify` question (step 10, 4a).

- **Existing options in shared code.** Trigger: new code in a path several commands share (compilation, package loading, runtime start) reads an option or setting that already existed, and the read changes which code or files are compiled or run. List every place that can set it (each command's flags, `Ballerina.toml`, defaults) and every command that goes through that path, and run those commands with each setting. An output change from the base that the PR doesn't explain is a regression.
- **New keying or filtering by identity.** Trigger: new logic keys state, caches, lookups or filters by an identity made of parts (org, package, module, version). Probe identities that collide when one part is dropped, and references that cross a package boundary.
- **Values read from syntax.** Trigger: code reads a value by matching syntax node kinds or source text instead of from the resolved type or symbol, outside code whose job is syntax (parser, formatter, syntax tree). Probe every expression form the grammar allows at that position, including references that resolve through symbols or imports.
- **New grammar or flag syntax with optional parts.** Trigger: the PR adds a pattern, grammar rule or flag syntax whose parts are optional. Cross the parts with each other instead of testing each alone, and check how the result treats relationships between matched and unmatched items.
- **A form that starts compiling.** Trigger: the PR makes a form compile that the base rejected, reported as unimplemented or hit an internal error on, and another form of the same construct, or a construct the spec puts under the same rules, already compiles. Find where each compiler stage handles the existing form, including in files the PR doesn't touch, and list every error those places can report. Break each of those rules in the new form, and for each also run a valid program close to it, since a check can reject too much, unless the spec gives the two forms different rules. An error only the existing form reports, or a valid program only the new form rejects, is a finding on this PR, even though the base never compiled the new form. A rule neither form enforces, or one the base already skips for other forms that the same code handles, is pre-existing. Report the tally in `summary.checked` (e.g. `existing form's errors 9/9`).
- **User-visible order in a port.** Trigger: new code sequences work whose order a user can observe (output, side effects, pass/fail) and claims to match jBallerina. List each ordering choice the jBallerina implementation makes, including after a failure, and compare each with the PR.
- **Speculative work.** Trigger: the PR adds or changes code that tries something and may throw the result away (a trial resolution, a dry run, a snapshot, a retry on a copy). List every method or hook the attempt overrides, from the code rather than from the PR description, and mark each one that stores nothing, returns a zero value or forwards to shared state. For each marked one, search for every reader of the value it skips and write a program that reaches that reader inside an attempt (a value set earlier in the same attempt and read later in it, not only at its end). Also check that a discarded attempt leaves nothing behind and that anything it stores outside the attempt is complete. Run each program with and without the attempt; a result that differs is a finding, and a skipped value whose readers you couldn't reach is reported as checked, not as safe.
- **Type relations during type definition.** Trigger: the type resolver gains a subtype, emptiness or other type-relation check, or the PR makes an existing one reachable while type definitions are still being built. Probe it with a recursive type that reaches the check through itself (a record, union, xml or object member that refers back to the enclosing type); the check must go through the resolver's deferred path instead of running on a definition that isn't finished.
- **Folded values.** Trigger: the PR evaluates or folds an expression at compile time (constant folding, constant expressions in initializers, defaults or types). At each position the PR folds (a key or member name, a value, a default), probe an expression whose static type is wider than the value it folds to (one cast to the wider type, or a constant declared with it, not a literal), used where the declared type is narrower (a closed record, a finite or singleton type, a fixed-length list), in both directions at each position: once where the folded value adds what the declared type doesn't allow (a field, member or value outside it), and once where it leaves out what the type requires. The declared type must reject the folded value exactly as it rejects the same value written as a literal, and accept what that literal is accepted for.
- **Empty alternatives.** Trigger: a check (member access, type test, narrowing, subtyping) walks the alternatives of a type: union members, BDD paths in `semtypes`, the operands of an intersection, the branches left after narrowing. Probe a type where one alternative holds no value once the rest of the type is applied (narrowing or an intersection that leaves one member uninhabited), next to one that does. The empty alternative must not make the check reject what the other alternatives accept, nor accept what they reject.

#### Root-cause design checks

Do these before hunting individual bugs. Each one turns a series of per-site findings into one design finding.

- **Workaround comments.** Read every comment the PR adds that explains why a case can't be handled the normal way ("can't be normalized because…", "kept here so that…", "unlike other X…"). Each one tells you about a constraint the rest of the change has to work around. Check that the constraint is real, then find every place that has to deal with it (see **Representation changes**). Example (#1188): `quotedWildcardIdentifier` said `'_` can't be normalized like other quoted identifiers because `_` is `model.IGNORE`. The constraint was real: a wildcard `var _ = 3` binds a symbol named `_`, so normalizing `'_` made `'_` resolve to it and switched off unused-variable and shadowing checks. The design finding was the consequence. Every site that turns a name into a key needed to strip the quote, there was no shared helper for it, and the sites the PR missed broke.
- **Fixes that hide one name.** When a fix for "X is visible (or bound) where it shouldn't be" filters at lookup time by name or kind (a `name == "self"` test, a flag on a scope, a skip list) instead of changing which scope the construct is resolved in, ask why X is visible there. Find the scope the construct is resolved in, list the other symbols that scope supplies (fields and methods by bare name, type parameters, the enclosing construct's locals) and probe each at head the way the issue probes X. One that still resolves where jBallerina reports an undefined symbol shows the construct sits in the wrong scope: post one **blocking** design finding naming that scope, the sibling repro and the change that removes both: resolve the construct in the right parent scope and bind the receiver or other special symbol only where the spec binds it (gates 1 and 4 have exceptions for this finding below). Lead with that change (prototyped, or as the constraint gate 3 asks for when it reaches other packages); a lookup-time skip of the whole wrong scope may follow, named as an interim option, never as the fix. The finding covers only the positions the PR fixes; where the same symbols also leak elsewhere (a method body, a field initializer), that part is pre-existing and goes to an issue. A probe jBallerina itself crashes on is not evidence. Findings already raised on the same filter (it also hides a same-named module symbol or parameter) are its symptoms and go into that finding (**Repeated symptoms**). Example (#1663): hiding `self` in method parameter defaults with a `name == "self"` skip left the defaults in the class scope, so `int y = foo` for a field `foo` still compiled (jBallerina: `undefined symbol 'foo'`); main later fixed both by resolving method signatures outside the class scope (`8b968f06f`).
- **Representation changes.** When the PR changes what a field or value holds (a string format such as keeping a quote, a sentinel, a flag, a new variant), find every reader of it (`rg` the accessor, e.g. `GetValue\(\)|\.Value\b` for identifiers) and check each one. When there are too many hits to probe one by one, keep the readers that use the value as a name or key (a field, member or parameter name, a lookup key, a prefix, a label) and group them by the language construct each one serves. Build the groups from the search, not from construct lists elsewhere in this skill or from the PR's tests. List the groups the PR updated and the ones it didn't; probe each unpatched group with a `.bal` repro built from a passing use of that construct in `corpus/`, with only the name swapped. Never write a group off as unreachable or blocked when the same probe also fails with an ordinary name: the probe is wrong, not the group. Report the tally in `summary.checked` (e.g. `key readers 12/12`), and don't call the family probed until every group is. Per-site fixes with no shared helper are a design finding naming the missed readers.
- **Replaced helpers.** When the PR replaces, inlines or splits a helper, list every guard the old code applied (state or nil checks, skips, early returns, filters) and check the new code keeps each one or the PR says why it's gone. Never clear a dropped guard on reading alone: run the case through the public API, including every reuse path the code has (a second compile, an edit then recompile, a cache hit), and report what it printed.
- **Function-typed parameters of langlib and stdlib functions.** When the PR adds or wires a langlib or stdlib function that takes a function-typed parameter, compare the parameter's declared type in the library's `.bal` signature, including every qualifier it declares (`isolated`, `transactional`, …), with the type the semantics layer builds for it. The declared qualifier must be required of every argument, whatever the isolation of the calling function (a parameter the spec marks `@isolatedParam` is the exception: there the requirement follows the caller), and the inferred isolation of the call must follow from it. Probe with a non-isolated function value and with a closure that writes a module-level variable: both must be rejected where the signature says `isolated`, as jBallerina does.
- **Function literals inside a new analysis.** When the PR adds or extends a check that walks function bodies (definite assignment, uninitialized reads, narrowing, isolation, reachability), list every place a function literal or nested body can sit that the walker must enter or deliberately skip: match guards, parameter and record-field defaults (in functions, in methods, where a literal can capture `self` or other names from the enclosing scope, and at module level), declared types that carry defaults or literals (local record types, function-type parameters in a local's type, query `let` types, lambda parameter types), query clauses (`from`, `where`, `let`, `select`, `order by`), worker and `fork` bodies, object field initializers and `init`, and call arguments. For each, probe at base and head with programs that put a violation inside a function literal there: one for each kind the analysis reports, including the kinds it already reported before the PR (e.g. a local declared and read unassigned inside the literal), not only the case the PR adds. A rewrite of how the walker reaches literals can drop the old checks while the new one works. Also probe, at each place, a literal that reads each name the place can see or appears to see (`self` in a method's parameter defaults as well as its body, earlier parameters, outer locals), valid or not, and a name used while it is being bound: a declaration whose initializer, or a field default in a local record type it declares, reads the name being declared. An internal error from any of these probes is a finding even when the program is rejected anyway. A place the base rejects and the head accepts is a regression finding; one both accept is pre-existing (out of scope). Example (#1638): moving literal checks into the parent's walk dropped match guards, so `1 if call(function () returns int { int z; return z; }) == 0 =>` was rejected on the base and accepted on the PR.
- **Aggregate flags.** When new code derives a package-wide flag (failed, done, dirty) from every unit's state, probe units that legitimately never reach that state: an empty one, a tests-only one, one skipped by design.
- **Repeated symptoms.** On a re-review, compare each new finding with the findings from earlier rounds (yours, other reviewers', CodeRabbit's, including its outside-diff items). If it belongs to the same bug class, don't post another instance. Post one **blocking** design finding naming the shared cause, every site found so far, and how to find the rest.
- **Fix covers only the reported shape.** When a fix adds a limit, check or budget, list every input shape that reaches the same code and probe the ones the issue didn't name. Before marking a finding of ours FIXED, rerun its repro and its sibling input forms, not only the repro. Example (#1415): the expansion budget charged attribute defaults built from entities but not literal defaults.
- **Scope widened by a finding.** When a finding (yours or another reviewer's) leads the author to accept a broader family of inputs than the issue covers (e.g. "the spec allows `'_`, accept it"), the next review checks the whole family the PR now claims to support, using the representation-change check above, not only the cases the author's tests cover.

**Validity gate for design findings.** A design finding is posted only if all of these hold. Otherwise it is downgraded to the per-site findings it rests on, or dropped:

1. **Concrete failures.** At least one site is reproduced as wrong behaviour with a `.bal` program on the PR head, and does not fail the same way on the base. A design finding with only hypothetical failures is a "consider" note in the chat report, not a posted finding. For a sibling found by **Fixes that hide one name**, the PR's own repro (wrong on the base, right on head) meets this gate, and the sibling repro shows the cause it left in place.
2. **Shared cause.** Each listed site fails for the same reason; say what that reason is. A site that fails differently is its own finding.
3. **Fix checked against working cases.** The suggested direction must not break what already works. Prototype it locally (revert afterwards) and run the PR's corpus tests plus the controls. Example (#1188): stripping the quote from every named argument would break `g('_ = 1)` for a plain parameter named `'_`; only the included-record field lookup and its generated mapping key may normalize. If you can't prototype it, describe the constraint instead of prescribing a fix.
4. **Pre-existing check.** If the shared cause exists on the base (e.g. the wildcard sentinel), the finding asks the PR not to make it worse at the sites it adds; redesigning the base is a suggested issue, not a blocker. Exception: when the shared cause is the cause of the bug the PR itself fixes (a sibling found by **Fixes that hide one name**), the finding stays blocking: the PR patches a symptom of its own bug.

Verify each design finding in a clean-context subagent that gets the claim, the repros and the code locations, but not your reasoning, and returns valid / false positive with evidence.

Review for:

- Correctness vs intended Ballerina semantics (compare to jBallerina source under `$JBALLERINA_SRC` when behavior is unclear)
- Fit with interpreter stages in `AGENTS.md` (parse → AST → symbols → types → semantic → CFG → compiler plugins → desugar → BIR → interpret)
- PAL: platform interactions (io, http, fs) in compiler/interpreter execution go through PAL. PAL implementations and developer tooling may use platform APIs directly; don't flag those
- Symbols: never map-key `model.Symbol`; use `model.SymbolRef`; go through compiler context
- Dispatch on one discriminator (`AGENTS.md` review criteria): concrete type or semantic kind/tag. Flag a type switch whose fallback dispatches on kind/tag, and the converse. A type assertion inside an explicit tag case to reach that case's data is fine
- AST types: expressions get their type via `ast.SetType` / the `Ty` field, but inside the type resolver only `setNodeType` / `setTypeData`, so nothing is written during candidate trials. Non-expression, non-type-descriptor nodes have no type
- `doc/guides/CODING_STYLE.md`, in particular:
  - Public API surface not widened without need; unused helpers, superseded forwarders and single-implementation interfaces removed
  - Constructors initialize every field (maps to empty maps); no nil/zero checks that silently hide a broken invariant. A field the constructor leaves nil or a placeholder, which callers then assign right after construction, means the struct is built before its value exists: a Nit to take it as a constructor argument or build the struct where the value exists, listing every site that assigns it (#1984: `palnative.NewPlatform` left `Config.Get` nil for its callers to set)
  - No internal error that fires only when no other diagnostic was reported (`if !cx.HasErrors() { internalError(...) }`): any user error then hides the broken invariant. A Nit asking for the stage that lets the bad state through to be fixed, so the internal error can fire unconditionally (#1162: `reportUnresolvedAnnotationType`)
  - `error` / `ok` results only where failure is possible; drop always-success signals and the dead checks at call sites
  - A new shared helper updates the existing callers that duplicate its logic
  - Each switch case's handling stays in that case; derived fields stored only with a documented reason
  - Every lint suppression has a comment explaining why
- New `.go` / `.bal` files carry the exact WSO2 Apache header with the year they were added (`.githooks/commit-msg`; CI doesn't check it)
- Singleton checks and value extraction use `semtypes.SingleShape`; a hand-rolled equivalent is a Nit (AGENTS.md)
- New scripts are Python or shell (`.ps1`/`.bat`/`.cmd` for Windows-only), never JavaScript (AGENTS.md)
- Stage boundaries: a PR that adds or reorders a pass in stages 5–10 keeps the "stop on errors" check after it (`analyzeAndCreateCFG` in `projects/module_context.go`, and the `modulesHaveErrors` barriers in `projects/package_compilation.go`) and mirrors the order in `test_util/testphases/phases.go`; `ast/`, `st/` and `parser/` never import `semantics`, `desugar`, `birgen` or `runtime` (`go list -deps ./ast ./st ./parser`); `SyntaxError` is reported only from `parser`/`nodebuilder` (`git grep 'SyntaxError(' -- desugar birgen projects runtime`)
- Corpus tests preferred for behaviour reachable from Ballerina source (`AGENTS.md`); no tests or guards for states the compiler/runtime guarantees are impossible
- **Challenge every new Go unit test, even one with a "why not corpus" comment.** Don't take the comment's word for it. Sort each test case into one of these:
  1. Already covered by an existing corpus test: name the test and say the case is redundant.
  2. Unreachable from `.bal`, e.g. a `float64` infinity case for a langlib function whose parameter is `decimal`: say it is a dead input.
  3. Reachable: write the corpus program, run it, then mutation-test it by reverting the fix and checking that the output changes.
  4. Truly unobservable from Ballerina — infrastructure, failure injection, or an external interface contract (e.g. a `transform.Transformer` branch) that no corpus test can reach: only these justify the unit test.
  5. Covers only an exported helper the PR adds for a follow-up PR, with no caller yet: not a reason for a unit test. The consumer PR's corpus tests cover it; a Nit to drop the test (#1505, #1507). Don't also raise `t.Parallel()` on it.

  Report categories 1–3 as one Nit, "can be a corpus test", with the program you ran and the mutant's output.
  For "can't run to completion" (huge sleeps, waits, long loops), test what the guard prevents instead of the full run: `_ = start f(...)`, then a short `runtime:sleep` in `main`, then check a flag. The program exits when `main` returns, even with strands still sleeping (#664: `sleep(1e300)` returning immediately was caught this way).
- **Regression fixtures fail at base.** For a bug fix, run each new regression fixture (a `-bug` corpus file, a `corpus/project` or `corpus/recovery` case) on the base compiler. A fixture matches when its `@output` text comes out in order and each `@error` is on the marked line with its golden's message (a wrong error on the right line doesn't match). One that already matches there doesn't test the fix: a Nit naming the fixture and its base output, asking for a variant that hits the bug at base. A guard fixture is expected to pass at base and gets no Nit: a valid program the fix must keep accepting (such as a same-named module symbol beside a rejected receiver), or, when the fix makes the compiler accept programs it used to reject, an invalid program beside a newly accepted one that must stay rejected with the same error. When `$UPSTREAM/main` is ahead of the merge-base, also run them on current main without the PR. If at least one fails at base and every one that does already matches there, main fixed the bug some other way: an Important finding naming the main commit that fixed it (bisect the main commits since the merge-base that touch the PR's non-test files), asking the author to close the PR or keep only the tests main lacks.
- **Production defaults are tested.** For every tunable the PR adds with a non-zero default (debounce, timeouts, worker or queue limits, cache bounds), at least one test must run with the default. Tests that all override it (`WithDebounce(0)`) leave the shipped path untested: a Nit naming the default and the override every test uses.
- **Values spliced into URLs.** When code builds a URL or query string (including a link target) from a value it doesn't control (a file path, a branch or ref, a name, user text), check the value is percent-encoded for its URL part (keeping `/` in paths). Probe one with a space, `#`, `?`, `%`, parentheses and a non-ASCII character.
- **Unnecessary / large comments** (see below)

- New Go tests call `t.Parallel()` unless they touch process-global state. Report every test that doesn't as one Nit, anchored at the first test with the `t.Parallel()` suggestion and listing each other test as `file:line`. Keep it a separate finding even when another finding suggests deleting one of those tests (#662: folding it in hid the miss once the test was kept); leave out tests under case 5 of the unit-test challenge above. Find them with `python3 "$TOOLS/skills/pre-pr-review/scripts/check_parallel.py" <base>`. Before raising one, read the test body and its helpers for `t.Setenv`/`os.Setenv`, `t.Chdir`/`os.Chdir`, process-wide counters (`testing.AllocsPerRun`, `runtime.ReadMemStats`, `runtime.NumGoroutine`), `os.Stdout`/`os.Stderr`/`os.Stdin` swaps, `flag` or `log` global setup, package-level vars the test writes, and subtests sharing a parent fixture that caches on first use (a lazily built document or table). Such a test stays serial; without a comment saying so, its entry in the list asks for "`// Not parallel: <reason>`", not `t.Parallel()` (#954)
- `check_parallel` hits on pre-existing tests whose `func` line is outside the diff (the PR only edits their body) go in one optional summary item listing them, not one Nit per test (#1078). Tests the PR adds, or whose top-level lines it changes, go in the Nit above.
- Native stdlib externs: each `runtime.RegisterExternFunction` takes a named function, not an inline closure (a closure over `rt` becomes a named function returning `extern.NativeFunc`); run `$TOOLS/skills/pr-review/scripts/check_extern_closures.py <base>`
- Bundled langlib order: when a PR adds or reorders dependencies between bundled `lang.*` modules, compile a program that explicitly imports (`import ballerina/lang.'<name>;`) each module whose position or dependencies changed. An explicit import changes which bundled modules compile first, so a module can then compile before one it depends on and fail with an unknown symbol (#1665). Once #1665 is on main, lang modules may depend only on `lang.__internal` and `make lint-langlib-deps` rejects any other cross-langlib dependency: check only that the PR doesn't loosen that script, and that explicit imports of each changed lang module still compile
- Bundled stdlibs that import lang modules: when a PR adds or changes a bundled stdlib whose `.bal` files import `ballerina/lang.*`, compile a user program that imports the stdlib and also explicitly imports each of those lang modules. A failure is a finding even when an open issue already tracks its cause: the user-visible restriction must be listed in the package README, naming each affected lang module, with the issue linked
- Spec over jBallerina: before calling a jBallerina difference a bug, quote the spec rule for that exact construct; if the spec decides it, the PR following the spec is right
- Float range checks: `x < min || x > max` on a Ballerina `float` (config fields, langlib arguments) lets NaN through, since every comparison with NaN is false. Ask for `math.IsNaN` before the comparison, or a note on why NaN cannot reach it. Raise it even when jBallerina has the same check, as a Nit noting the shared gap (#1446: a NaN `failureThreshold` made a circuit breaker that never opens)
- Doc / README lines the PR changes, and code examples in doc comments (```ballerina blocks in `.bal` doc comments): check every factual statement against the source declaration (record open vs closed, `readonly &`, `distinct`, signatures, defaults), not only the behaviour claims, and check that every type, field, parameter and function name an example uses exists with that exact spelling. An example that jBallerina compiles but that uses a feature Nutcracker doesn't support yet is not a finding
- Process docs the PR edits (`.agents/skills/**`, CONTRIBUTING, templates): each new step instruction must also appear in that document's checklist, and vice versa
- On a re-review, any doc (`AGENTS.md`, README, skills) the new commits change gets the whole-file checks again, not only the changed lines: a rewrite can drop or keep a stale statement outside its hunks
- Stacked PRs (base branch isn't `main`; find the chain with `gh pr list --json number,baseRefName,headRefName`): review the stack as one unit at the top PR's head and put each finding on the PR whose commits added the line. Verify each finding in a separate subagent with a fresh context: it re-runs the repro at the top of the stack and reads the later PRs' diffs. A finding a later PR fixes is dropped (mention it in that PR's summary instead). Native CI (build, tests, `gofmt -l -s`) runs only for PRs into `main`, so on a stacked PR run `gofmt -l -s` on its changed Go files and the tests yourself; a gofmt hit is a Nit
- Not this review's job: interactions with other open PRs outside the stack, or rehearsing a rebase onto `main`. CI and the merge queue catch those, and checking pairs grows with every open PR. A merge conflict with `main` is at most a one-line summary item

Separate **design/blocking** findings from **nits**.

Not findings:

- **Process-doc additions by maintainers.** A maintainer adding a review criterion or rule to `AGENTS.md` or `.agents/skills/**` alongside a feature is deliberate process work, not unrelated scope. Check that the text is accurate; don't ask for a separate PR (#978).
- **Deliberately conservative restrictions.** A rejection or unsupported path that a nearby code comment explains, and whose root cause is an open tracked issue, is a known limitation, not a defect, e.g. rejecting a worker reference in a join collection because joins are lowered per frame (#1047). Raise it only if the explanation is wrong, or if the restriction is user-visible and no `doc/lang/subset<N>.md` mentions it.
- **Spec-shaped code.** Code whose structure and variable names follow a spec algorithm or rule step by step is not a readability or simplification Nit, even if a shorter form exists (#1201). Raise it only if it deviates from the spec text.
- **Explicit case lists.** Don't suggest replacing an explicit list of enum or sum-type cases in a `switch` with `default:`. Listing every case is deliberate, so a new value forces a decision at each switch (#1609). Don't raise a missing case in a switch over a `//sumtype:decl` type when the module's config enables `gochecksumtype` with `default-signifies-exhaustive: false` (the strict tier and `semantics`): the linter fails it even with a `default:` arm. `semantics` already ignores reports that list only ast's private `bLang*Base` types, so a new `//nolint:gochecksumtype` citing them hides real missing cases: a Nit to remove it.

#### Security

Check every change that touches untrusted input, the file system, the network, processes or credentials (CLI, `projects/` loading, PAL, stdlib natives, `ls/`):

- **Paths.** Package, import, `Ballerina.toml`/`Dependencies.toml` or archive entry names joined into file paths without cleaning: `..` traversal, absolute paths, symlinks out of the project or cache dir (zip-slip in `.bala` extraction).
- **Processes and shells.** `exec.Command` with user-controlled arguments through a shell, or flags injectable via a leading `-`. Once code starts a child process (`exec.Cmd.Start`, `subprocess.Popen`, a shell `&`), every path out of the function after that point, including errors and exceptions raised by any later step, must kill and wait for the child. Check that the cleanup actually covers the child, not only the other resources the function acquired.
- **Network and TLS.** Certificate verification disabled or skippable by default, plaintext fallback, missing timeouts, unbounded response or request bodies.
- **Untrusted input size.** Parsers and decoders (source, TOML, JSON, XML, YAML, CSV, protobuf, LSP messages, MIME/multipart, mail and HTTP bodies) with unbounded recursion, allocation or loops a crafted input can trigger, including recursion where each level rescans its whole remaining input, so the cost grows with depth × size; ask for a depth cap. A crash or hang there is Important.
- **Expansion needs a budget.** When a finding asks the author to expand something the input defines (XML/DTD entities, YAML aliases, includes, macros, template references), its suggestion also asks for a cap on the total expanded size (nesting counted, not per entity) and names the nested-reference input the fix must reject (e.g. billion laughs). Every path that adds text counts against that cap and against each limit the README promises: entity references in content and in attribute values, each DTD attribute default applied (literal as well as entity-built), and parameter-entity nesting depth. On a re-review, run that input against the fix.
- **Injection.** A value from user input, config or an earlier server response placed into an LDAP filter or DN, SQL, XPath, a header or a URL without that format's escaping (LDAP filter escaping, query parameters, URL encoding). Check every value spliced into such a string on every branch that builds it, not only direct arguments. When the PR escapes, unescapes or splits a format itself, probe it with that format's escape sequences: an escaped delimiter, an escaped leading or trailing space, and a backslash before a character that is special only in another context. Also probe a value escaped for one context and reused in another (a DN reused as a filter value). Each context has its own escaping rules, so one escaper shared across contexts is a finding.
- **Secrets.** Credentials, tokens or config secrets written to logs, error messages, traces or golden files.
- **Concurrency as a safety issue.** Races on shared runtime state that could corrupt values across strands (see Data races).
- **Defaults.** New stdlib options whose default is less safe than jBallerina's (e.g. accepting any host, world-readable files).

Each hit needs a concrete input that reaches it; an unreachable path is at most a Nit.

#### Where agent-written code goes wrong

LLM-written code fails in predictable ways that a local read of the diff misses. Check each:

- **Accrued duplication.** For each new helper, search the repo (`rg` the key operation, the package's existing helpers, `semtypes`) for one that already does the job. A duplicate of existing code is a Nit naming the existing function. In a module `make lint-func-usage` covers, an exported function needs a production caller outside its own package, so reuse that leaves an exported helper called only from its own package fails the gate (as does dropping a `//funcusage:test-hook` directive because a caller in its package now exists). Before raising such a duplicate or reuse finding, prototype the reuse and run `make lint-func-usage`; if the gate rejects it, it isn't a finding.
- **State explosion.** New hooks, callback or function-valued parameters, flags that change control flow, local error recovery, `recover`, fallbacks for states the types could rule out. Ask whether a type or an invariant would make the bad state unrepresentable instead.
- **Data smuggled past accessors.** New AST fields or side tables used to pass data to a later stage instead of going through the stage's parameters, context or proper accessor. This includes a stage writing its own state onto a shared or cached structure (syntax tree, AST node, symbol) after it was built, other than the results the design stores there (types through `setNodeType`/`ast.SetType`, resolved symbols): ask for the state in the stage's context, or as a constructor argument when it is known at construction (#1508: a per-module stage set `tree.IsTest` on the cached syntax tree).
- **Global performance claims.** Local perf reasoning is fine; claims about whole-program cost must be measured (`compiler-tools` benchmark, a scaled probe), never guessed.
- **Performance notes (code reading only, never measured).** In runtime and stdlib native code the PR adds or changes, look for: work per call, event or request that grows with total state rather than with that call's input (scanning or sorting every entry to handle one event, rebuilding per call what could be built once), worse under a lock other calls need; state that grows with use and is cleaned up only by a call the program may never make (a completed job, closed connection or detached service left in a map); a whole input buffered where the API streams. List at most three under the report's **Performance notes**, strongest first, two lines each: the line, what grows, and the scale where it matters (#1257: `fireDue` sorts all N triggers per fired trigger under `mgr.mu`; completed one-time jobs stay in `m.jobs` until `getRunningJobs` runs). They are for the human reviewer to weigh: not findings, never inline comments. A cost reachable from untrusted input is a Security finding instead.

Don't spend findings on what the linters already enforce: `make lint` (including walkpurity), and each module's `<module>/.golangci.yml` plus the `.golangci/*.yml` it links (for example `semantics/.golangci.yml` forbids `ast.Walk`, `Set*` on model/semtypes values and diagnostics queries in `internal/analysis`; depguard keeps `test_util` out of production code). Read that config before raising anything a linter could cover; tiers change, so don't rely on a list here. `dupl` reports duplicated production blocks above the threshold its tier config sets: raise only shorter duplicates or a new helper's missed callers. Where the config enables `modernize` (on main: the strict and no-panic tiers and `semantics`), don't raise its rewrites (`for range n`, `slices.Backward`/`Contains`, `strings.Cut`, `any`, `WaitGroup.Go`) as Nits; still raise them in modules on the root config. `unused` is disabled in every config, so nothing but `check_unused_symbols.py` (step 6) reports dead code. `make lint` also runs `lint-node-bases`, which rejects exported `*Base` type names in the Data modules (`check_lint_configs.py --data-modules`): don't raise those. Once #1238 is on main, `make lint` includes `lint-generated-names`: don't raise `$`-prefixed generated function names that aren't constants. Once #1665 is on main, `make lint-langlib-deps` rejects cross-langlib dependencies other than on `lang.__internal`: don't raise those. `make lint` also runs `lint-shallow` (the compiler-tools shallow analyzer, default and `debug,native_interp` tags) over the Strict modules only (not Basic-tier modules, `lib` or `_test.go` files). It reports package-level functions whose body is one call with no nested call, function literal or composite literal; structs that only embed a struct and declare no methods; and interfaces that only embed an interface: don't raise those. Methods, wrappers with nested evaluation and other modules stay ours. A `//shallow:allow <reason>` escape is fine if the reason holds. A PR that deletes such a helper and copies its body to several call sites is a Nit (CODING_STYLE "Extract functions"): suggest the escape instead. When a finding could be caught by a deterministic check next time, list it as a lint candidate in the final message.

**Lint config PRs.** When a PR changes a module's tier, `.golangci*.yml` or `.golangci/*.yml`, or adds a linter directive such as `//sumtype:decl`:

- A path exclusion drops only the issues reported in the excluded files. A linter that reports pairs (`dupl`) still flags the production side of a production/test pair. When a PR excludes paths (tests, generated code) from a linter, check the claim with a mutation in the real module (a scratch module may not reproduce it): copy a production block into an excluded file there and lint.
- Run `scripts/check_golangci.py <base>`: duplicate linter entries, linters added to a tier but not to the hand-made module configs that copy it (regular files, not tier symlinks, e.g. `semantics/.golangci.yml`), linters such a copy enables without the `settings` block its tier gives them (#1934: gochecksumtype without `default-signifies-exhaustive: false`), and directives whose linter the module's config doesn't enable.

- CI's Go Lint workflow runs `test_check_lint_configs.py` and `make lint` (which includes `lint-configs`) on every PR, stacked ones included: don't rerun them. A module moved to a looser tier is a finding unless the PR explains it.
- For a PR that enables a linter or adds a gate (a module moving to a stricter tier, a linter newly enabled in an existing tier, a new workspace-wide gate such as `make lint-func-usage` or `make lint-shallow`), merge it into current main and run each affected check there (`make lint-module/<name>` for every module in the tier, plus the gate; for a change to `compiler-tools/shallow`, also `go test ./compiler-tools/shallow/...`): main's newer code may trip the new linter even though the PR head is clean (#1612, #1607, #1613). If the merged build fails, fix the compile error in your scratch copy with the smallest local change (restore a deleted function, or update the caller; don't push it) and run the gates again before reporting: a build failure stops the run before the linters, so it hides gate failures behind it. Report each failure as its own finding. If main already enables the same linter or gate, that run stays clean: compare the PR's config hunks with main's (a duplicate is a Nit) and recheck each `nolint` the PR adds against main's config.

#### Consistency with surrounding code

Compare each new declaration and function with its neighbours in the same file and package. Raise a Nit where it breaks the local layout, for example:

- A package-level variable added to a `var (...)` block that otherwise holds only interface assertions (`_ I = &T{}`), or placed away from its only user, when the file declares such variables as standalone `var x = ...`
- Control flow that is harder to read than it needs to be, e.g. assigning a variable through an `if` only to return it where an early return reads directly

When a Nit names a pattern, search the rest of the diff and the touched file for the same pattern. List every hit in the diff in that one Nit, as `file:line`, anchored at the first: one finding per root cause, not one per hit. Pre-existing hits outside the diff stay out of the Nit; list them under pre-existing issues in the chat report (see **Out of scope never goes on the PR**).

#### Unnecessary / large comments

Per `doc/guides/CODING_STYLE.md`: do not add comments that narrate code or restate names and types; prefer extracting a named function. Function docs describe the contract (inputs, results, preconditions), not implementation details or cost notes. In the PR diff, flag:

- Long block comments or multi-paragraph explanations that restate obvious code
- Step-by-step / tutorial-style comments (AI-agent style narration)
- Oversized doc comments on unexported helpers or tests (`TestXxx` included) that only repeat the function name
- Commented-out code left in the PR
- Comments that belong in the PR description or a design doc, not in source
- References to jBallerina internals or parity claims (`mirrors execute.bal#startSuite byte for byte`, `ported from ReportData`, `matches RunTestsTask#…`): the behaviour belongs in a corpus test, and a reader of this code doesn't have the jBallerina source open

Which comments are needed: only exported API needs a doc comment. Never ask for a comment on an unexported function or type whose code is clear, and don't flag a short, accurate one the author chose to write. A comment that is needed but longer than it has to be is a Nit whose suggestion keeps every fact in fewer lines; never suggest deleting a needed comment. A performance or "why" note inside a function body is shortened, not dropped; only function docs keep such notes out. A one-line, accurate jBallerina reference on unexported code (`// chunkLines mirrors AssertionDiffEvaluator#getValueList.`) is not a finding; raise `REFS` only when it is in an exported doc, is longer than a line, or names something not in this repo as if it were.

Start with the mechanical pass, then read. Run it over the whole PR diff on every review, re-reviews included, since a block an earlier round skipped is still a finding:

```bash
python3 "$TOOLS/skills/pr-review/scripts/check_comment_blocks.py" <base>
```

It lists the added `//` blocks of 6 or more lines (`LONG`, or `PKGDOC` for a package doc) and blocks of any length that name jBallerina internals (`REFS`), narrate history (`HISTORY`) or point production code at a test or fixture (`TESTREF`; the Nit is to delete the pointer, not repoint it). A `LONG` block is a Nit unless every line states a contract the signature can't (nil behaviour, call order, concurrency) or a non-obvious why; the suggestion is the shortest text that keeps what the reader needs. A why or workaround note in a function doc doesn't count toward that exception: the doc keeps the contract, and the note moves into the body beside the branch it explains (#1517: `validateIsolatedClassField`'s 6-line doc restated the switch and carried the #1043 workaround, and the review let it through as a "why"). A `PKGDOC` is allowed at length but still loses `REFS`/`HISTORY` text. Read each block against the code below it as well: a long comment can be wrong, and a wrong one is `important`, not a Nit (#1508: `WriteConsoleReport`'s 27-line doc said failure notices print live while the code printed them after the suite). Group by file: one Nit per file listing its blocks' line ranges, anchored at the largest one, when a file has three or more hits; otherwise one Nit per block. Never stop after the first few hits on a large PR.

Allow brief non-obvious “why” comments, license headers, and corpus `@output` / `@error` / `@panic` markers.

Also allow a comment on a non-corpus unit test that justifies why it is a unit test rather than a corpus test (e.g. the scenario is unreachable from `.bal`). This is a deliberate signal to agents, not review rationale leaking into code — do not flag it as a comment. Still verify its claim case by case (see "Challenge every new Go unit test" above); a wrong justification is a finding.

Report each hit in **Coding issues & nits** (usually `nit`, or `blocking` if it buries real logic) and/or **Unnecessary comments** with file + line range and a short proposed GitHub comment (e.g. delete or shrink to one “why” line).

#### Names

Read the name of every exported function, method, type and field the PR adds (`git diff <base>...HEAD | grep -E '^\+func |^\+type '`) against what its body does and against its neighbours. Raise a Nit with the better name when:

- A word in the name promises behaviour the code doesn't have. `Request`, `Try`, `Schedule` or `Async` on a call that finishes the work before returning; `Get` on a function that creates, loads or mutates; `Is`/`Has` on one with side effects; `Must` on one that never panics. Example (#1508): `Runtime.RequestGracefulStop` runs every stop handler synchronously before returning, so it should be `GracefulStop`. That also matches its neighbours `Init` and `Listen` and Ballerina's own `gracefulStop`.
- It breaks the receiver's or package's pattern: a `Get` prefix among bare accessors, `Do`/`Handle` filler words, or a different verb for the same operation an existing API already names (`Shutdown` next to `Stop`).
- It repeats the package or receiver (`testrunner.TestRunnerReport`, `plan.PlanTests`), or uses a jBallerina class name where the Nutcracker concept already has a name.
- An abbreviation or a generic word (`data`, `info`, `manager`, `util`, `helper`) hides what the value is.

Don't raise a rename that only flips polarity (`HasAny` ↔ `IsEmpty`) or swaps one fitting word for another: each rename costs the author every caller, so it must fix a name that misleads or hides what the value is. Renaming an exported name the PR didn't add is out of scope.

### 5. Go validation

Run what the change warrants (narrowest useful scope):

```bash
cd "$ROOT"
go test ./<affected>/...
go test -race ./<affected>/...   # PR CI doesn't run -race (only the nightly job does); a race first hit by a new corpus test counts even in untouched code
make lint-module/<module>        # uses the module's own lint config (plain golangci-lint run doesn't)
go test ./corpus -run <relevant>   # when corpus touched
go test ./birgen -run TestBIRGeneration   # when builtinStdlibs or any lib/stdlibs/**/*.bal changes: BIR goldens' global type ids shift
```

Record failures as blocking issues with command + excerpt.

#### Data races

`-race` only reports races the tests actually execute, so also read the diff for shared state that can be touched concurrently. Concurrency in this codebase comes from: files parsed in parallel within a module, stages 5–8 and 10 running concurrently across modules (stages 1–4 run in dependency order, and 9 and 11 start after package-wide barriers; `AGENTS.md`; once #985 is on main, AST building (stage 2) also runs concurrently across modules (root-package files are parsed during package resolution, before stage 1) and stage 10 is pipelined with stage 11 per module), parallel tests (`t.Parallel()`, parallel corpus drivers), and at runtime strands (`start`, workers, listeners, PAL callbacks).

Flag, with the two concurrent paths named:

- New or changed package-level variables, caches and registries (including lazy init and `sync.Once` whose result is later mutated) written after startup
- Plain maps/slices shared across modules or strands without a lock (`sync.Map`, a mutex, or ownership by one goroutine); check-then-act sequences (lookup then insert) even when each step is locked
- Check-then-act in Ballerina code: a `.bal` method that calls two externs with a decision in between (`if !self.hasKey(k) { return error } externRemove(k)`) races across strands even when each extern locks. Ask for one native call that checks and acts. Matching jBallerina's identical code is not an excuse (#1437: two concurrent `invalidate` calls both succeeded)
- Mutations of compiler-context, environment or type-env state from per-module stages, and of `values` (maps, lists, objects) from runtime code without the existing locking
- Swapping a global for the duration of a call (save / set / restore), e.g. debug flags or writers
- Test helpers that mutate process-global state (env vars, cwd, globals) in a test that calls `t.Parallel()`

For each suspect, try to reproduce: run the affected tests with `go test -race -count=10` (add `-tags debug` when the code is debug-only; in a package whose tests walk the corpus, such as `semantics/...` or `corpus`, scope it to the PR's fixtures with `-run 'TestIntegration/<path under corpus/bal>$'` (the test name the fixture runs under), or, for lib fixtures, `-run 'TestLibIntegration/lib/subset<N>/<name>.bal$'`, since each fixture is a subtest named by its path, after one full-package `-race` run at the default count. Go matches the pattern level by level at each `/`, so `.*` never spans one: give the full path (`TestIntegration/.*<name>` selects nothing). A run that prints `no tests to run` checked nothing: rerun it with the right pattern, never count it as race-clean), or write a small corpus program that drives both paths many times (several modules, `start`/workers, a loop of a few thousand rounds counting bad outcomes). A reproduced race is **blocking**; an unreproduced but plausible one is a finding with the interleaving spelled out. A race that already exists on main goes under pre-existing issues.

A race is gone only when `-count=10` or more passes at the current head. A shorter clean run, by you or the author, doesn't close it (#1446: `-count=5` passed, `-count=10` failed 6 tests). When the cause is an open runtime issue but the PR's own tests trigger it, the finding stays open with that issue linked: the PR adds tests that make `make test-race` flaky.

### 6. Unused / unneeded files

Flag:

- Dead code, unused exports, unreachable branches introduced or left by the PR
- Scratch / temp files (`_*.bal`, debug dumps, local notes)
- Duplicative corpus tests or goldens that add no coverage (see below)
- Files unrelated to the PR purpose
- Orphaned helpers only referenced from deleted call sites
- Tests for CI scripts that nothing runs: `scripts/check_ci_wiring.py <base>` lists added `.github/scripts/test_*` files no workflow, Makefile or hook names

Use static reading + `go test` / build; mention `staticcheck` unused findings when available.

**Unused and test-only symbols.** On every PR that adds Go code, run:

```bash
python3 "$TOOLS/skills/pr-review/scripts/check_unused_symbols.py" <base>
```

It lists the funcs, methods, types, consts, vars and struct fields the PR adds that nothing references (`UNUSED`) or that only `_test.go` files reference (`TEST-ONLY`). No linter reports either (`unused` is disabled in every config). Read each hit before posting, because matching is by name: a common name can be hidden by an unrelated use (a field `DocumentURI` matches the type `workspace.DocumentURI`), and a symbol the PR description reserves for a follow-up is not dead. A `TEST-ONLY` symbol is a Nit to delete it, or to move it into the test file when only tests need it. A `GENERATED` line is one Nit on the generator's filter, not one per symbol.

`make lint-func-usage` (part of `make lint`, which CI runs) fails package-level functions without a production use in the modules `check_lint_configs.py --strict-modules` lists (the Strict, Data, Frontend and Semantics tiers). There, don't raise `UNUSED`/`TEST-ONLY` hits or "exported but only used in its own package" for package-level functions, except where the gate counts a reference rather than reachability: a private function called only from another dead function, or dead functions that only call each other, still pass it, so keep those `UNUSED` hits; keep them for methods, types, consts, vars, fields and modules the gate doesn't cover. A `//funcusage:test-hook <reason>` directive on a function no test calls is a dead helper kept by a misleading exemption (Nit), unless the author gives a reason such as a planned use (ANSWERED).

**License headers.** On every PR that adds `.go` or `.bal` files (fixtures included), run inside the PR worktree:

```bash
python3 "$TOOLS/skills/pr-review/scripts/check_license_headers.py" <base>
```

It compares the first lines of each added file with the `license_header` in `.githooks/commit-msg` at the base, exactly as the hook does (any year). CI doesn't run the hook, so a header variant passes CI and is rejected only on a contributor's machine. Don't judge headers by eye: a full WSO2 header with a missing `.` after `LLC`, different wrapping or one space before `See` still fails. Report every `MISMATCH` and `GENERATOR` hit together as **one PR-level Nit** (`"anchor": "pr"`) listing the files, never one finding per file. A `GENERATOR` hit (a script that writes the header into generated files) goes first in that list, since fixing only the outputs comes back on the next regeneration.

**Duplicate tests.** On every PR that adds corpus tests, language or standard library, run:

```bash
python3 "$TOOLS/skills/pr-review/scripts/check_duplicate_tests.py" <base>   # ~1 s
```

It compares each new `.bal` under `corpus/bal`, `corpus/lib` and `corpus/project` with every existing one (and with the other new ones), ignoring the license header, comments, `@output`/`@error` markers and string-literal contents (template contents count).

- `EXACT` — the same program already exists: a nit to delete the new copy.
- `NEAR` — printed with the differing tokens. Report it only when the difference tests nothing new (renamed variables, other literals). A one-keyword variant that exercises a distinct case (e.g. `final` vs plain module variable) is intentional.

**Test locations** (per `manage-corpus-tests`):

- Language tests go in the open `corpus/bal/subset<N>/`, in `<NN>-<feature>/` for features or `<NN>-bug/` for bug regressions (`<NN>` is the two-digit subset number, e.g. `subset10/10-bug/`) — including regressions for features from earlier subsets. Every subset that exists at the latest `vX.Y.0` release tag on `main` (not a prerelease or patch tag) is released, and the open one is the next number up, even before its directory exists; `scripts/check_released_subset.py <base>` prints which ones are open. A new test in a released subset (including a `corpus/recovery/subset<N>/` `.txtar` fixture, or a rename into one that changes more than the kind suffix), new cases appended to one, or an edit to a released subset doc is **blocking**: one finding per PR listing every file, asking to move them to the open subset (editing, re-marking or deleting existing cases, renaming a test in place to change its kind (`17-e.bal` to `17-v.bal`, `x-fv.bal` to `x-v.bal`), and regenerating goldens is fine). The repo's `Released Subset` CI check fails on new tests and doc edits, but not on appended cases, so those are only caught here.
- Multi-file / multi-module behaviour goes in `corpus/project/`; parser and compiler recovery from source errors in `corpus/recovery/` (`.txtar` with `ast` and `stderr` goldens, run by `TestRecovery`).
- Standard-library tests are `corpus/lib/subset<N>/<name>.bal` with their golden in `corpus/integration/lib/subset<N>/<name>.txtar`, in the open library subset that `check_released_subset.py` prints. The library subset is its own release track: don't infer it from the language subset.
- No leading zeros in numeric filename parts (`call2-v.bal`, not `call02-v.bal`).
- No Go files in fixture directories (except embedded native modules under test balas). `*-f{v,e,p}.bal` must produce an unimplemented diagnostic at each marker. Recovery fixtures must not panic or emit `INTERNAL_ERROR` (`manage-corpus-tests`).
- Goldens: a new `corpus/bal` fixture comes with its goldens under `corpus/{ast,cfg,desugared,bir,integration}` (`$TOOLS/skills/pr-review/scripts/check_corpus_goldens.py <base>` lists added fixtures missing any; each is an Important, since the corpus tests fail at head. Its `UNKNOWN-OP` lines are BIR golden lines the PR adds with an operator the printer can't name: one Nit asking for `bir/pretty_print.go` to name it); a `corpus/lib` fixture writes only `corpus/integration/lib/**` (a stage golden for a lib test means a misconfiguration). A regenerated golden records actual output, not correct output: check each changed golden's content against the spec. Check with `git diff --name-status <base> -- corpus/ | sort`.
- `make lint-corpus-names` (part of `make lint`) checks added files under `corpus/{bal,lib,project,workspace,recovery,bench}` for the kind suffix and leading zeros, and `corpus/bal` files also for the latest subset and the `<NN>-<feature>/` directory. Don't raise those, except for git-detected renames, which it skips like `-f*` to `-*` promotions. It takes the latest subset from the highest `doc/lang/subset*.md`, so between a release and the next subset doc it accepts new tests in the released subset: keep running `check_released_subset.py`.

**Skip lists.** When the PR adds, keeps or moves entries in `test_util/skip.go` (`UnsupportedTests`, `WindowsUnsupportedTests`, `WASMUnsupportedTests`) or another test exclusion list, check every entry in the hunks it touches, not only the added lines (#1495):

1. The cited issue is open: `gh issue view N --repo ballerina-nutcracker/ballerina --json state,stateReason,comments`. An entry under a closed issue is **blocking**. Read the closing comment first: "not a bug, the tests are wrong" means the test must be rewritten (e.g. `-e` → `-v` with `@output`), not just un-skipped.
2. The skipped test still fails on the PR head: run it with `go run ./cli/cmd run <file>` and compare with its markers. A test that passes is **blocking**: remove the entry and add its goldens.
3. One finding per shared reason lists every affected entry, with one inline comment per file (e.g. all four tests skipped for the same closed issue).
4. A missing reason comment on a group is a Nit only after 1–2 pass; don't post it instead of checking them.

Re-run this check on every re-review, even when the skip list is unchanged: issues close between pushes.

**Links to closed issues.** A PR that adds a link to a `ballerina-nutcracker/ballerina` issue that is already closed (in a TODO, skip list, workaround, README or test comment) is a Nit (the nightly Stale Issue References job also reports these after merge). Run `.agents/skills/pr-review/scripts/check_closed_issue_links.py <base>` in the worktree and read each `CLOSED` hit: a link kept on purpose (history, "fixed in #N") is fine; report the rest as one Nit listing the locations. A link to an `#issuecomment-` anchor is fine.

**Golden drift.** Every changed golden must follow from the PR's change. Goldens for fixtures the PR didn't touch (unscoped `-update` run, non-deterministic ordering) are a nit to revert.

**Langlib coverage docs.** The `Lang Library Coverage` CI check and the pre-push hook run `langlib_coverage.py --check`; don't re-run it. Review only the judgment content of the docs, and treat a hand edit to a generated file as a finding.

**Stdlib coverage docs.** CI (`doc-links.yml`) runs `.agents/skills/stdlib-readme-format/scripts/check_readmes.py` on every Markdown change, and the pre-push hook runs it with `--check`, so don't re-run it or recompute totals and tables by hand; review the judgment checklist in `stdlib-readme-format` instead. The derived parts of `doc/library/README.md` and the root `README.md` are generated regions (`<!-- BEGIN stdlib-* -->` … `<!-- END … -->`): a hand edit inside one is a finding, fixed by running the script with `--write`.

**CI workflow and script PRs.** CI runs `actionlint` (v1.7.12, with shellcheck) on every PR into main that changes `.github/workflows/**`, so don't run it or raise its hits there. On a stacked PR (base isn't main) that CI check doesn't run: run `actionlint` locally from the repo root (so `.github/actionlint.yaml` ignores apply) and raise its hits; a new ignore entry must be an anchored regex under one file's `paths` key (check it with a mutation). For PRs into main touching `.github/scripts/nightly_perf.py` or `compiler-tools/benchmark-stats/`, Native CI's Performance Infrastructure Tests job runs `test_nightly_perf.py` and the benchmark-stats unittests, so a local run only cross-checks CI. When code parses output from commands that can run at the same time into one stream (check what each invoked command does internally, even if the PR doesn't change it: parallel builds, job pools, background `&` jobs, a runner that starts several processes at once), it must not assign a line to a command, package or test by its position or by the last header seen. Ask for separate output per command or lines that identify their source (prefixed lines, or a structured per-event format that carries the source). When a script reads a structured format with regexes (Ballerina or Go source, HTML or XML, YAML, TOML), probe the shapes its grammar allows that the regex may not: whitespace or line breaks around delimiters, comments, quoted or escaped forms of identifiers and names, in every position they can appear, delimiter or keyword text inside a quoted value, and repeated or reordered attributes or clauses. Each shape that slips through is a finding. When a parser for the format is available to the script (the repo's own parser for Ballerina, `go/ast`, Python's `html.parser` or `tomllib`), suggest reading the format with it instead of another regex fix.

**Workflows that create things.** When a workflow has `schedule` or `push` triggers plus `workflow_dispatch` and a job that creates issues, PRs, comments, labels, tags or releases, check that overlapping runs can't create duplicates: a `concurrency` group on the workflow or job (`cancel-in-progress: false` when a run must finish), or a check-then-create that looks for an existing item right before each create. A list of existing items read once before the create loop doesn't count: a manual run during a scheduled one reads the same list and creates everything again. Reproduce the overlap with two concurrent runs against a fake before raising it.

**Release scripts.** For a PR touching `.github/scripts/*release*` or `.github/workflows/*release*.yml`, run every `.github/scripts/test_*release*.py` (none on main until #1624; once it is, native-ci's Ubuntu job runs them, so a local run only cross-checks CI). Check that no two jobs or branches (`main`, `release-X.Y.x`) can create the same tag.

**Generated-file headers.** Before flagging a hand edit to a file whose header says `Code generated ... DO NOT EDIT`, find its generator (`//go:generate`, Makefile targets, `scripts/`, `.github/scripts/`). If it exists, the hand edit is the finding. If it no longer exists in the repo, the edit is fine and the Nit is the stale header: golangci-lint and reviewers skip files with that header, so hand-maintained code there goes unlinted (#1536).

### 7. Subset doc update

Subset docs record which grammar rules are supported and any restrictions on, or deviations from, the spec. A compilation-pipeline change (stages 1–10) updates the open subset's `doc/lang/subset<N>.md` (as `check_released_subset.py` prints it; the PR creates the file if no PR has yet) in the same change only when it adds or removes support for a grammar rule, or adds, changes or removes a restriction or deviation. Released subsets are preserved unless the PR is explicitly revising them. Follow `filling-subset-doc`.

- Needs a doc check: new syntax/expression/statement support, a restriction lifted or added, a new or removed spec deviation, a new langlib member, a new method-call form, a new supported import
- Bug fix in stages 1–10 (AGENTS.md asks for a doc check on every language bug fix): read the construct's entry. If it is still accurate (e.g. unary `-` result typing per §6.22.1, #1098), the summary item is `Not needed: entry <X> already accurate`; a stale entry is blocking. No doc change for interpreter-only (stage 11) changes, pure refactors, perf, CI and tests-only PRs, and `ls/`-only PRs
- Classify by behaviour, not by the PR title or commit type. If `main` and head differ on whether a program compiles, or on its diagnostics (e.g. the PR's new `-v`/`-e` tests fail at `main`), decide whether the difference lifts or adds a restriction/deviation or only brings supported syntax to the spec, even when titled `refactor`/`perf`. When a title nit reclassifies the PR, re-run this check (#1201)
- A fix that leaves a remaining gap vs the spec (e.g. a check done at runtime instead of compile time, #1481) needs a restriction sub-bullet under the construct's grammar bullet; a fix that fully conforms needs none — never add bullets that just describe spec-conforming behaviour
- Check the doc diff covers it in the right place: the grammar list (with a sub-bullet only where the subset still restricts the spec), the `Import declarations` langlib list, and the method-call syntax list. Where the implementation now supports the full spec, restrictions are removed rather than each supported case listed; no new bullet repeats what an existing "only supports" restriction already excludes
- An intentional, permanent departure from the spec goes under **Spec deviations** (`Matching jBallerina` / `Deviations from jBallerina`), not as a subset restriction; a temporary limitation is the reverse
- Check lifted restrictions are removed from the doc, not left contradicting the new behavior
- Missing or stale doc entry → **blocking** finding anchored on the implementing file, with the exact bullet(s) to add

### 8. Codecov coverage gaps

Pull Codecov bot comments and check-run output:

```bash
gh api "repos/$REPO/issues/$PR/comments" --paginate --jq '.[] | select(.user.login|test("codecov";"i")) | {user:.user.login, body:.body}'
gh api "repos/$REPO/pulls/$PR/comments" --paginate --jq '.[] | select(.user.login|test("codecov";"i")) | {path,line,body}'
gh pr checks "$PR" --repo "$REPO"
```

From uncovered lines in **changed** files: propose concrete corpus tests, placed per **Test locations** (step 6).

An uncovered failure check after a call (`if !ok`, `if err != nil`) counts as an error path only if the callee can return that failure. Open the callee and find the return that produces it. If there is none (for example, its only return is `return x, true`), the check is dead code: report a Nit to remove it, rather than asking for a test. This does not apply to a type-assertion guard inside a general accessor that is documented for several kinds. Such a guard is not dead just because today's callers pass only one kind.

Present suggestions as **Option A** — one markdown table (no fenced code blocks inside cells). Each row must include:

- **File** and **Line(s)** for the uncovered Go code
- Short gap description + suggested corpus path (`*-v.bal` / `*-e.bal` / `*-p.bal`)
- A **one-line** real Ballerina snippet in the Snippet column (paste-ready; include `@output` / `@error` / `@panic` when useful)
- **Dedupe:** the same `file` + line range must appear in at most one row. If several gaps share one corpus file, use one row (or the same Suggested corpus name) with a short multi-call snippet that hits them together
- **False positives:** drop gaps already exercised by existing corpus, unreachable from `.bal` (e.g. XML lexer can’t produce PI content containing `?>`), or pure internal failure paths (`materialize`/`resolve`/`unreachable`)
- Skip gaps already covered by existing corpus tests; mirror nearby corpus style when possible
- Prefer verifying suspects with a quick local `go run ./cli/cmd run` (or compile-error check) before listing them


### 9. Prior review overlap

Collect every existing review comment — humans, CodeRabbit (`coderabbitai`), other bots and agents — from inline threads, review bodies and the PR conversation (step 1 commands). Review bodies matter: summary-level asks (e.g. a `-race` failure, "add a `-fe` test") have no reply thread showing whether they were addressed.

- A finding of yours that matches a prior concern on the same line or about the same code is **not reported as a new finding** and gets no proposed GitHub comment. List it under **Already raised** with who raised it and whether it is still open at the reviewed head (re-run its repro; "Fixed with <sha>" is a claim to check).
- A prior concern still open at head that you did not find yourself: confirm it and list it the same way.
- Fixed prior concerns: one line ("N prior concerns, M fixed at head").
- When the report is posted, don't echo other reviewers' concerns in the summary; the posting script adds the live count of unresolved CodeRabbit threads. List them only in the chat report, including CodeRabbit's "outside diff range" items, which appear only in its review body.
- For each prior concern, note whether this review would have found it on its own. One it would have missed is a skill gap: report it for the retrospective.

### 10. jBallerina parity (when needed)

Run when the PR changes language semantics, runtime behavior, stdlib, or error/panic line numbers — or when the user asks.

1. Identify a small `.bal` repro (from corpus or craft one). When the change accepts/rejects a family of inputs, probe every member — for iteration: list, map, string, xml, table, stream, `object:Iterable`, `1...3` / `1..<3` ranges, a union; for an identifier form (e.g. quoted `'_`): variable, parameter, named argument to a plain parameter and to an included-record field (`f(*R r)` and `new C(...)`), record field, mapping key and field access, mapping/error binding pattern, enum member, object field and method, error-constructor detail. These lists are starting points; for a representation change, the reader groups from **Representation changes** set the scope. A new error on a valid program is a regression even if it used to be unimplemented
2. Nutcracker: `go run ./cli/cmd run <file>`
3. jBallerina: `bal run <file>` (see also `.agents/skills/run-jballerina/SKILL.md`)
4. Compare stdout/stderr/exit; for errors/panics, compare **line numbers** (messages may differ)
4a. Where the two differ, decide which is right in a clean-context subagent that sees only the spec section and the repro (not the PR, not either output) and returns the expected behaviour with the rule it rests on. jBallerina is not the oracle

5. If implementation intent is unclear, read the matching jBallerina source under `$JBALLERINA_SRC` and note divergence

**Diagnostics relaxed.** When the PR turns a compile error into a warning, or stops reporting it for some inputs, a parity check of the general case is not enough. Search the spec (`$SP/spec.html`) for every sentence that keeps some case of that rule an error: read the construct's section and grep for "compile-time error", "unless", "except" and "if the type" near it. Write a fixture for each case it names, at module level, in a function, and in a function literal, and run it on head, base and jBallerina. A case the spec keeps an error that now compiles is Important, even when jBallerina also accepts it (#1263: unused variables became warnings, but the spec keeps an unused `var` whose inferred type includes `error` an error).

**The PR's own fixtures, always.** Whenever the PR adds or changes a `corpus/bal` or `corpus/lib` fixture, run each added or changed `*-v.bal` / `*-p.bal` with `bal run` and compare with its `@output` / `@panic` markers, and run each `*-e.bal` and confirm jBallerina also rejects it at the marked lines (messages may differ). This runs even when the rest of this step is skipped. A `-v`/`-p` fixture jBallerina rejects or prints differently is Important unless the spec (4a) or `INTENT.md` justifies it (#1255: `<any> wait f` on `future<int>` passed on Nutcracker but jBallerina rejects it, since `int|error` can't be cast to `any`). `*-f{v,e,p}.bal` fixtures are exempt.

Skip heavy jBallerina runs for pure docs/CI/chore with no behavior change; state that you skipped and why.

For PRs under `ls/` (or `cli/cmd/langserver.go`), follow [ls-review.md](ls-review.md) instead of the `bal run` comparison above: LSP 3.18 conformance, `ls/AGENTS.md` layering, UTF-16 positions, generation/event-bus concurrency, fixture tests under `ls/corpus`, and parity with the jBallerina language server.

For PRs under `lib/stdlibs/`, also follow [stdlib-review.md](stdlib-review.md): walk the module's upstream spec section by section, compare the public API and native behaviour with `ballerina-platform/module-ballerina-<name>`, and check the compiler plugin rules. For `lib/stdlibs/ballerina/workflow/` (or PRs against `feat/workflow`), also follow [workflow-review.md](workflow-review.md).

### 11. Report

Follow [output-template.md](output-template.md) exactly. **Initial understanding** must be the first section. Keep proposed GitHub comments to **1–2 sentences**, actionable, file+line anchored.

## Additional resources

- [output-template.md](output-template.md) — required report shape
- [stdlib-review.md](stdlib-review.md) — **required for PRs touching `lib/stdlibs/`**: spec walk against `module-ballerina-<name>/docs/spec/spec.md`, public API and native behaviour vs the upstream sources, compiler plugin rules, port-specific checks
- [workflow-review.md](workflow-review.md) — **required for PRs touching `lib/stdlibs/ballerina/workflow/`** (on top of stdlib-review.md): engine strands and yielding, panic isolation, typed errors, `Duration` handling, workflow/activity binding, compile-time checks, Temporal mode, the #1477 task list
- [ls-review.md](ls-review.md) — **required for PRs touching `ls/`**: checklist adjustments, layering, protocol conformance, positions, concurrency and incremental compile, fixture tests, jBallerina LS parity
- [gh-commands.md](gh-commands.md) — extra `gh` snippets (Codecov / CodeRabbit filters)
