#!/usr/bin/env python3
"""Post pre-pr-review findings to a GitHub PR as inline review comments.

Usage: post_review.py <findings.json> [--post] [--out <preview.md>] [--allow-moved-head] [--ignore-warnings]

Default is a dry run: nothing is written to GitHub, the exact comments that
would be posted go to <preview.md> (default: pr-comment.md next to
findings.json). --post performs the writes. Only `gh` is needed.

What gets posted:
  * each finding anchored to a changed line → one inline comment (one review);
    a line outside the diff falls back to a file-level comment, a file outside
    the diff to the summary
  * one short summary comment, always the PR's last comment: each run posts it
    anew and deletes every earlier one (a legacy "# Review report — #N" comment
    is replaced the same way); it is left alone only when unchanged and nothing
    has been posted on the PR since
  * earlier agent comments whose finding is gone → reply + resolve thread
    (the reply names the fixing PR when the finding's id is in
    stack.fixed_later)
With a "stack" block (from scripts/stack.py --json), the summary names the stack
and lists issues fixed by a later PR in the stack, and the post is refused when
any PR in the stack has moved since the review.
Every agent comment carries a hidden marker so reruns find their own comments.
A new finding within OVERLAP_LINES of someone else's inline comment (human,
CodeRabbit, other bot) is reported as an overlap warning so a duplicate can be
dropped from findings.json before posting.
"""
import argparse
import json
import os
import re
import subprocess
import sys

from ghrest import pr_text_hash

PREFIX = "🤖"
FINDING_MARKER = "<!-- pre-pr-review:finding id={} -->"
SUMMARY_MARKER = "<!-- pre-pr-review:summary pr={} diff={} skill={} -->"
# Summary layout version, written as fmt=<n> in the marker. 2: 📝 Commit/PR findings, linked For-a-human lines.
# scan_prs.py lists a summary at an older version as REFORMAT, and refresh_summary.py rebuilds it.
SUMMARY_FORMAT = 2
FINDING_ID_RE = re.compile(r"<!-- pre-pr-review:finding id=(\S+) -->")
ANSWERED_MARKER = "<!-- pre-pr-review:answered ids={} -->"
OPEN_MARKER = "<!-- pre-pr-review:open ids={} -->"  # inline findings the summary counts; refresh_summary.py reads it
ANSWERED_RE = re.compile(r"<!-- pre-pr-review:answered ids=(\S+) -->")
LEGACY_SUMMARY_PREFIX = "# Review report — #"
HUMAN_LINE_RE = re.compile(r"^- 👤 \*\*For a human\*\* · (.*)$", re.M)
# A finding the author deferred to an issue: the summary names the issue instead of a reply on the PR.
TRACKED_PREFIX = "🔗 **Tracked** · "
TRACKED_LINE_RE = re.compile(r"^- 🔗 \*\*Tracked\*\* · (.*)$", re.M)
ISSUE_REF_RE = re.compile(r"(?:/issues/|#)(\d+)\b")
# A For-a-human line the reviewer doubts; an agreed answer is settled by the "✅ No longer reported" reply.
DOUBT_RE = re.compile(r"; doubt: ")
# A human line links the author's answer (a thread reply, a PR comment, or our finding comment when the author
# resolved it without replying); the reviewer reacts 👍 to that comment once checked.
ANSWER_URL_RE = re.compile(r"https://github\.com/[^\s)]+/pull/\d+#(discussion_r|issuecomment-)(\d+)")
# "commit": commit history, PR title or PR body (squash, reword, rebase): not a code finding, so it doesn't keep
# a PR off ready_table.py's Can merge table; the row warns to fix it before merging instead.
SEVERITY_LABEL = {"important": "Important", "verify": "Verify", "nit": "Nit", "commit": "Commit/PR"}
SEVERITY_BADGE = {"important": "🔴", "verify": "🟡", "nit": "🔵", "commit": "📝"}
MAX_TITLE, MAX_BODY, MAX_SENTENCES = 80, 400, 3
MAX_SUMMARY_LINE, MAX_ITEMS, MAX_ITEM = 160, 5, 140
MAX_FIX = 60
MAX_CHECKED, MAX_CHECK = 4, 40
OVERLAP_LINES = 3

THREADS_QUERY = """
query($owner: String!, $name: String!, $num: Int!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $num) {
      reviewThreads(first: 100, after: $after) {
        pageInfo { hasNextPage endCursor }
        nodes { id isResolved comments(first: 1) { nodes { databaseId } } }
      }
    }
  }
}"""
RESOLVE_MUTATION = """
mutation($id: ID!) { resolveReviewThread(input: {threadId: $id}) { thread { isResolved } } }"""


