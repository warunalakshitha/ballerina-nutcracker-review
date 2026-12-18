# Posting a review to a GitHub PR

Used by step 12 of `SKILL.md`. `scripts/post_review.py` does the posting; this
file says what to put in `findings.json` and how to write it.

## Where each thing goes

| Content | Posted as |
|---|---|
| Important / Verify tied to a changed line | inline comment on that line or range |
| Nit, including unnecessary, oversized or inaccurate new comments (not unit-test justification comments) | inline comment with a `suggestion` (empty string = delete the lines) |
| Concern about a whole changed file | file-level comment (`"anchor": "file"`) |
| Missing code (e.g. a test the fix needs) | inline on the changed line it belongs to, code in `code` |
| Commit type/message, unsquashed corrections, PR title or body problems (e.g. missing `Closes #N`) | a `commit` finding (📝 **Commit/PR**; AI authorship and a commit that doesn't build stay `important`) with `"anchor": "pr"` (no `path`): counted in the status line and rendered in the summary as its badge and plain-English title, body folded — never a plain `summary.items` bullet, and never a file comment on an unrelated file |
| Missing subset doc or other code gap | a finding anchored on the implementing file/line (inline or `"anchor": "file"`) |
| Informational PR-wide notes only (merge conflicts, perf numbers, `Read line by line`) | `summary.items` |

Never posted: the INTENT.md finding, **Fixed during review**, Evidence, report
metadata, empty sections. They're reported in chat only.

The script checks every anchor against the PR diff before posting: a line
outside the diff becomes a file-level comment, a file outside the diff becomes a
summary item. Nothing is dropped.

Severity is marked with a colored badge and bold label — 🔴 **Important**,
🟡 **Verify**, 🔵 **Nit**, 📝 **Commit/PR** — in both the inline header and the summary counts.
Commit/PR findings are counted apart from code findings: a PR whose only open findings are Commit/PR
ones still shows under Can merge on the board, with a warning to fix them first.
GitHub strips font colors from comments, so the badge carries the color. Every
agent comment starts with 🤖 (it is posted from the developer's account); the
tool name is not repeated in each comment.

## Writing rules

Developers skip long bot comments. Keep every comment short enough to read in
five seconds and act on without scrolling.

- **Title**: one line, ≤ 80 chars, names the problem, not the category
  (`` `next()` makes line 28 invalid ``, not "Test correctness issue").
- **Body**: ≤ 3 sentences, ≤ 400 chars. What is wrong, why, what to do. No
  restating the diff, no history of how you found it, no hedging.
- **Code**: every example is a real Ballerina block in `code`
  (`"lang": "ballerina"`), never inline in the body or a table cell. A
  reproducer with `outputs` is a complete runnable program — imports, `main`,
  and `// @output` / `// @error` / `// @panic` markers — so it can be pasted as a
  corpus test as is. A fix to existing lines goes in `suggestion` instead, so
  the author applies it with one click.
- **Outputs**: compiler output only, one line per compiler, trimmed to the
  lines that show the difference. They render collapsed.
- **Plain words in the summary**: a PR-level finding shows in the summary as
  one line, its badge, `title`, `fix` and (when it has a `path`) `file:line`;
  the body folds under "Details". That line is the whole message most authors
  read, so write `title` (the problem) in simple English, without SHAs, script
  names or rule numbers, and add an optional `fix` (what to do, ≤ 60 chars)
  when it isn't obvious from the title. Findings on code lines are inline
  comments with their own details and suggestion, not summary lines. Good:
  `Blocks merge: commit messages have Co-Authored-By: Claude, no AI authors.
  Fix: reword the commits to drop it.` Bad: `Blocks merge: 75154b7 and 27a9d46
  have a Co-Authored-By: Claude trailer`. Give `path` and `line` when the
  finding is about code outside the diff, so the line shows where. Write
  `summary.line` and `summary.items` the same way: short, common words, one
  idea each.
- **Summary**: a `## 🤖 PR review summary · #N` heading, then one status line
  computed by the script — counts, fixed-since-last-run count and the reviewed
  commit (`1 Important · reviewed <sha>.`; `0 findings ✅ (2 fixed)` once
  everything is addressed). Optional
  `summary.checked` adds one line of what this review verified beyond CI and
  Codecov (≤ 4 entries, ≤ 40 chars each, e.g. `fails on main`, `jBallerina
  parity`, `uncovered branches traced`); leave it empty when there is nothing
  distinctive to say. Leave `summary.line` empty unless it says something
  the inline comments don't (e.g. on a clean PR: "Fix verified exhaustively.");
  never restate a finding. `summary.items` holds only PR-level notes with no
  line to attach to (perf numbers, `Read line by line`, `Subset doc`): at most
  5, ≤ 140 chars each. `summary.line` ≤ 160 chars. The script then adds `CodeRabbit: <n> of <m> threads
  unresolved.` whenever CodeRabbit opened review threads on the PR.

The dry run prints a warning for each rule a finding breaks, for a commit SHA
in finding, summary or `fixed_later` text that isn't on the PR, its stack or
`main` (stale after a force-push), and for a finding anchored on a blank or
closing-bracket line. Fix them before
`--post`.

## `findings.json`

Never inside the repo checkout: keep it in a temp/scratch directory. Shape: see
`assets/findings.json`.

| Field | Meaning |
|---|---|
| `head_sha` | PR head the review ran on; posting refuses if the PR moved (`--allow-moved-head` when only `main` was merged in and the diff hash is unchanged) |
| `reviewed_diff`, `skill_version` | same values as the report frontmatter |
| `findings[].id` | stable slug, unique in the PR; reruns match comments by it |
| `severity` | `important` (confirmed defect), `verify` (a question for the author: intent or a design choice we can't settle, or a suspected bug we couldn't confirm; phrased as a question), `nit`, or `commit` (commit history, PR title or body; PR-anchored only) |
| `kind` | short pass name shown in the prefix (`Test`, `Correctness`, `Comment`, …) |
| `anchor` | `line` (default), `file` or `pr` |
| `path`, `line`, `start_line` | RIGHT-side lines in the PR head; `start_line` for a range |
| `code` | `{ "lang": "ballerina", "text": "…" }` or `null` |
| `outputs` | `{ "jBallerina": "…", "Nutcracker": "…" }` or `null` |
| `suggestion` | replacement text for `start_line..line`, `""` to delete, `null` for none |
| `fix` | optional, PR-level findings: what to do in a few plain words (≤ 60 chars), shown as **Fix:** after the title in the summary |
| `suggestion_lang` | optional language of a suggestion posted as a fenced block (file/PR-level findings); default `ballerina` |
| `summary.line` | optional sentence; only when it adds something the inline comments don't |
| `summary.items` | PR-level notes with no line to attach to. Never echo other reviewers' threads here; the script adds `CodeRabbit: <n> of <m> threads unresolved.` from the live thread state |
| `summary.checked` | optional short list rendered as `Checked: a ✔ · b ✔` |
| `answered` | ids of earlier findings dropped because the author answered them (declined with a reason, deferred to an issue or later PR, or resolved without a change); counted as "answered" instead of "fixed" in the status line. Keep ids from earlier rounds in the list |
| `human` | one line per answered finding whose answer the reviewer doubts (not one settled by filing an issue): `<finding title>: <the answer>; doubt: <evidence> · [answer](<URL of the author's comment>)`. An agreed answer gets no line: the thread's "✅ No longer reported" reply settles it, and the script drops any line without `; doubt: `, listed or carried. Renders `👤 N for a human` in the status line and a `👤 **For a human**` item; it isn't a finding and doesn't block merging. `ready_table.py` lists every one under For a human, whatever the PR's state. The script carries linked lines forward from the last summary and drops each once the reviewer has reacted 👍 to its answer; the dry run warns about a line with no answer link |
| `human_retired` | answer links (`…/pull/<N>#discussion_r<id>` or `#issuecomment-<id>`) of earlier `human` lines to drop before the reviewer 👍s them: the author has since named an issue that tracks the finding, which needs no human check |
| `tracked` | one line per earlier finding the author deferred to an issue (one they asked us to file, or one they named): `<finding title>: #<issue>`. Renders a `🔗 **Tracked**` item in the summary, which is where the issue link goes: nobody replies on the PR with it. Not a finding; doesn't block merging and doesn't count toward `summary.items`' limit. The script carries earlier lines forward from the last summary (a new line replaces one naming the same issue), so list only new ones; the dry run warns about a line that names no issue |
| `pr_body_ok` | optional: paths of `check_pr_body.py` PATH hits you read and found named on purpose (a doc the body points at, a file the PR renames), exactly as it prints them between the backticks. The dry run then stops asking for a PR-body finding for them, and warns about an entry that matches no current PATH hit |
| `stack` | stacked PRs only: paste `scripts/stack.py <N> --json`. Renders `Stack: #a → **#b** → #c · reviewed as a unit at <tip>`; each `fixed_later` entry (`pr`, `text`, optional old finding `id`) becomes a `✅ Fixed later in the stack by #m` item, and that old comment is resolved with the same reason. Omit for a standalone PR |

## Reruns

Run the review again, rewrite `findings.json`, dry-run, post. The script:

- edits an agent comment in place when its finding is still reported but the
  text changed, and leaves it alone when unchanged;
- replies "✅ No longer reported at `<sha>`" and resolves the thread when a
  finding is gone (e.g. the author fixed it);
- counts a gone finding as "withdrawn", not "fixed", in the summary when its
  thread has an agent reply starting "🤖 Withdrawn" (reply that way, by hand,
  when withdrawing a wrong finding, then drop it from `findings.json`);
- posts new findings in one new review;
- keeps the one summary comment as the PR's last comment: it posts the new
  summary and deletes every earlier one, duplicates included (and any legacy `# Review report — #N`
  comment), so authors don't miss it under newer activity. It is left alone
  only when unchanged and nothing has been posted on the PR since.
