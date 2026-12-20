"""Print Markdown tables of open PRs in ballerina-nutcracker/ballerina: Can merge (merge-queue PRs first,
in queue order), Approved at least once (PRs a human approved at some commit, with whether only a rebase came
since), Cannot merge (with why; a queued PR with open findings is flagged there), and Drafts and held (drafts and
don't-merge/dnm/hold/wip labels, which aren't reviewed). A PR taken out of the merge queue and not re-added stays in
Can merge or Cannot merge with a note saying so, and in Approved at least once.

A PR can merge when all of these hold:
- open, not a draft, no don't-merge/dnm/hold/wip label
- GitHub reports it mergeable (no conflicts); a conflicting PR reviewed at its head still lists its open findings
- no CI check on the head failed (skipped/neutral count as passed; pending ones show as "after CI pending").
  Codecov checks (codecov/patch, codecov/project) are advisory: a failed one is noted on the row, never blocks
- a stacked PR otherwise clean is listed too, as "blocked on stack", naming the lowest PR below it that can't
  merge yet (or the bottom PR to merge first when all below are clean); one whose base PR conflicts or is gone
  stays under Cannot merge
- our latest "PR review summary" reviewed the current head and reports 0 findings, not counting 📝 Commit/PR ones
  (commit history, PR title or body): those leave the PR under Can merge with a warning to fix them first,
  since a merge-commit or rebase merge lands the commits as they are
- none of our finding threads is unresolved
A change request doesn't block: the Can merge row lists who requested changes.
A human approval at the current head stands in for our review (scan_prs.py skips such PRs): with no review of
ours at that head, the PR can merge on the other checks alone, and its row says it had human review only.
Findings the summary still lists count as closed when the author has replied to every one; the PR's row in
Can merge or Cannot merge says how many, for a manual check. A "👤 For a human" item in our summary (an author's
answer to one of our findings, linked) doesn't block merging; the For a human table lists every one, whatever the
PR's state, until the reviewer reacts 👍 to the answer and the next round drops it.

REST only (works in Claude Code cloud sessions). A PR whose data can't be fetched is listed
under "Could not check".
"""
import functools
import re
from concurrent.futures import ThreadPoolExecutor

from ghrest import DONT_MERGE, REPO, GhError, api, ci_state, merge_queue, mergeability, open_prs, pr_detail, review_decision, \
    skipped_by_label, summaries, answered_findings, unresolved_finding_threads, changes_requested_by, unresolved_other_threads, \
    COMMIT_LABEL, code_findings, status_counts

WORKERS = 8  # PRs fetched at once; more risks GitHub's secondary rate limit

# Stack members share base PRs, so fetch each PR's detail once.
detail = functools.lru_cache(maxsize=None)(pr_detail)
summaries = functools.lru_cache(maxsize=None)(summaries)
answered_findings = functools.lru_cache(maxsize=None)(answered_findings)
review_decision = functools.lru_cache(maxsize=None)(review_decision)
ci_state = functools.lru_cache(maxsize=None)(ci_state)


def advisory(check):
    """Coverage checks report, they don't gate: a low or zero patch coverage leaves the PR mergeable."""
    return check.lower().startswith("codecov")


def ci_failures(sha):
    """(blocking failed checks, advisory failed checks, pending count) for a commit."""
    failed, pending = ci_state(sha)
    return [c for c in failed if not advisory(c)], [c for c in failed if advisory(c)], pending


@functools.lru_cache(maxsize=None)
def timeline(n):
    return tuple(api(f"repos/{REPO}/issues/{n}/timeline", paginate=True) or [])


def queue_removal(n):
    """(time, actor) of the PR's last removal from the merge queue when it hasn't been re-added since, else None."""
    last = None
    for e in timeline(n):
        if e.get("event") == "added_to_merge_queue":
            last = None
        elif e.get("event") == "removed_from_merge_queue":
            last = (e["created_at"][:16].replace("T", " "), (e.get("actor") or {}).get("login", "?"))
    return last