def gh(*args, payload=None):
    cmd = ["gh", "api", *args]
    if payload is not None:
        cmd += ["--input", "-"]
    # A stalled GitHub response must not hang the run. Reads are retried; a write
    # that times out may still have landed, so stop and let the next dry run show it.
    is_write = payload is not None or any("mutation" in a for a in args)
    # Resolving a thread is idempotent, so it is retried like a read.
    retryable = not is_write or any("resolveReviewThread" in a or a.endswith("/resolve") for a in args)
    for attempt in range(3 if retryable else 1):
        try:
            r = subprocess.run(cmd, input=json.dumps(payload) if payload is not None else None,
                               capture_output=True, text=True, timeout=120 if is_write else 60)
            break
        except subprocess.TimeoutExpired:
            if not retryable or attempt == 2:
                sys.exit(f"gh {' '.join(args)[:80]} timed out{'; it may have been applied: re-run the dry run before posting again' if is_write else ''}")
    if r.returncode != 0:
        sys.exit(f"gh {' '.join(args)} failed:\n{r.stdout}{r.stderr}")
    return json.loads(r.stdout) if r.stdout.strip() else None


def paged(path):
    items, page = [], 1
    while True:
        batch = gh(f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}")
        items += batch
        if len(batch) < 100:
            return items
        page += 1


def commentable_lines(pr_files):
    """file → list of sets of RIGHT-side lines, one set per hunk (None: no patch)."""
    result = {}
    for f in pr_files:
        patch = f.get("patch")
        if patch is None:
            result[f["filename"]] = None
            continue
        hunks, line = [], 0
        for row in patch.splitlines():
            m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@", row)
            if m:
                line = int(m.group(1))
                hunks.append(set())
            elif row.startswith("-") or row.startswith("\\"):
                continue  # removed line, or "\ No newline at end of file" (not a file line)
            elif hunks:
                hunks[-1].add(line)
                line += 1
        result[f["filename"]] = hunks
    return result


def place(finding, lines):
    """Return 'line', 'file' or 'pr' for where this finding can be posted."""
    path = finding.get("path")
    if finding.get("anchor") == "pr" or not path or path not in lines:
        return "pr"
    hunks = lines[path]
    if finding.get("anchor") == "file" or hunks is None or not finding.get("line"):
        return "file"
    first = finding.get("start_line") or finding["line"]
    if any(first in h and finding["line"] in h for h in hunks):
        return "line"
    return "file"


def fence(lang, text):
    ticks = "````" if "```" in text else "```"
    return f"{ticks}{lang}\n{text.rstrip()}\n{ticks}"


def render_finding(f, where):
    sev = f["severity"]
    head = f"{PREFIX} {SEVERITY_BADGE[sev]} **{SEVERITY_LABEL[sev]}** · {f['kind']} — **{f['title']}**"
    parts = [FINDING_MARKER.format(f["id"]), head, f["body"].strip()]
    if f.get("code"):
        parts.append(fence(f["code"].get("lang", "ballerina"), f["code"]["text"]))
    if f.get("outputs"):
        out = "\n".join(f"{k}: {v}" for k, v in f["outputs"].items())
        parts.append("<details><summary>Output</summary>\n\n" + fence("text", out) + "\n</details>")
    if f.get("suggestion") is not None:
        if where == "line":
            parts.append(fence("suggestion", f["suggestion"]) if f["suggestion"] else "```suggestion\n```")
        elif f["suggestion"]:
            parts.append("Suggested change:\n" + fence(f.get("suggestion_lang", "ballerina"), f["suggestion"]))
    return "\n\n".join(parts)


# A reply starting with this marks the finding as withdrawn (wrong), so the summary
# counts it apart from fixed ones and it is never re-posted as fixed.
WITHDRAWN_PREFIX = "🤖 Withdrawn"


def coderabbit_thread_counts(roots, threads):
    """(unresolved, total) review threads started by CodeRabbit."""
    rabbit = [c for c in roots if c["user"]["login"].startswith("coderabbitai")]
    unresolved = sum(1 for c in rabbit if not threads.get(c["id"], (None, False))[1])
    return unresolved, len(rabbit)


