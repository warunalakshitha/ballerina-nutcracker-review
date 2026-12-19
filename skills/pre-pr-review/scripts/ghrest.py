"""REST-only GitHub helpers for the review scripts.

Claude Code cloud sessions block GraphQL (and so `gh pr list/view/checks --json`), so everything
here uses `gh api` REST routes, plus the `ccr/review_threads` route those sessions provide for
review threads. Every call is retried; a call that still fails raises GhError.
"""
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse

REPO = os.environ.get("REVIEW_REPO", "ballerina-nutcracker/ballerina")
ME = os.environ.get("REVIEWER", "warunalakshitha")
DONT_MERGE = ("merge", "dnm", "hold", "wip")


class GhError(RuntimeError):
    pass


def _get(path, tries):
    err = ""
    for i in range(tries):
        try:
            r = subprocess.run(["gh", "api", path], capture_output=True, text=True, timeout=120)
        except subprocess.TimeoutExpired:
            err = f"timed out: gh api {path}"
            time.sleep(3 * (i + 1))
            continue
        if r.returncode == 0:
            return json.loads(r.stdout) if r.stdout.strip() else None
        err = (r.stderr or r.stdout).strip()
        if i + 1 < tries:
            time.sleep(3 * (i + 1))
    raise GhError(err[:300])


def api(path, paginate=False, tries=4):
    """GET a REST path (relative to api.github.com). With paginate, returns the concatenated list.

    Pages are requested explicitly with `page=N`: `gh api --paginate` follows GitHub's Link
    headers, which use numeric `repositories/{id}` URLs that the cloud proxy rejects."""
    if not paginate:
        return _get(path, tries)
    items, page = [], 1
    sep = "&" if "?" in path else "?"
    if "per_page=" not in path:
        path += f"{sep}per_page=100"
        sep = "&"
    while True:
        batch = _get(f"{path}{sep}page={page}", tries) or []
        items += batch
        if len(batch) < 100:
            return items
        page += 1


def open_prs():
    return api(f"repos/{REPO}/pulls?state=open&per_page=100", paginate=True)


def skipped_by_label(pr):
    return any(any(k in label["name"].lower() for k in DONT_MERGE) for label in pr.get("labels", []))


def pushed_at(sha):
    """When a commit became a PR head, as a UTC datetime: the earliest check suite on it (CI starts on push,
    and rebases or amends make new commits), else the commit's committer date if CI hasn't started yet."""
    from datetime import datetime
    suites = (api(f"repos/{REPO}/commits/{sha}/check-suites?per_page=100") or {}).get("check_suites", [])
    times = [s["created_at"] for s in suites if s.get("created_at")]
    if not times:
        times = [api(f"repos/{REPO}/commits/{sha}")["commit"]["committer"]["date"]]
    return datetime.fromisoformat(min(times).replace("Z", "+00:00"))


def pr_detail(n):
    """Single-PR REST payload; `mergeable` is computed lazily by GitHub, so retry while it's null."""
    for _ in range(4):
        d = api(f"repos/{REPO}/pulls/{n}")
        if d.get("mergeable") is not None:
            return d
        time.sleep(3)
    return d


def mergeability(detail):
    m = detail.get("mergeable")
    return "MERGEABLE" if m is True else "CONFLICTING" if m is False else "UNKNOWN"


def review_decision(n, head):
    """APPROVED / CHANGES_REQUESTED / REVIEW_REQUIRED from each reviewer's latest decisive review.
    An approval counts only if it was given on `head`: after a push GitHub asks for review again,
    so an approval of an older commit means the PR still needs review (#701, #1422, #1465)."""
    latest = {}
    for r in api(f"repos/{REPO}/pulls/{n}/reviews?per_page=100", paginate=True):
        if r["state"] == "APPROVED" and r.get("commit_id") != head:
            latest[r["user"]["login"]] = "STALE"
        elif r["state"] in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[r["user"]["login"]] = r["state"]
    states = set(latest.values())
    if "CHANGES_REQUESTED" in states:
        return "CHANGES_REQUESTED"
    return "APPROVED" if "APPROVED" in states else "REVIEW_REQUIRED"