def _bot(user):
    return (user or {}).get("type") == "Bot" or (user or {}).get("login", "").endswith("[bot]")


def approvals(n):
    """Each human reviewer's latest approval of the PR, whatever commit it was given on, oldest first:
    [(login, commit sha, submitted at, dismissed)]. A dismissed review reads as DISMISSED in the reviews list
    (GitHub dismisses stale approvals on push), so the timeline's review_dismissed events say which were approvals."""
    dismissed = {(e.get("dismissed_review") or {}).get("review_id") for e in timeline(n)
                 if e.get("event") == "review_dismissed"
                 and (e.get("dismissed_review") or {}).get("state", "").lower() == "approved"}
    latest = {}
    for r in api(f"repos/{REPO}/pulls/{n}/reviews?per_page=100", paginate=True) or []:
        if _bot(r.get("user")) or not r.get("commit_id"):
            continue
        if r["state"] == "APPROVED" or (r["state"] == "DISMISSED" and r["id"] in dismissed):
            latest[r["user"]["login"]] = (r["user"]["login"], r["commit_id"], r.get("submitted_at") or "",
                                          r["state"] == "DISMISSED")
    return sorted(latest.values(), key=lambda a: a[2])


def _pr_diff(base, sha):
    """{file: changed lines} of a PR at commit `sha` against its merge base with `base`: only the added and removed
    lines, so a rebase that moves hunks or changes the context lines around them compares equal; None when GitHub
    truncates the file list."""
    files = api(f"repos/{REPO}/compare/{base}...{sha}", tries=1).get("files") or []
    if len(files) >= 300:
        return None
    diff = {}
    for f in files:
        patch = f.get("patch")
        body = [l for l in patch.split("\n") if l[:1] in "+-"] if patch is not None else f["sha"]
        diff[f["filename"]] = (f["status"], f.get("previous_filename"), body)
    return diff


def regenerated(path):
    """Files a rebase regenerates: corpus goldens (BIR lock ids shift as main grows) and the coverage counts in
    README.md and doc/library/README.md."""
    return (path.startswith("corpus/") and not path.endswith(".bal")) or path in ("README.md", "doc/library/README.md")


def since_approval(p, sha):
    """What changed in the PR since an approval of `sha`: at head, rebase only (same diff), or the changed files."""
    if sha == p["head"]["sha"]:
        return "at head"
    try:
        old, new = _pr_diff(p["base"]["ref"], sha), _pr_diff(p["base"]["ref"], p["head"]["sha"])
    except (GhError, AttributeError):
        return f"couldn't compare with `{sha[:9]}`"
    if old is None or new is None:
        return f"too many files to compare with `{sha[:9]}`"
    if old == new:
        return f"rebase only (same diff as `{sha[:9]}`)"
    changed = sorted(f for f in old.keys() | new.keys() if old.get(f) != new.get(f))
    gen = [f for f in changed if regenerated(f)]
    code = [f for f in changed if not regenerated(f)]

    def files(fs):
        return f"{len(fs)} file{'s' if len(fs) > 1 else ''} (" + ", ".join(f"`{f.rsplit('/', 1)[-1]}`" for f in fs[:3]) \
            + (", …" if len(fs) > 3 else "") + ")"
    if not code:
        return f"rebase, regenerated files differ from `{sha[:9]}`: {files(gen)}"
    return f"changed since `{sha[:9]}`: {files(code)}" + (f", plus {len(gen)} regenerated" if gen else "")


SINCE_ORDER = ("at head", "rebase only", "rebase, regenerated", "changed", "too many", "couldn't")


def latest_summary(n):
    bodies = summaries(n)
    return bodies[-1] if bodies else ""