def skill_commit(data):
    """The review-skill commit the review ran on: findings.json's `skill_commit`, else this checkout's HEAD.
    Not in the post-outbox Action, whose checkout is the latest main, not the round's commit."""
    if data.get("skill_commit"):
        return data["skill_commit"][:9]
    if os.environ.get("GITHUB_ACTIONS"):
        return ""
    r = subprocess.run(["git", "-C", os.path.dirname(os.path.abspath(__file__)), "rev-parse", "--short=9", "HEAD"],
                       capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""


def render_summary(data, placed, fixed, withdrawn=0, coderabbit=(0, 0), answered=0):
    counts = {s: sum(1 for f in data["findings"] if f["severity"] == s) for s in SEVERITY_LABEL}
    # Commit/PR items aren't findings: with only those left the PR reads "0 findings", and they follow the count.
    count_text = " · ".join(f"{SEVERITY_BADGE[s]} **{n} {SEVERITY_LABEL[s]}{'s' if n > 1 and s == 'nit' else ''}**"
                            for s, n in counts.items() if n and s != "commit") or "0 findings ✅"
    if counts["commit"]:
        count_text += f" · {SEVERITY_BADGE['commit']} **{counts['commit']} {SEVERITY_LABEL['commit']}** to fix before merge"
    tally = [f"{n} {word}" for n, word in ((fixed, "fixed"), (answered, "answered"), (withdrawn, "withdrawn")) if n]
    if tally:
        count_text += f" ({', '.join(tally)})"
    human = [h.strip() for h in data.get("human", []) if h.strip()]
    if human:
        count_text += f" · 👤 {len(human)} for a human"
    status = f"{count_text} · reviewed `{data['head_sha'][:9]}`."
    if line := data["summary"].get("line", "").strip():
        status += f" {line}"
    marker = SUMMARY_MARKER.format(data["pr"], data["reviewed_diff"][:8], data["skill_version"][:8])
    if commit := skill_commit(data):
        marker = marker.replace(" -->", f" tools={commit} -->")
    marker = marker.replace(" -->", f" fmt={SUMMARY_FORMAT} -->")
    if data.get("pr_text_hash"):
        marker = marker.replace(" -->", f" text={data['pr_text_hash']} -->")
    if data.get("answered"):
        marker += "\n" + ANSWERED_MARKER.format(",".join(data["answered"]))
    inline = [f["id"] for f, where in placed if where in ("line", "file", "kept")]
    if inline:
        marker += "\n" + OPEN_MARKER.format(",".join(inline))
    lines = [marker,
             f"## 🤖 PR review summary · #{data['pr']}", status]
    stack = data.get("stack")
    if stack and len(stack["prs"]) > 1:
        chain = " → ".join(f"**#{n}**" if n == data["pr"] else f"#{n}" for n in stack["prs"])
        lines.append(f"Stack: {chain} · reviewed as a unit at `{stack['tip_sha'][:9]}`.")
    if checked := data["summary"].get("checked", []):
        lines.append("Checked: " + " · ".join(f"{c.rstrip(' ✔')} ✔" for c in checked))
    rabbit_unresolved, rabbit_total = coderabbit
    if rabbit_total:
        done = " ✅" if not rabbit_unresolved else ""
        lines.append(f"CodeRabbit: {rabbit_unresolved} of {rabbit_total} threads unresolved{done}.")
    items = list(data["summary"].get("items", []))
    items += [f"👤 **For a human** · {h}" for h in human]
    items += [TRACKED_PREFIX + t for t in data.get("tracked", [])]
    items += [f"✅ Fixed later in the stack by #{f['pr']}: {f['text']}" for f in (stack or {}).get("fixed_later", [])]
    for f, where in placed:
        if where == "pr":
            loc = f" · `{f['path']}:{f['line']}`" if f.get("path") and f.get("line") else ""
            fix = f" **Fix:** {f['fix'].strip()}" if f.get("fix", "").strip() else ""
            # Title, fix and location are the line authors read; the evidence folds away under it.
            items.append(f"{SEVERITY_BADGE[f['severity']]} **{SEVERITY_LABEL[f['severity']]}** · {f['title'].rstrip('.')}.{fix}{loc}"
                         f" {FINDING_MARKER.format(f['id'])}\n  <details><summary>Details</summary>\n\n  "
                         + f["body"].strip().replace("\n", "\n  ") + "\n  </details>")
    if items:
        lines.append("")
        lines += [f"- {i}" for i in items]
    return "\n".join(lines) + "\n"


def brevity_warnings(data):
    warn = []
    s = data["summary"]
    if len(s.get("line", "")) > MAX_SUMMARY_LINE:
        warn.append(f"summary line is {len(s['line'])} chars (max {MAX_SUMMARY_LINE})")
    if len(s.get("items", [])) > MAX_ITEMS:
        warn.append(f"summary has {len(s['items'])} items (max {MAX_ITEMS})")
    warn += [f"summary item is {len(i)} chars (max {MAX_ITEM}): {i[:40]}…" for i in s.get("items", []) if len(i) > MAX_ITEM]
    if len(s.get("checked", [])) > MAX_CHECKED:
        warn.append(f"summary has {len(s['checked'])} checked entries (max {MAX_CHECKED})")
    warn += [f"checked entry is {len(c)} chars (max {MAX_CHECK}): {c}" for c in s.get("checked", []) if len(c) > MAX_CHECK]
    for f in data["findings"]:
        if f.get("keep_posted"):
            continue  # posted earlier and left as is
        fid = f["id"]
        if len(f.get("fix", "")) > MAX_FIX:
            warn.append(f"{fid}: fix is {len(f['fix'])} chars (max {MAX_FIX})")
        if len(f["title"]) > MAX_TITLE:
            warn.append(f"{fid}: title is {len(f['title'])} chars (max {MAX_TITLE})")
        body = f["body"].strip()
        sentences = len(re.findall(r"[.!?](\s|$)", re.sub(r"`[^`]*`", "x", body)))
        if len(body) > MAX_BODY or sentences > MAX_SENTENCES:
            warn.append(f"{fid}: body is {len(body)} chars / {sentences} sentences (max {MAX_BODY} / {MAX_SENTENCES})")
        if "<br>" in body or "\n|" in body:
            warn.append(f"{fid}: body has a table or <br>; put code in `code` instead")
        if f["severity"] == "commit" and f.get("anchor") != "pr":
            warn.append(f"{fid}: a commit finding is about commits, the PR title or body; anchor it on the PR (\"anchor\": \"pr\")")
        code = f.get("code")
        if code and code.get("lang", "ballerina") == "ballerina" and f.get("outputs") and not re.search(r"function main\b|^\s*service\b", code["text"], re.M):
            warn.append(f"{fid}: code has outputs but no `main`; make it a runnable program with @output/@error markers")
    return warn


def overlap_warnings(new_findings, others, threads):
    warn = []
    for f in new_findings:
        if not f.get("line"):
            continue
        lo, hi = (f.get("start_line") or f["line"]) - OVERLAP_LINES, f["line"] + OVERLAP_LINES
        for c in others:
            line = c.get("line") or c.get("original_line")
            if c["path"] != f["path"] or line is None or not lo <= line <= hi:
                continue
            state = "resolved" if threads.get(c["id"], (None, False))[1] else "open"
            text = " ".join(c["body"].split())[:80]
            warn.append(f"{f['id']}: overlaps {c['user']['login']}'s {state} comment at "
                        f"{c['path']}:{line} — drop if same concern: {text}…")
    return warn


_GRAPHQL = None


SHA_RE = re.compile(r"(?<![0-9A-Za-z/#])(?=[0-9a-f]*[a-f])(?=[0-9a-f]*\d)[0-9a-f]{7,40}(?![0-9A-Za-z])")
BARE_LINE = re.compile(r"^\s*[\])};,]*\s*$")


def sha_warnings(data, base, num, branches):
    """Commit SHAs named in finding, summary or fixed_later text that aren't on the PR, its stack or one of
    `branches` (the PR's base and the default branch), e.g. left over from before a force-push."""
    texts = [(f["id"], f"{f.get('title', '')} {f.get('body', '')}") for f in data["findings"]]
    s = data.get("summary", {})
    texts += [("summary", " ".join([s.get("line", ""), *s.get("items", [])]))]
    texts += [("fixed_later", f.get("text", "")) for f in (data.get("stack") or {}).get("fixed_later", [])]
    named = {(where, sha) for where, text in texts for sha in SHA_RE.findall(text)}
    if not named:
        return []
    prs = {num, *(int(n) for n in (data.get("stack") or {}).get("heads", {}))}
    known = [c["sha"] for n in prs for c in paged(f"{base}/pulls/{n}/commits")]
    warn = []
    for where, sha in sorted(named):
        if any(k.startswith(sha) for k in known):
            continue
        if any(subprocess.run(["gh", "api", f"{base}/compare/{b}...{sha}", "--jq", ".status"], capture_output=True,
                              text=True, timeout=60).stdout.strip() in ("behind", "identical") for b in branches):
            continue
        warn.append(f"{where}: commit {sha} is not on this PR, its stack or {' / '.join(branches)}; refresh the SHA")
    return warn


def anchor_warnings(placed, pr_files):
    """Findings anchored on a blank line or one holding only closing brackets: the cited line is off."""
    text = {}
    for f in pr_files:
        line = 0
        for row in (f.get("patch") or "").splitlines():
            m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@", row)
            if m:
                line = int(m.group(1))
            elif not row.startswith(("-", "\\")):
                text[(f["filename"], line)] = row[1:]
                line += 1
    return [f"{f['id']}: anchored on {f['path']}:{f['line']}, which is `{text[(f['path'], f['line'])].strip()}`; "
            "point it at the line the finding is about"
            for f, where in placed if where == "line" and BARE_LINE.match(text.get((f["path"], f["line"]), "x"))]


def body_warnings(data, repo, num, placed):
    """check_pr_body.py reports problems but no PR-level finding is about the body: the Nit was dropped.
    A PATH hit whose path is in `pr_body_ok` (read, and named on purpose) doesn't count; an entry matching no
    current PATH hit is stale."""
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "pr-review", "scripts", "check_pr_body.py")
    r = subprocess.run([sys.executable, script, str(num), repo], capture_output=True, text=True, timeout=300)
    if r.returncode not in (0, 1):
        return []
    hits = [" ".join(l.split()) for l in r.stdout.splitlines() if l.strip()] if r.returncode == 1 else []
    ok = set(data.get("pr_body_ok", []))
    path_of = lambda l: (re.match(r"PATH `([^`]+)`", l) or [None, None])[1]
    warn = [f"pr_body_ok: `{p}` matches no PATH line check_pr_body.py reports; drop it" for p in sorted(ok - {path_of(l) for l in hits})]
    lines = "; ".join(l for l in hits if path_of(l) not in ok)
    if not lines:
        return warn
    if any(where == "pr" and re.search(r"\bbody\b|description", f"{f['title']} {f['body']}", re.I) for f, where in placed):
        return warn
    return warn + [f"check_pr_body.py reports {lines}, but no PR-level finding covers the PR body; add the PR-body Commit/PR "
                   "finding (SKILL.md step 3.6), unless the author already answered it, or list a PATH hit you read and "
                   "found intentional in `pr_body_ok`"]