def changes_requested_by(n):
    """Reviewers whose latest decisive review (approve / request changes / dismissed) requests changes.
    GitHub keeps a change request in force across pushes until that reviewer approves or it's dismissed."""
    latest = {}
    for r in api(f"repos/{REPO}/pulls/{n}/reviews?per_page=100", paginate=True):
        if r["state"] in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[r["user"]["login"]] = r["state"]
    return sorted(u for u, s in latest.items() if s == "CHANGES_REQUESTED")


def summary_comments(n):
    """Our "PR review summary" comments, least recently updated first, so [-1] is the one
    post_review.py edits (it updates the most recently updated summary)."""
    ours = [c for c in api(f"repos/{REPO}/issues/{n}/comments?per_page=100", paginate=True)
            if c["user"]["login"] == ME and "PR review summary" in c["body"]]
    return sorted(ours, key=lambda c: c["updated_at"])


def summaries(n):
    """Bodies of summary_comments(n), in the same order."""
    return [c["body"] for c in summary_comments(n)]


def _test_or_doc(path):
    return path.startswith(("corpus/", "doc/")) or path.endswith(("_test.go", ".md")) or "/testdata/" in path


def overtaking_commits(n, since, base="main"):
    """Commits on `base` newer than `since` (our latest summary's last edit) that touch a non-test, non-doc file the
    PR changes, oldest first; only `fix` and `feat` commits count. Only for PRs that add `corpus/bal/` fixtures
    (those can be rerun on main to see whether main fixed the bug some other way, #1663); [] for others."""
    files = api(f"repos/{REPO}/pulls/{n}/files?per_page=100", paginate=True)
    if not any(f["status"] == "added" and f["filename"].startswith("corpus/bal/") for f in files):
        return []
    shas = {}
    for f in files:
        if f["status"] == "removed" or _test_or_doc(f["filename"]):
            continue
        for c in api(f"repos/{REPO}/commits?sha={base}&path={urllib.parse.quote(f['filename'])}&since={since}&per_page=100"):
            if re.match(r"(fix|feat)(\(|!|:)", c["commit"]["message"]):  # a chore or lint sweep can't fix a bug
                shas[c["sha"]] = c["commit"]["committer"]["date"]
    return sorted(shas, key=shas.get)


def _human(c):
    return c["user"].get("type") == "User" and c["user"]["login"] != ME


def replies_since_summary(n, author):
    """Human replies our latest summary hasn't taken in: replies by anyone but us on our finding threads
    (resolved or not), plus comments the PR author made on the PR itself (answers to PR-level findings),
    newer than that summary's last edit. 0 when there's no summary. Posting a summary always follows such a reply
    (post_review.py reposts it as the PR's last comment), so a refresh clears the count."""
    issue = api(f"repos/{REPO}/issues/{n}/comments?per_page=100", paginate=True)
    ours = [c for c in issue if c["user"]["login"] == ME and "PR review summary" in c["body"]]
    if not ours:
        return 0
    # Older posting runs edited the summary in place, so its last edit, not its creation, is when it was written.
    since = max(c["updated_at"] for c in ours)
    review = api(f"repos/{REPO}/pulls/{n}/comments?per_page=100", paginate=True)
    roots = {c["id"] for c in review
             if not c.get("in_reply_to_id") and c["user"]["login"] == ME and "pre-pr-review:finding" in c["body"]}
    count = sum(1 for c in review if c.get("in_reply_to_id") in roots and _human(c) and c["created_at"] > since)
    count += sum(1 for c in issue if c["user"]["login"] == author and _human(c) and c["created_at"] > since)
    return count


CODERABBIT_NOTES_RE = re.compile(r"<!-- This is an auto-generated comment: release notes by coderabbit\.ai -->.*?"
                                 r"<!-- end of auto-generated comment: release notes by coderabbit\.ai -->", re.S)