def stack_blocker(p, by_head):
    """Why a stacked PR can't be reviewed yet, walking its base PRs down to the default branch, or None.
    The round reviews a stack only when it merges into main, so a conflicting base PR blocks every
    PR above it even though GitHub reports each one mergeable into its own base."""
    seen, cur = {p["number"]}, p
    while cur["base"]["ref"] != p["base"]["repo"]["default_branch"]:
        base = cur["base"]["ref"]
        q = by_head.get(base)
        if q is None:
            owner = REPO.split("/")[0]
            closed = api(f"repos/{REPO}/pulls?state=closed&head={owner}:{base}&per_page=10") or []
            merged = next((c for c in closed if c.get("merged_at")), None)
            if merged:
                return f"base #{merged['number']} already merged; rebase onto {p['base']['repo']['default_branch']}"
            return f"base branch `{base}` has no open PR"
        if q["number"] in seen:
            return None
        seen.add(q["number"])
        if mergeability(detail(q["number"])) == "CONFLICTING":
            return f"stacked on conflicting #{q['number']}"
        cur = q
    return None


def human_checks(p):
    """'👤 For a human' items in our latest summary (authors' answers to check), even if the PR moved since."""
    body = latest_summary(p["number"])
    return [line.split("·", 1)[1].strip() for line in body.splitlines() if line.startswith("- 👤 **For a human** ·")]


def reviewed_at_head(p):
    """Whether our latest summary reviewed the PR's current head."""
    shas = re.findall(r"reviewed `([0-9a-f]{7,40})", latest_summary(p["number"]))
    return bool(shas) and p["head"]["sha"].startswith(shas[-1])


def commit_items(p):
    """📝 Commit/PR findings our summary lists at the PR's current head (0 if it reviewed an older head)."""
    if not reviewed_at_head(p):
        return 0
    return status_counts(latest_summary(p["number"])).get(COMMIT_LABEL, 0)


def commit_warning(k):
    return f" · ⚠️ fix {k} Commit/PR item{'s' if k > 1 else ''} first (squash, reword or rebase)" if k else ""


def findings_blocker(n, body):
    """Why our findings at the reviewed head block the PR, or None.

    Findings the author answered (declined, deferred) count as closed, though the summary still lists them.
    Commit/PR findings don't block: the Can merge row warns about them instead."""
    open_code = code_findings(body)
    answered = open_code and answered_findings(n, body)
    if open_code and not answered:
        counts = [f"{k} {label}{'s' if label == 'Nit' and k > 1 else ''}" for label, k in status_counts(body).items()]
        return "open findings" + (": " + ", ".join(counts) if counts else "")
    if not answered and unresolved_finding_threads(n):
        return "unresolved finding threads"
    return None


def why_not_ready(p, by_head):
    n, sha = p["number"], p["head"]["sha"]
    merge = mergeability(detail(n))
    if merge == "CONFLICTING":
        # A conflict mustn't hide findings the author still has to fix: list them first, then the conflict.
        findings = reviewed_at_head(p) and findings_blocker(n, latest_summary(n))
        return f"{findings} · also conflicting" if findings else "conflicting"
    if merge != "MERGEABLE":
        return "mergeability unknown"
    body = latest_summary(n)
    if not reviewed_at_head(p):
        blocker = stack_blocker(p, by_head)
        if blocker:
            return blocker
        # scan_prs.py skips PRs a human approved at this head, so their review stands in for ours:
        # the checks below (change requests, threads, CI, stack) still apply, our old findings don't.
        if review_decision(n, sha) != "APPROVED":
            shas = re.findall(r"reviewed `([0-9a-f]{7,40})", body)
            if not shas:
                return "awaiting first review"
            return f"awaiting re-review: pushed since our review of `{shas[-1][:9]}`"
    else:
        findings = findings_blocker(n, body)
        if findings:
            return findings
    # A change request doesn't block: once the rest is clean it's usually stale (asked of an older head), so the
    # Can merge row lists who requested changes instead.
    other = unresolved_other_threads(n)
    if other:
        return "unresolved review threads: " + ", ".join(f"{k} {w}" for w, k in sorted(other.items()))
    failed, _, pending = ci_failures(sha)
    if failed:
        return "CI failed: " + ", ".join(failed[:3])
    # A clean stacked PR still can't land if the stack below it can't; stack_wait names the PR to merge first.
    blocker = stack_blocker(p, by_head)
    if blocker:
        return blocker
    if pending:
        return f"CI pending ({pending})"
    return None