def answer_key(line):
    """The answer link: the line's last comment URL (evidence links may come before it)."""
    found = ANSWER_URL_RE.findall(line)
    return found[-1] if found else None


def checked_by(base, me, key):
    """True when `me` reacted 👍 to the answer comment: the reviewer has checked it."""
    kind, cid = key
    route = f"{base}/pulls/comments/{cid}/reactions" if kind == "discussion_r" else f"{base}/issues/comments/{cid}/reactions"
    try:
        return any(r["user"]["login"] == me and r["content"] == "+1" for r in paged(route))
    except SystemExit:
        return False  # the comment is gone: keep the line for a human to look at


def merge_human(data, old_summary, base, me):
    """Carry earlier For-a-human lines forward until the reviewer 👍s their answer; return the checked ones.
    A new line replaces an earlier one with the same answer link. Lines without an answer link (written before
    this rule) are only what findings.json lists. A line whose answer link is in `human_retired` (the author has
    since named an issue that tracks the finding) is dropped, whether carried or listed. So is a line without a
    `; doubt: ` clause: the reviewer agreed with that answer, and the thread's ✅ reply settles it."""
    lines = [h.strip() for h in data.get("human", []) if h.strip()]
    keys = {answer_key(h) for h in lines if answer_key(h)}
    retired = {answer_key(u) for u in data.get("human_retired", []) if answer_key(u)}
    prior = HUMAN_LINE_RE.findall(old_summary["body"]) if old_summary else []
    lines += [h.strip() for h in prior if answer_key(h) and answer_key(h) not in keys]
    for h in [h for h in lines if answer_key(h) in retired]:
        print(f"retired (human_retired): {h[:100]}")
    lines = [h for h in lines if answer_key(h) not in retired]
    for h in [h for h in lines if not DOUBT_RE.search(h)]:
        print(f"dropped (agreed answer, settled by the ✅ reply): {h[:100]}")
    lines = [h for h in lines if DOUBT_RE.search(h)]
    checked = [h for h in lines if answer_key(h) and checked_by(base, me, answer_key(h))]
    data["human"] = [h for h in lines if h not in checked]
    return checked