TEXT_HASH_RE = re.compile(r"<!-- pre-pr-review:summary [^>]*\btext=([0-9a-f]{8})")
COMMIT_PR_LINE = "📝 **Commit/PR**"


def pr_text_hash(pr):
    """Hash of the PR's title and body, written as text=<hash> in the summary marker. CodeRabbit's release-notes
    block is left out: CodeRabbit rewrites it on its own, and that isn't the author answering a finding."""
    import hashlib
    body = CODERABBIT_NOTES_RE.sub("", (pr.get("body") or "").replace("\r\n", "\n")).strip()
    return hashlib.sha256(f"{pr.get('title') or ''}\n{body}".encode()).hexdigest()[:8]


def text_edited(summary, pr):
    """True when the summary still lists a 📝 Commit/PR item and the PR's title or body changed since it was
    written. A title or body edit doesn't move the head and isn't a comment, so nothing else notices the author
    fixing one. A summary without text= (written before the hash existed) counts as edited, once."""
    if COMMIT_PR_LINE not in summary:
        return False
    m = TEXT_HASH_RE.search(summary)
    return not m or m.group(1) != pr_text_hash(pr)


HUMAN_ANSWER_RE = re.compile(r"^- 👤 \*\*For a human\*\* · .*https://github\.com/[^\s)]+/pull/\d+#(discussion_r|issuecomment-)(\d+)", re.M)


def checked_human(summary):
    """For-a-human lines in the summary whose linked answer (the line's last comment URL) we've reacted 👍 to (checked by the reviewer); the
    next summary post drops them (post_review.py)."""
    count = 0
    for kind, cid in HUMAN_ANSWER_RE.findall(summary):
        route = f"pulls/comments/{cid}" if kind == "discussion_r" else f"issues/comments/{cid}"
        try:
            reactions = api(f"repos/{REPO}/{route}/reactions?content=%2B1&per_page=100", paginate=True)
        except GhError:
            continue
        count += any(r["user"]["login"] == ME for r in reactions)
    return count


def graphql(q, args=(), tries=4):
    """Parsed `gh api graphql` output, or None if it fails after retries (cloud sessions may lack GraphQL)."""
    for i in range(tries):
        try:
            r = subprocess.run(["gh", "api", "graphql", "-f", f"query={q}", *args],
                               capture_output=True, text=True, timeout=120)
        except subprocess.TimeoutExpired:
            time.sleep(3 * (i + 1))
            continue
        if r.returncode == 0:
            return json.loads(r.stdout)
        time.sleep(3 * (i + 1))
    return None


def merge_queue(open_numbers, branch="main"):
    """{PR number: (position, state)} for the branch's merge queue, or None if it can't be read.
    GraphQL first (it has the queue's own state); cloud sessions block it, so fall back to REST."""
    owner, name = REPO.split("/")
    out = graphql('{repository(owner:"%s",name:"%s"){mergeQueue(branch:"%s"){entries(first:100)'
                  '{nodes{position state pullRequest{number}}}}}}' % (owner, name, branch), tries=1)
    if out is not None:
        mq = (out.get("data") or {}).get("repository", {}).get("mergeQueue") or {}
        return {e["pullRequest"]["number"]: (e["position"], e["state"].replace("_", " ").lower())
                for e in (mq.get("entries") or {}).get("nodes", []) if e.get("pullRequest")}
    return _merge_queue_rest(open_numbers, branch)