def stack_below(p, by_head):
    """Open PRs under a stacked PR, from the one right below it down to the one based on the default branch."""
    chain, seen, cur = [], {p["number"]}, p
    while cur["base"]["ref"] != p["base"]["repo"]["default_branch"]:
        q = by_head.get(cur["base"]["ref"])
        if q is None or q["number"] in seen:
            break
        seen.add(q["number"])
        chain.append(q)
        cur = q
    return chain


def stack_status(chain, fetched):
    """Status of a clean stacked PR: the lowest PR below it that can't merge yet, or the bottom one to merge first."""
    blocking = None
    for q in chain:
        if q["draft"]:
            why = "draft"
        elif skipped_by_label(q):
            why = "held by label"
        elif fetched.get(q["number"]) is None:
            why = "could not check"
        else:
            r, waits = fetched[q["number"]][:2]
            why = None if not r or waits else GROUP_NAMES.get(group_of(r), group_of(r))
        if why:
            blocking = (q["number"], why)
    if blocking:
        return f"blocked on stack: #{blocking[0]} can't merge yet ({blocking[1]})"
    return f"blocked on stack: merge #{chain[-1]['number']} first"


# Order of the "Not ready" groups: what the PR author can act on first.
GROUPS = ["open findings", "unresolved finding threads", "unresolved review threads", "CI failed", "conflicting", "stacked on conflicting",
          "base #", "base branch", "awaiting re-review", "awaiting first review",
          "mergeability unknown", "could not check"]
GROUP_NAMES = {"base #": "base already merged", "base branch": "base branch has no open PR"}


def group_of(why):
    return next((g for g in GROUPS if why.startswith(g)), why)


def title(p, width):
    return p["title"][:width].replace("|", "\\|")


def link(p):
    return f"[#{p['number']}]({p['html_url']})"


def auto_merge(p):
    """Auto-merge lands a PR once GitHub's required checks and approvals pass, whatever our findings say."""
    am = p.get("auto_merge")
    if not am:
        return "—"
    return f"on ({am.get('merge_method', '?')}, {(am.get('enabled_by') or {}).get('login', '?')})"