def issue_key(line):
    """The issue a Tracked line names: its last issue number (an issue URL or #N)."""
    refs = ISSUE_REF_RE.findall(line)
    return refs[-1] if refs else None


def merge_tracked(data, old_summary):
    """Tracked lines stay on the summary for the PR's life: carry earlier ones forward, one line per issue,
    a new line replacing an earlier one for the same issue."""
    lines = [t.strip() for t in data.get("tracked", []) if t.strip()]
    keys = {issue_key(t) for t in lines}
    prior = TRACKED_LINE_RE.findall(old_summary["body"]) if old_summary else []
    data["tracked"] = list(dict.fromkeys(lines + [t.strip() for t in prior if issue_key(t) not in keys]))


def tracked_warnings(data):
    return [f"tracked line names no issue (#<N> or an issue URL): {t[:60]}"
            for t in data.get("tracked", []) if t.strip() and not issue_key(t)]


def human_warnings(data):
    return [f"for-a-human line has no link to the author's answer, so it can't be checked off with 👍: {h[:60]}…"
            for h in data.get("human", []) if h.strip() and not answer_key(h)] + \
        [f"human_retired entry is not an answer link (…/pull/<N>#discussion_r<id> or #issuecomment-<id>): {u[:60]}"
         for u in data.get("human_retired", []) if not answer_key(u)]