def _merge_queue_rest(open_numbers, branch):
    """Each queued PR has a `gh-readonly-queue/<branch>/pr-<N>-<base sha>` branch, built on the commit of the
    entry ahead of it (the first on <branch>'s head), so following that chain from <branch> gives queue order.
    Branches of PRs that are no longer open can linger; they're skipped. State comes from the branch's CI."""
    try:
        # No trailing slash: the cloud GitHub proxy rejects it ("Request path could not be canonicalized").
        refs = api(f"repos/{REPO}/git/matching-refs/heads/gh-readonly-queue/{branch}") or []
        head = api(f"repos/{REPO}/branches/{branch}")["commit"]["sha"]
    except GhError as e:
        print(f"merge queue: REST fallback failed too: {e}", file=sys.stderr)
        return None
    by_base = {}
    for r in refs:
        m = re.fullmatch(rf"refs/heads/gh-readonly-queue/{re.escape(branch)}/pr-(\d+)-([0-9a-f]{{40}})", r["ref"])
        if m and int(m.group(1)) in open_numbers:
            by_base[m.group(2)] = (int(m.group(1)), r["object"]["sha"])
    queue, sha = {}, head
    while sha in by_base and len(queue) < len(by_base):
        n, sha = by_base.pop(sha)
        queue[n] = len(queue) + 1
    # Entries the chain didn't reach (e.g. mid-rebuild after <branch> moved) go last, in PR order.
    for n, _ in sorted(by_base.values()):
        queue[n] = len(queue) + 1
    states = {}
    for r in refs:
        m = re.fullmatch(rf"refs/heads/gh-readonly-queue/{re.escape(branch)}/pr-(\d+)-[0-9a-f]{{40}}", r["ref"])
        if m and int(m.group(1)) in queue:
            failed, pending = ci_state(r["object"]["sha"])
            states[int(m.group(1))] = "checks failed" if failed else "awaiting checks" if pending else "checks passed"
    return {n: (pos, states.get(n, "queued")) for n, pos in queue.items()}


def review_threads(n):
    """[(first comment id, resolved)] per review thread. Cloud sessions serve the `ccr` route;
    elsewhere (a local gh login) that route doesn't exist, so fall back to GraphQL."""
    try:
        return [(t["comment_ids"][0], bool(t.get("resolved")))
                for t in api(f"repos/{REPO}/pulls/{n}/ccr/review_threads", tries=1) or [] if t.get("comment_ids")]
    except GhError:
        owner, name = REPO.split("/")
        q = ('query($n:Int!,$after:String){repository(owner:"%s",name:"%s"){pullRequest(number:$n)'
             '{reviewThreads(first:100,after:$after){pageInfo{hasNextPage endCursor}'
             'nodes{isResolved comments(first:1){nodes{databaseId}}}}}}}' % (owner, name))
        threads, after = [], None
        while True:
            args = ["-F", f"n={n}"] + (["-f", f"after={after}"] if after else [])
            out = graphql(q, args)
            if out is None:
                raise GhError(f"review threads for #{n}: neither ccr route nor GraphQL worked")
            rt = out["data"]["repository"]["pullRequest"]["reviewThreads"]
            threads += [(t["comments"]["nodes"][0]["databaseId"], t["isResolved"])
                        for t in rt["nodes"] if t["comments"]["nodes"]]
            if not rt["pageInfo"]["hasNextPage"]:
                return threads
            after = rt["pageInfo"]["endCursor"]


CODERABBIT = ("coderabbitai", "coderabbitai[bot]")


def _unresolved_firsts(n):
    comments = {c["id"]: c for c in api(f"repos/{REPO}/pulls/{n}/comments?per_page=100", paginate=True)}
    return [comments[i] for i, resolved in review_threads(n) if not resolved and i in comments]


COMMIT_LABEL = "Commit/PR"  # post_review.py's label for commit, PR title and PR body findings


def status_counts(summary):
    """{label: count} from the summary's status line, e.g. {"Nit": 2, "Commit/PR": 1}."""
    status = next((line for line in summary.splitlines() if "reviewed `" in line), "")
    return {"Nit" if label == "Nits" else label: int(k)
            for k, label in re.findall(r"\*\*(\d+) ([A-Za-z/]+)\*\*", status)}


def code_findings(summary):
    """Open findings that keep a PR from merging: every counted finding except Commit/PR ones."""
    return sum(k for label, k in status_counts(summary).items() if label != COMMIT_LABEL)


