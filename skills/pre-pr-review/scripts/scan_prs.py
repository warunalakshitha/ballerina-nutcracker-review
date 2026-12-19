"""List open PRs needing review: NEW (no summary of ours yet), MOVED (head differs from the
commit our last summary reviewed), REPLIED (head unchanged, but a human replied on one of our finding threads, or
the PR author commented on the PR, after our last summary), CIFAIL (head unchanged, but a check at it finished with a
failure after our last summary was written, e.g. CI still pending when we reviewed; listed before the other
head-unchanged states, since a summary refresh would hide it) or CHECKED (head unchanged, and we reacted 👍 to the
answer a 👤 For a human line links), EDITED (head unchanged, the summary still lists a 📝 Commit/PR item, and the PR
title or body changed since it was written), OVERTAKEN (head unchanged, not conflicting, a fix PR title, the PR adds corpus/bal fixtures, and main
got fix or feat commits touching its non-test files since our last summary), or REFORMAT (head unchanged, summary written in an older
layout; conflicting PRs are left out). All but CIFAIL and OVERTAKEN need a summary refresh, not a code re-review. Skips drafts, PRs approved at their current head and don't-merge/dnm/hold/wip labels.
Fetch failures print ERR, never NEW. REST only (works in Claude Code cloud sessions).

A PR whose head was pushed less than SETTLE_MINUTES ago (default 30) is left out, so a burst of pushes is
reviewed once, at its final commit; it's named on stderr as SETTLING and shows up in a later scan."""
import os
import re
import sys
from datetime import datetime, timedelta, timezone

from ghrest import (GhError, failed_after, mergeability, open_prs, overtaking_commits, pr_detail, pushed_at,
                    replies_since_summary, review_decision, skipped_by_label, summary_comments, checked_human, text_edited)

SUMMARY_FORMAT = 2  # post_review.py's SUMMARY_FORMAT


def summary_format(body):
    m = re.search(r"<!-- pre-pr-review:summary [^>]*\bfmt=(\d+)", body)
    return int(m.group(1)) if m else 1


SETTLE = timedelta(minutes=float(os.environ.get("SETTLE_MINUTES", "30")))


def main():
    for p in sorted(open_prs(), key=lambda p: p["number"], reverse=True):
        if p["draft"] or skipped_by_label(p):
            continue
        n, sha = p["number"], p["head"]["sha"]
        try:
            if review_decision(n, p["head"]["sha"]) == "APPROVED":
                continue
            comments = summary_comments(n)
            bodies = [c["body"] for c in comments]
            merge = mergeability(pr_detail(n))
        except GhError as e:
            print(n, "ERR", sha[:9], e)
            continue
        shas = re.findall(r"reviewed `([0-9a-f]{7,40})", bodies[-1]) if bodies else []
        if shas and sha.startswith(shas[-1]):
            try:
                failed = failed_after(sha, comments[-1]["updated_at"])
                replies = replies_since_summary(n, p["user"]["login"])
                overtaken = overtaking_commits(n, comments[-1]["updated_at"]) if (p["base"]["ref"] == "main" and merge != "CONFLICTING"
                                                                                and re.match(r"fix(\(|!|:)", p["title"])) else []
            except GhError as e:
                print(n, "ERR", sha[:9], e)
                continue
            if failed:
                print(n, "CIFAIL", sha[:9], ",".join(sorted(set(failed))), merge)
            elif overtaken:
                print(n, "OVERTAKEN", sha[:9], " ".join(c[:9] for c in overtaken), merge)
            elif replies:
                print(n, "REPLIED", sha[:9], f"{replies} new", merge)
            elif checked := checked_human(bodies[-1]):
                print(n, "CHECKED", sha[:9], f"{checked} checked", merge)
            elif text_edited(bodies[-1], p):
                print(n, "EDITED", sha[:9], merge)
            elif summary_format(bodies[-1]) < SUMMARY_FORMAT and merge != "CONFLICTING":
                print(n, "REFORMAT", sha[:9], merge)
            continue
        try:
            age = datetime.now(timezone.utc) - pushed_at(sha)
        except GhError as e:
            print(n, "ERR", sha[:9], e)
            continue
        if age < SETTLE:
            print(n, "SETTLING", sha[:9], f"pushed {int(age.total_seconds() // 60)} min ago", file=sys.stderr)
            continue
        if not shas:
            print(n, "NEW", sha[:9], merge)
        elif not sha.startswith(shas[-1]):
            print(n, "MOVED", shas[-1], "->", sha[:9], merge)


if __name__ == "__main__":
    main()