def graphql_available():
    """Claude Code cloud sessions block GraphQL; they expose review threads through REST `ccr` routes instead."""
    global _GRAPHQL
    if _GRAPHQL is None:
        r = subprocess.run(["gh", "api", "graphql", "-f", "query={viewer{login}}"], capture_output=True, text=True, timeout=60)
        _GRAPHQL = r.returncode == 0
    return _GRAPHQL


def resolve_threads(owner, name, num):
    """comment databaseId → (thread handle, isResolved) for the first comment of each thread.

    The handle is the GraphQL thread id, or (without GraphQL) the first comment's id, which the
    `ccr` resolve route takes."""
    threads, after = {}, None
    if not graphql_available():
        for t in gh(f"repos/{owner}/{name}/pulls/{num}/ccr/review_threads") or []:
            if t.get("comment_ids"):
                first = t["comment_ids"][0]
                threads[first] = (first, bool(t.get("resolved")))
        return threads
    while True:
        args = ["graphql", "-f", f"query={THREADS_QUERY}", "-f", f"owner={owner}", "-f", f"name={name}", "-F", f"num={num}"]
        if after:
            args += ["-f", f"after={after}"]
        page = gh(*args)["data"]["repository"]["pullRequest"]["reviewThreads"]
        for t in page["nodes"]:
            if t["comments"]["nodes"]:
                threads[t["comments"]["nodes"][0]["databaseId"]] = (t["id"], t["isResolved"])
        if not page["pageInfo"]["hasNextPage"]:
            return threads
        after = page["pageInfo"]["endCursor"]


def resolve_thread(base, num, handle):
    if graphql_available():
        gh("graphql", "-f", f"query={RESOLVE_MUTATION}", "-f", f"id={handle}")
    else:
        gh(f"{base}/pulls/{num}/ccr/comments/{handle}/resolve", "-X", "POST")