def answered_findings(n, summary):
    """Number of findings the summary still counts that the author has answered since: every unresolved finding
    thread of ours ends with a human's reply (a decline, a deferral or a question back), and the summary has no
    PR-level code finding (those have no thread to reply in). Commit/PR findings don't count either way. 0 when any finding is still unanswered.
    A finding whose thread was resolved isn't answered: a summary that counts more findings than there are answered
    threads still has open ones (an author can resolve a thread the summary keeps OPEN by rule, e.g. a data race)."""
    counted = code_findings(summary)
    if not counted or re.search(r"^- (🔴|🟡|🔵|❓) \*\*", summary, re.M):
        return 0
    comments = api(f"repos/{REPO}/pulls/{n}/comments?per_page=100", paginate=True)
    last = {}
    for c in sorted(comments, key=lambda c: c["created_at"]):
        last[c.get("in_reply_to_id") or c["id"]] = c
    replied = 0
    for c in _unresolved_firsts(n):
        if c["user"]["login"] != ME or "pre-pr-review:finding" not in c["body"]:
            continue
        end = last.get(c["id"], c)
        if end["user"]["login"] == ME or end["user"].get("type") != "User":
            return 0
        replied += 1
    return counted if replied >= counted else 0


def unresolved_finding_threads(n):
    """Number of our finding threads (first comment ours with a finding marker) that aren't resolved."""
    return sum(1 for c in _unresolved_firsts(n) if c["user"]["login"] == ME and "pre-pr-review:finding" in c["body"])


def unresolved_other_threads(n):
    """{"human": k, "CodeRabbit": m}: unresolved review threads that aren't our findings (other bots are ignored).
    A plain comment of ours (no finding marker) is a human thread too: unresolved_finding_threads skips it."""
    counts = {}
    for c in _unresolved_firsts(n):
        login, kind = c["user"]["login"], c["user"].get("type")
        ours = login == ME and "pre-pr-review:finding" in c["body"]
        who = "CodeRabbit" if login in CODERABBIT else "human" if kind == "User" and not ours else None
        if who:
            counts[who] = counts.get(who, 0) + 1
    return counts


def _latest_runs(sha):
    """All check runs on a commit, and the latest run of each check."""
    runs = []
    page = 1
    while True:
        d = api(f"repos/{REPO}/commits/{sha}/check-runs?per_page=100&page={page}")
        runs += d.get("check_runs", [])
        if len(runs) >= d.get("total_count", 0) or not d.get("check_runs"):
            break
        page += 1
    # A re-run or a newer workflow run (e.g. after a title edit) adds runs and leaves the old ones, often
    # cancelled, on the commit; only the latest run of each check counts. Run ids grow over time.
    latest = {}
    for c in runs:
        key = ((c.get("app") or {}).get("id"), c["name"])
        if key not in latest or c["id"] > latest[key]["id"]:
            latest[key] = c
    return runs, list(latest.values())


def ci_state(sha):
    """(failed check names, pending count) for a commit, from check runs and legacy statuses."""
    runs, latest = _latest_runs(sha)
    failed, pending = [], 0
    for c in latest:
        if c["status"] != "completed":
            pending += 1
        elif c["conclusion"] not in ("success", "skipped", "neutral"):
            failed.append(c["name"])
    statuses = (api(f"repos/{REPO}/commits/{sha}/status?per_page=100") or {}).get("statuses", [])
    if not runs and not statuses:
        return [], 1  # no CI has started yet (just pushed, or a fork PR awaiting workflow approval)
    for s in statuses:
        if s["state"] == "pending":
            pending += 1
        elif s["state"] != "success":
            failed.append(s["context"])
    return failed, pending


def failed_after(sha, since):
    """Names of checks on a commit that finished with a failure after the ISO time `since`: the latest run of each
    check, and each legacy status context's current state."""
    _, latest = _latest_runs(sha)
    failed = [c["name"] for c in latest if c["status"] == "completed"
              and c["conclusion"] not in ("success", "skipped", "neutral") and (c.get("completed_at") or "") > since]
    statuses = (api(f"repos/{REPO}/commits/{sha}/status?per_page=100") or {}).get("statuses", [])
    failed += [s["context"] for s in statuses if s["state"] in ("failure", "error") and s["updated_at"] > since]
    return failed