def main():
    mergeable, blocked, parked, humans, approved = [], [], [], [], []
    prs = sorted(open_prs(), key=lambda p: p["number"])
    by_head = {p["head"]["ref"]: p for p in prs if (p["head"].get("repo") or {}).get("full_name") == REPO}
    queue_read = merge_queue({p["number"] for p in prs})
    queue = queue_read or {}
    def fetch(p):
        """Everything a reviewable PR's row needs from GitHub, or None when GitHub didn't answer."""
        try:
            why = why_not_ready(p, by_head)
            # 0 findings, mergeable, reviewed at head: with only CI left it counts as mergeable once CI passes.
            waits = bool(why) and why.startswith("CI pending")
            decision = review_decision(p["number"], p["head"]["sha"]) if why is None or waits else ""
            q = queue.get(p["number"])
            ours = reviewed_at_head(p)
            # Our old summary's findings don't apply to a head only a human reviewed.
            answered = answered_findings(p["number"], latest_summary(p["number"])) if ours else 0
            requested = changes_requested_by(p["number"]) if why is None or waits else []
            below = stack_below(p, by_head) if why is None or waits else []
            coverage = ci_failures(p["head"]["sha"])[1] if why is None or waits else []
            # Queued PRs are landing already; for the rest, any human approval, at head or earlier.
            approved_by = [] if q else approvals(p["number"])
            since = since_approval(p, approved_by[-1][1]) if approved_by else ""
            return (why, waits, decision, human_checks(p), answered, commit_items(p), q,
                    None if q else queue_removal(p["number"]), ours, requested, below, coverage, approved_by, since)
        except GhError:
            return None

    reviewable = [p for p in prs if not p["draft"] and not skipped_by_label(p)]
    # Each PR costs several sequential `gh` calls (about a second each) plus waits for GitHub's mergeability check,
    # so fetch PRs in parallel; the caches above may fetch a shared stack base twice, which is harmless.
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        fetched = dict(zip((p["number"] for p in reviewable), pool.map(fetch, reviewable)))
    for p in prs:
        if p["draft"]:
            parked.append((p, "draft"))
            continue
        if skipped_by_label(p):
            labels = [l["name"] for l in p.get("labels", []) if any(k in l["name"].lower() for k in DONT_MERGE)]
            parked.append((p, "label: " + ", ".join(labels)))
            continue
        row = fetched[p["number"]]
        if row is None:
            blocked.append((p, "could not check (GitHub didn't answer)"))
            continue
        why, waits, decision, checks, answered, commits, q, removal, ours, requested, below, coverage, approved_by, since = row
        if checks:
            humans.append((p, checks))
        note = f" ({answered} answered by the author, check by hand)" if answered else ""
        if not why or waits:
            note += commit_warning(commits)
            if requested:
                note += f" · changes requested by {', '.join(requested)}"
            if not ours:
                note += " · 👤 human review only (approved at head; ours is older or missing)"
            if coverage:
                note += f" · {', '.join(coverage)} failed (advisory)"
        if removal:
            # The queue rejected it (or someone took it out) and nobody re-added it. The queue takes only PRs
            # approved at their head; a push since the approval makes GitHub ask again.
            note += f" · removed from merge queue {removal[0]} UTC by {removal[1]}"
            if not why:
                note += ": re-queue it" if decision == "APPROVED" else ": needs an approval at head to re-queue"
        if approved_by:
            approved.append((p, approved_by, since, ("Cannot merge: " + why if why and not waits else "Can merge") + note))
        if why and not waits:
            # Queued with our findings still open: it lands anyway, so flag it.
            blocked.append((p, why + note + (f" · in merge queue (#{q[0]})" if q else "")))
        elif q:
            # The queue runs its own checks, so pending CI on the head doesn't matter here.
            mergeable.append((p, f"in merge queue (#{q[0]}, {q[1]})" + note, decision))
        elif below:
            # Clean, but it lands only after the PR below it in the stack merges.
            mergeable.append((p, stack_status(below, fetched) + (f", after {why}" if waits else "") + note, decision))
        else:
            mergeable.append((p, (f"after {why}" if waits else "ready") + note, decision))
    # Queued PRs first, in queue order; the rest keep PR order.
    mergeable.sort(key=lambda m: queue[m[0]["number"]][0] if m[0]["number"] in queue else len(queue) + 1)

    ready = sum(1 for _, s, _ in mergeable if s.startswith("ready"))
    in_queue = sum(1 for _, s, _ in mergeable if s.startswith("in merge queue"))
    on_stack = sum(1 for _, s, _ in mergeable if s.startswith("blocked on stack"))
    print("## Summary\n")
    print("| Open PRs | Count |")
    print("|---|---|")
    print(f"| **All open** | **{len(prs)}** |")
    print(f"| Can merge | {len(mergeable)} |")
    print(f"| ↳ in merge queue | {in_queue if queue_read is not None else '?'} |")
    print(f"| ↳ ready | {ready} |")
    print(f"| ↳ after CI | {len(mergeable) - ready - in_queue - on_stack} |")
    print(f"| ↳ blocked on stack | {on_stack} |")
    print(f"| Cannot merge | {len(blocked)} |")
    print(f"| Approved at least once (not queued) | {len(approved)} |")
    print(f"| For a human (answers to check) | {sum(len(h) for _, h in humans)} |")
    print(f"| Drafts | {sum(1 for _, w in parked if w == 'draft')} |")
    print(f"| Held by label (don't-merge/dnm/hold/wip) | {sum(1 for _, w in parked if w != 'draft')} |\n")
    print(f"## Can merge ({len(mergeable)})\n")
    if queue_read is None:
        print("Couldn't read the merge queue; a queued PR shows as `ready` here.\n")
    print("0 findings (📝 Commit/PR items aside: the Status column warns to fix them before merging, as a merge-commit or rebase merge lands commits as they are), no unresolved review threads (ours, humans' or CodeRabbit's), no conflicts, reviewed at the current head (by us, or approved there by a human: such rows say human review only), no failed CI check other than Codecov's (advisory: the Status column notes it). A stacked PR shows `blocked on stack`, naming the lowest PR below it that can't merge yet and why, or `merge #N first` with the bottom PR when every PR below it is clean.\n")
    print("| PR | Title | Author | Approval | Auto-merge | Status |")
    print("|---|---|---|---|---|---|")
    for p, state, decision in mergeable:
        print(f"| {link(p)} | {title(p, 70)} | {p['user']['login']} | "
              f"{decision.replace('_', ' ').lower()} | {auto_merge(p)} | {state} |")
    if not mergeable:
        print("| — | none | | | | |")

    # Rebase-only and approved-at-head PRs first: they can be re-approved and merged without a fresh review.
    approved.sort(key=lambda a: (next((i for i, k in enumerate(SINCE_ORDER) if a[2].startswith(k)), len(SINCE_ORDER)),
                                 a[0]["number"]))
    print(f"\n## Approved at least once ({len(approved)})\n")
    print("Open PRs a human approved at some commit, not in the merge queue: approvals GitHub dismissed on a push "
          "or rebase, and PRs taken out of the merge queue, count too. Since approval compares the PR's diff at the "
          "latest approval with its diff at head, added and removed lines only: `rebase only` means the change "
          "itself is the one approved, so it needs a re-approval, not a re-review; `rebase, regenerated files differ` "
          "means only corpus goldens or README coverage counts moved (check those). Board says where the PR stands in the tables above and below.\n")
    print("| PR | Title | Author | Approved by | Since approval | Board |")
    print("|---|---|---|---|---|---|")
    for p, by, since, board in approved:
        who = ", ".join(f"{login} (`{sha[:7]}`, {at[:10]}{', dismissed' if dismissed else ''})"
                        for login, sha, at, dismissed in by)
        print(f"| {link(p)} | {title(p, 60)} | {p['user']['login']} | {who} | {since} | {board} |")
    if not approved:
        print("| — | none | | | | |")

    if humans:
        print(f"\n## For a human ({len(humans)})\n")
        print("Authors' answers to our findings (declined, explained, or resolved without a change). They don't block merging. "
              "Check each one and react 👍 to the linked answer; the next review round drops it.\n")
        print("| PR | Title | Author | Check |")
        print("|---|---|---|---|")
        for p, items in humans:
            for h in items:
                cell = h.replace("|", "\\|")
                print(f"| {link(p)} | {title(p, 60)} | {p['user']['login']} | {cell} |")

    if blocked:
        counts = {}
        for _, why in blocked:
            counts[group_of(why)] = counts.get(group_of(why), 0) + 1
        order = {g: i for i, g in enumerate(GROUPS)}
        print(f"\n## Cannot merge ({len(blocked)})\n")
        print(" · ".join(f"{GROUP_NAMES.get(g, g)}: {n}" for g, n in sorted(counts.items(), key=lambda kv: order.get(kv[0], len(GROUPS)))))
        print("\nAuto-merge on a PR here merges it once GitHub's requirements pass, open findings or not.\n")
        print("| PR | Title | Author | Auto-merge | Why |")
        print("|---|---|---|---|---|")
        for p, why in blocked:
            print(f"| {link(p)} | {title(p, 60)} | {p['user']['login']} | {auto_merge(p)} | {why} |")


    # Not reviewed at all: drafts and PRs held by a don't-merge/dnm/hold/wip label.
    print(f"\n## Drafts and held ({len(parked)})\n")
    print("Not reviewed until the PR is marked ready or the label is removed.\n")
    print("| PR | Title | Author | Why |")
    print("|---|---|---|---|")
    for p, why in parked:
        print(f"| {link(p)} | {title(p, 60)} | {p['user']['login']} | {why} |")
    if not parked:
        print("| — | none | | |")



if __name__ == "__main__":
    main()