def main():
    ap = argparse.ArgumentParser(description="Post pre-pr-review findings to a GitHub PR.")
    ap.add_argument("findings")
    ap.add_argument("--post", action="store_true", help="publish (default: dry run)")
    ap.add_argument("--out", help="preview path (default: pr-comment.md next to findings)")
    ap.add_argument("--allow-moved-head", action="store_true")
    ap.add_argument("--ignore-warnings", action="store_true", help="post even with brevity warnings")
    opts = ap.parse_args()
    post, allow_moved = opts.post, opts.allow_moved_head
    data = json.load(open(opts.findings))
    if data.get("pending_subtasks"):
        sys.exit("Not posted: findings.json still has pending_subtasks (verifications the coordinator hasn't run yet).")
    out = opts.out or os.path.join(os.path.dirname(os.path.abspath(opts.findings)), "pr-comment.md")
    repo, num = data["repo"], data["pr"]
    owner, name = repo.split("/")
    base = f"repos/{repo}"

    me = gh("user")["login"]
    pr = gh(f"{base}/pulls/{num}")
    head = pr["head"]["sha"]
    # The title and body this summary was checked against, so scan_prs.py can tell when the author edits them.
    data["pr_text_hash"] = pr_text_hash(pr)
    if head != data["head_sha"] and not allow_moved:
        sys.exit(f"PR head is {head[:9]}, findings are for {data['head_sha'][:9]}: re-review, "
                 "or pass --allow-moved-head if the PR diff is unchanged (e.g. a merge of main)")
    stack = data.get("stack") or {}
    for n, sha in stack.get("heads", {}).items():
        now = head if int(n) == num else gh(f"{base}/pulls/{n}")["head"]["sha"]
        if now != sha and not allow_moved:
            sys.exit(f"stack PR #{n} moved to {now[:9]} since the review at {sha[:9]}: re-review the stack")
    fixed_by = {f["id"]: f["pr"] for f in stack.get("fixed_later", []) if f.get("id")}

    pr_files = paged(f"{base}/pulls/{num}/files")
    lines = commentable_lines(pr_files)
    # A summary-only refresh (refresh_summary.py) lists inline findings already posted as `keep_posted`: they are
    # counted in the summary and their comments are left exactly as they are.
    placed = [(f, "kept" if f.get("keep_posted") else place(f, lines)) for f in data["findings"]]
    bodies = {f["id"]: render_finding(f, where) for f, where in placed if where != "kept"}

    review_comments = paged(f"{base}/pulls/{num}/comments")
    roots = [c for c in review_comments if not c.get("in_reply_to_id")]
    mine = [c for c in roots if c["user"]["login"] == me and FINDING_ID_RE.search(c["body"])]
    others = [c for c in roots if not FINDING_ID_RE.search(c["body"])]
    existing = {FINDING_ID_RE.search(c["body"]).group(1): c for c in mine}
    threads = resolve_threads(owner, name, num)

    plan = {"update": [], "new_line": [], "new_file": [], "resolve": []}
    moved = set()
    # Every still-reported finding, including ones now placed in the summary: their old inline
    # thread must not get "no longer reported" and be resolved.
    current = {f["id"] for f, where in placed}
    for f, where in placed:
        if where in ("pr", "kept"):
            continue
        old = existing.get(f["id"])
        if old and (old.get("line") is not None or where == "file"):
            if old["body"] != bodies[f["id"]]:
                plan["update"].append((old, f))
        else:
            if old and not threads.get(old["id"], (None, False))[1]:
                plan["resolve"].append(old)
                moved.add(f["id"])
            plan["new_line" if where == "line" else "new_file"].append(f)
    for fid, c in existing.items():
        if fid not in current and not threads.get(c["id"], (None, False))[1]:
            plan["resolve"].append(c)
    summary_only = bool(data.get("summary_only"))
    if summary_only:
        # Only the summary is rewritten: no inline comment is posted, edited or resolved.
        plan = {k: [] for k in plan}

    issue_comments = paged(f"{base}/issues/{num}/comments")
    # The most recently updated summary carries state forward; all earlier summaries are deleted on post.
    summaries = [c for c in issue_comments if c["user"]["login"] == me and (
        c["body"].startswith("<!-- pre-pr-review:summary") or c["body"].startswith(LEGACY_SUMMARY_PREFIX + str(num)))]
    old_summary = max(summaries, key=lambda c: c["updated_at"], default=None)
    # PR-level findings live in the summary, each item carrying its id marker; one gone since then counts too.
    summary_ids = FINDING_ID_RE.findall(old_summary["body"]) if old_summary else []
    all_ids = {f["id"] for f in data["findings"]}
    withdrawn_roots = {c["in_reply_to_id"] for c in review_comments
                       if c.get("in_reply_to_id") and c["user"]["login"] == me and c["body"].startswith(WITHDRAWN_PREFIX)}
    # Answered ids ride in the summary's hidden marker, so the list survives rounds even if an agent drops one.
    prior_answered = ANSWERED_RE.search(old_summary["body"]) if old_summary else None
    data["answered"] = sorted(set(data.get("answered", [])) | set(prior_answered.group(1).split(",") if prior_answered else []))
    checked_human = merge_human(data, old_summary, base, me)
    merge_tracked(data, old_summary)
    gone = [fid for fid in dict.fromkeys([*existing, *summary_ids]) if fid not in all_ids]
    withdrawn_ids = {fid for fid in gone if fid in existing and existing[fid]["id"] in withdrawn_roots}
    # Findings the author answered (declined, deferred to an issue, or resolved without a change) aren't "fixed".
    answered_ids = set(data.get("answered", [])) & set(gone) - withdrawn_ids
    summary = render_summary(data, placed, len(gone) - len(withdrawn_ids) - len(answered_ids), len(withdrawn_ids),
                             coderabbit_thread_counts(roots, threads), len(answered_ids))

    warnings = (brevity_warnings(data) + overlap_warnings(plan["new_line"] + plan["new_file"], others, threads)
                + sha_warnings(data, base, num, list(dict.fromkeys([pr["base"]["ref"], pr["base"]["repo"]["default_branch"]]))) + anchor_warnings(placed, pr_files) + body_warnings(data, repo, num, placed)
                + human_warnings(data) + tracked_warnings(data))
    write_preview(out, data, placed, bodies, plan, summary, old_summary, warnings, head, fixed_by)
    print(f"Preview: {out}")
    for h in checked_human:
        print(f"checked off (👍 on the answer): {h[:100]}")
    for w in warnings:
        print(f"warning: {w}")
    if not post:
        print("Dry run — nothing posted. Re-run with --post to publish.")
        return
    if brevity_warnings(data) and not opts.ignore_warnings:
        sys.exit("Not posted: fix the brevity warnings above, or pass --ignore-warnings.")

    commit = data["head_sha"]
    for old, f in plan["update"]:
        gh(f"{base}/pulls/comments/{old['id']}", "-X", "PATCH", payload={"body": bodies[f["id"]]})
    for c in plan["resolve"]:
        fid = FINDING_ID_RE.search(c["body"]).group(1)
        if fid in moved:
            reply = f"↪ Still open at `{head[:9]}`; the code moved, so this is re-posted on the current lines."
        elif fid in fixed_by:
            reply = f"✅ Fixed later in the stack by #{fixed_by[fid]}; fine as long as the stack lands together."
        else:
            reply = f"✅ No longer reported at `{head[:9]}`."
        # A retry after a timed-out resolve must not reply a second time.
        already_replied = any(r.get("in_reply_to_id") == c["id"] and r["user"]["login"] == me and
                              r["body"].startswith(("✅ No longer reported", "✅ Fixed later", "↪ Still open")) for r in review_comments)
        if not already_replied:
            gh(f"{base}/pulls/{num}/comments/{c['id']}/replies", payload={"body": reply})
        thread = threads.get(c["id"])
        if thread and not thread[1]:
            resolve_thread(base, num, thread[0])
    if plan["new_line"]:
        comments = []
        for f in plan["new_line"]:
            c = {"path": f["path"], "line": f["line"], "side": "RIGHT", "body": bodies[f["id"]]}
            if f.get("start_line") and f["start_line"] != f["line"]:
                c.update(start_line=f["start_line"], start_side="RIGHT")
            comments.append(c)
        gh(f"{base}/pulls/{num}/reviews", payload={
            "commit_id": commit, "event": "COMMENT", "body": f"{PREFIX} PR review — inline findings for `{commit[:9]}`.",
            "comments": comments})
    for f in plan["new_file"]:
        gh(f"{base}/pulls/{num}/comments", payload={
            "commit_id": commit, "path": f["path"], "subject_type": "file", "body": bodies[f["id"]]})
    # The summary is kept as the PR's last comment so authors see it: post it anew, then drop the old one.
    if summary_only and old_summary:
        # Edited in place: a layout refresh says nothing new to the author, so it shouldn't notify anyone.
        res = old_summary if old_summary["body"] == summary else \
            gh(f"{base}/issues/comments/{old_summary['id']}", "-X", "PATCH", payload={"body": summary})
    elif summary_is_last(old_summary, summary, plan, issue_comments, review_comments, base, num):
        res = old_summary
    else:
        res = gh(f"{base}/issues/{num}/comments", payload={"body": summary})
    # Every earlier summary goes, including duplicates left by another session.
    for c in summaries:
        if c["id"] != res["id"]:
            gh(f"{base}/issues/comments/{c['id']}", "-X", "DELETE")
    print(f"Summary: {res['html_url']}")
    print(f"Posted: {len(plan['new_line'])} inline, {len(plan['new_file'])} file-level, "
          f"{len(plan['update'])} updated, {len(plan['resolve'])} resolved")


