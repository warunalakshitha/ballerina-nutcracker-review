"""Mark board retro items that waited on a PR which has since merged or closed.

Usage: python3 retro_ready.py <dir>
  <dir> holds the open retro items as one JSON file each (`ArtifactData query` of `retro` with `out_dir`;
  the files are under <dir>/retro/ or <dir> itself). An item waits on PR N when its description says
  "Once #N" or "Until #N" (any case). It is ready when every PR it waits on has merged or closed.

Prints one tab-separated line per item whose `ready` field must change: `<doc id>\t<ready text>`, where the
text is e.g. `#1612 merged 2026-12-07` or `#1624 closed unmerged 2026-12-09`. Items already carrying that
text are skipped, so an unchanged board prints nothing. The round writes each line as an `update` of
`retro/<doc id>` with `{"ready": <text>}` in its board batch (cloud-round.md §6.4).
Fetch failures print `ERR <doc id> #<N>` on stderr and leave the item as it is.
"""
import glob
import json
import os
import re
import sys

from ghrest import REPO, GhError, api

WAITS_ON = re.compile(r"\b(?:once|until)\s+#(\d+)\b", re.I)


def items(directory):
    sub = os.path.join(directory, "retro")
    for path in sorted(glob.glob(os.path.join(sub if os.path.isdir(sub) else directory, "*.json"))):
        doc = json.load(open(path))
        yield os.path.basename(path)[:-len(".json")], doc.get("data", doc)


def pr_state(n, cache={}):
    if n not in cache:
        pr = api(f"repos/{REPO}/pulls/{n}")
        if pr.get("merged_at"):
            cache[n] = f"#{n} merged {pr['merged_at'][:10]}"
        elif pr.get("state") == "closed":
            cache[n] = f"#{n} closed unmerged {(pr.get('closed_at') or '')[:10]}".rstrip()
        else:
            cache[n] = None
    return cache[n]


def main():
    if len(sys.argv) != 2:
        sys.exit("usage: retro_ready.py <dir>")
    for doc_id, item in items(sys.argv[1]):
        if (item.get("status") or "open") != "open":
            continue
        prs = sorted({int(n) for n in WAITS_ON.findall(item.get("description") or "")})
        if not prs:
            continue
        states = []
        for n in prs:
            try:
                states.append(pr_state(n))
            except GhError:
                print(f"ERR {doc_id} #{n}", file=sys.stderr)
                states.append(None)
        if all(states):
            text = "; ".join(states)
            if item.get("ready") != text:
                print(f"{doc_id}\t{text}")


if __name__ == "__main__":
    main()