def summary_is_last(old_summary, summary, plan, issue_comments, review_comments, base, num):
    """An unchanged summary that is still the newest thing on the PR is left alone (no notification)."""
    if not old_summary or old_summary["body"] != summary or plan["new_line"] or plan["new_file"] or plan["resolve"]:
        return False
    since = old_summary["created_at"]
    reviews = paged(f"{base}/pulls/{num}/reviews")
    return not any(c["id"] != old_summary["id"] and c["created_at"] > since for c in issue_comments) and \
        not any(c["created_at"] > since for c in review_comments) and \
        not any((r.get("submitted_at") or "") > since for r in reviews)


def write_preview(out, data, placed, bodies, plan, summary, old_summary, warnings, head, fixed_by):
    action = {id(f): "new" for f in plan["new_line"] + plan["new_file"]}
    action.update({id(f): "update" for _, f in plan["update"]})
    parts = [f"<!-- Dry-run preview for PR #{data['pr']} at {head[:9]}. Not posted. -->", ""]
    if warnings:
        parts += ["## Warnings", *[f"- {w}" for w in warnings], ""]
    state = ("new" if not old_summary else "edited in place (summary-only refresh)" if data.get("summary_only")
             else f"unchanged; kept if still the last comment, else reposted and old summaries deleted"
             if old_summary["body"] == summary else "reposted as last comment, old summaries deleted")
    parts += [f"## Summary comment ({state})", "", summary]
    for f, where in placed:
        if where == "pr":
            continue
        if where == "kept":
            parts += [f"## kept comment · {f['id']} · posted earlier, not touched", ""]
            continue
        loc = f"{f['path']}:{f.get('start_line') or f['line']}-{f['line']}" if where == "line" else f"{f['path']} (file)"
        parts += [f"## {where} comment · {loc} · {action.get(id(f), 'unchanged')}", "", bodies[f["id"]], ""]
    if plan["resolve"]:
        parts += ["## Resolve"]
        for c in plan["resolve"]:
            fid = FINDING_ID_RE.search(c["body"]).group(1)
            why = f"fixed later in the stack by #{fixed_by[fid]}" if fid in fixed_by else "no longer reported"
            parts.append(f"- comment {c['id']} ({fid}): reply \"{why}\" and resolve")
        parts.append("")
    with open(out, "w") as fh:
        fh.write("\n".join(parts))


if __name__ == "__main__":
    main()
