#!/usr/bin/env python3
"""Check a PR's description against the repo's PR template (SKILL.md step 3.6).

Usage: $TOOLS/skills/pr-review/scripts/check_pr_body.py <PR number> [owner/repo]
  owner/repo defaults to ballerina-nutcracker/ballerina. REST only (works in cloud sessions).

The template is read from `.github/pull_request_template.md` at the PR's head, so this follows the template when it
changes, also for a PR stacked on the one that changes it. Reported, one line each:

  MISSING     a `## ` section of the template that the body doesn't have (e.g. a Goals/Design layout instead); skipped
              when the template tells authors to remove sections that don't apply
  EMPTY       a required section (Purpose, Approach) with nothing but the template's hint in it
  PLACEHOLDER the `Fixes #<Issue Number>` line left as is
  NO-ISSUE    no closing keyword (Fixes/Closes/Resolves #N), no non-closing link (Part of/Related to/Refs #N) and no
              line saying why there's no issue ("no issue", "No Nutcracker issue tracks this", "without an issue")
  CHECKBOX    a ticked checklist item the diff doesn't match: corpus tests ticked but no corpus or ls/corpus file added or
              changed; the subset doc ticked but no doc/lang/subset<N>.md or doc/library/subset<N>.md change
  CLOSED      a closing keyword (Fixes/Closes/Resolves, with or without a colon) names an issue of this repo that
              is already closed, so the PR fixes nothing it claims to
  PATH        a backticked path in the body that the PR doesn't add or change (a stale description after a
              commit was dropped, or a file the PR renamed away), or a corpus fixture stem without its extension
              (`foo-v`, `foo-e`, `foo-p`, `foo-fv`, ...) that no file the PR adds or changes is named after; a
              path without its extension matches the corpus files of every stage (`subset8/08-match/guard-v` for
              corpus/cfg/subset8/08-match/guard-v.txt). A path named only on lines that say it was replaced, deleted,
              removed or renamed, or is pre-existing, unchanged or out of scope, is skipped, and so is a bare
              numeric fragment of a fixture-name range (`5-e` in `cycle1-e` … `5-e`). Read each hit, since a
              body may also point at an unchanged file on purpose
  COUNT       a line that names one test file (`test_*.py`, `*_test.py` or `*_test.go`) and one count ("16 tests",
              "13 tests:") where the file at the PR head has a different number of `def test*` / `func Test*`
              functions (a stale count after fixes added or merged tests); a count of "new" tests is compared with
              the functions the PR adds (head minus merge base). Parametrized cases and subtests aren't counted, so
              read the file before raising it
  CASES       a clause (a line split at `;` and `. `) that names one `.bal` fixture and one count of its cases
              ("covers 31 cases", "72 checked output lines") where the fixture at the PR head has a different number
              of `// @output` markers (a stale count after cases were added); fixtures without `@output` markers and
              counts qualified as "new" are skipped
  LINK        a link to a blob, tree or commit of this repo (or the PR's head fork) pinned to a commit SHA that is
              neither one of the PR's commits nor on the default branch (a pre-rebase or dropped commit), or a
              blob/tree link whose path is missing at the PR head (a file the PR moved), unless the link is pinned
              to a commit on the default branch or its line says the path was replaced, removed or is pre-existing

CodeRabbit's auto-generated release-notes block is left out of every check: the author didn't write it.

GitHub lists at most 3000 files of a PR. Past that, the PR's files come from `git diff` between its merge base and
head when the current directory is a clone holding both commits; otherwise PATH and CHECKBOX are skipped with a
note on stderr.

Report everything as one PR-level Nit listing the problems, not one finding each. Exit status 1 when anything is
reported, 0 when the body matches the template.
"""
import base64
import json
import re
import subprocess
import sys
import urllib.parse

REQUIRED = ("Purpose", "Approach")
CLOSING = re.compile(r"\b(fix(e[sd])?|close[sd]?|resolve[sd]?):?\s+(#\d+|https://github\.com/\S+/issues/\d+)", re.I)
# A backticked token that may be a repo path; kept when it ends in a file extension, or has a slash and starts at
# a top-level directory or a corpus subset (so module names like `ballerina/tcp` are skipped).
PATH_TOKEN = re.compile(r"`([A-Za-z0-9_.{},*…/-]+)`")
FILE_EXT = re.compile(r"\.(go|bal|md|txt|txtar|toml|ya?ml|py|sh|json|mod)$")
# The subset doc checklist item names the doc itself; a ticked corpus item can name a corpus/lib/subset3/ path.
SUBSET_DOC_ITEM = re.compile(r"doc/(lang|library)/subset|subset<n>\.md|subset doc", re.I)
# A corpus fixture named by its stem, e.g. `start-action-cast-v` for corpus/bal/.../start-action-cast-v.bal.
FIXTURE_STEM = re.compile(r"^[a-z0-9][a-z0-9_-]*-f?[vep]$")
# Only the numeric suffix and kind of a fixture name, e.g. `5-e` ending a range `cycle1-e` … `5-e`: not a path.
STEM_FRAGMENT = re.compile(r"^\d+-f?[vep]$")
# A body line saying the path it names is meant to be absent from the diff.
NOT_CHANGED = re.compile(r"\b(replac|delet|remov|renam)(e[sd]?|ing)\b|\bout of scope\b|\bpre-?existing\b|\bunchanged\b", re.I)
CODERABBIT_BLOCK = re.compile(r"<!-- This is an auto-generated comment: release notes by coderabbit\.ai -->.*?"
                              r"(<!-- end of auto-generated comment: release notes by coderabbit\.ai -->|\Z)", re.S)
# A test file path anywhere inside backticks, also inside a command (`python3 .github/scripts/test_x.py`).
TEST_FILE = re.compile(r"[\w./-]*(?<![\w-])(?:test_[\w-]+\.py|[\w-]+_test\.(?:py|go))\b")
TEST_COUNT = re.compile(r"\b(\d+)\s+((?:new|unit|regression)\s+)*tests?\b", re.I)
BAL_FIXTURE = re.compile(r"`([\w./-]+\.bal)`")
CASE_COUNT = re.compile(r"\b(\d+)\s+(?:cases|(?:checked\s+)?@?output\s+lines)\b", re.I)
OUTPUT_MARKER = re.compile(r"//\s*@output\b")
REPO_LINK = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/(blob|tree|commit)/([^\s)\]>\"'#?]+)")
TEST_FUNC = {".py": re.compile(r"^\s*def test", re.M), ".go": re.compile(r"^func Test(?!Main\b)", re.M)}
NO_ISSUE = re.compile(r"\bno (\w+ )?issue\b|\bwithout an issue\b|\bissue: none\b"
                      r"|\b(part of|related to|relates to|refs?|see|follow-up (to|of))\s+(#\d+|https://github\.com/\S+/issues/\d+)", re.I)


def api(path, missing_ok=False):
    out, page, items = None, 1, []
    while True:
        sep = "&" if "?" in path else "?"
        r = subprocess.run(["gh", "api", f"{path}{sep}per_page=100&page={page}"], capture_output=True, text=True)
        if r.returncode != 0:
            if missing_ok and "404" in (r.stderr or r.stdout):
                return None
            sys.exit(f"gh api {path} failed: {(r.stderr or r.stdout).strip()[:200]}")
        out = json.loads(r.stdout)
        if not isinstance(out, list):
            return out
        items += out
        if len(out) < 100:
            return items
        page += 1


def test_funcs(repo, path, ref):
    """The number of test functions in path at ref, or None when the file isn't there."""
    src = api(f"repos/{repo}/contents/{path}?ref={ref}", missing_ok=True)
    if not src or "content" not in src:
        return None
    return len(TEST_FUNC[path[path.rindex("."):]].findall(base64.b64decode(src["content"]).decode()))


def stale_links(repo, n, pr, body, unchanged):
    """LINK problems: links pinned to a commit outside the PR and main, or to a path missing at the PR head."""
    repos = {repo.lower()} | ({pr["head"]["repo"]["full_name"].lower()} if pr["head"].get("repo") else set())
    main, head_ref = pr["base"]["repo"]["default_branch"], pr["head"]["ref"]
    commits, on_main, pins, missing, problems = None, {}, {}, {}, []
    for line in body.splitlines():
        for owner_repo, kind, rest in REPO_LINK.findall(line):
            if owner_repo.lower() not in repos:
                continue
            path = None
            if re.fullmatch(r"[0-9a-f]{7,40}(/.*)?", rest):
                sha, _, path = rest.partition("/")
                if commits is None:
                    commits = [c["sha"] for c in api(f"repos/{repo}/pulls/{n}/commits")]
                if not any(c.startswith(sha) for c in commits):
                    if sha not in on_main:
                        cmp = api(f"repos/{repo}/compare/{sha}...{main}", missing_ok=True)
                        on_main[sha] = bool(cmp) and cmp.get("status") in ("ahead", "identical")
                    if on_main[sha]:
                        continue
                    pins.setdefault(sha, []).append(rest)
            else:
                ref = next((r for r in (main, head_ref) if rest == r or rest.startswith(r + "/")), None)
                if ref is None:
                    continue
                path = rest[len(ref) + 1:]
            path = urllib.parse.unquote(path or "").rstrip("/")
            if kind == "commit" or not path or path in missing or path in unchanged or NOT_CHANGED.search(line):
                continue
            if api(f"repos/{repo}/contents/{urllib.parse.quote(path)}?ref={pr['head']['sha']}", missing_ok=True) is None:
                missing[path] = True
    for sha, links in pins.items():
        problems.append(f"LINK        {len(links)} link(s) pin {sha[:9]}, which is neither a commit of this PR nor on {main} "
                        "(a pre-rebase or dropped commit)")
    for path in missing:
        problems.append(f"LINK        a link points at `{path}`, which doesn't exist at the PR head")
    return problems


def local_diff(pr):
    """(changed, removed) file lists from `git diff` between the PR's merge base and head, when the current
    directory is a clone holding both commits; None otherwise."""
    git = lambda *a: subprocess.run(["git", *a], capture_output=True, text=True)
    base, head = pr["base"]["sha"], pr["head"]["sha"]
    if any(git("rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}").returncode for sha in (base, head)):
        return None
    mb = git("merge-base", base, head)
    if mb.returncode:
        return None
    r = git("diff", "--name-status", "--no-renames", "-z", mb.stdout.strip(), head)
    if r.returncode:
        return None
    parts = r.stdout.split("\0")
    changed = [f for st, f in zip(parts[::2], parts[1::2]) if st != "D"]
    removed = [f for st, f in zip(parts[::2], parts[1::2]) if st == "D"]
    return changed, removed


def sections(text):
    """{heading: body} for `## heading` blocks, with HTML comments removed."""
    text = re.sub(r"<!--.*?-->", "", text or "", flags=re.S)
    parts = re.split(r"^##\s+(.+?)\s*$", text, flags=re.M)
    return {h.strip(): b for h, b in zip(parts[1::2], parts[2::2])}


def meaningful(body, hint):
    lines = [l.strip() for l in body.splitlines() if l.strip()]
    return [l for l in lines if l != hint and l != "Fixes #<Issue Number>"]


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    n, repo = sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "ballerina-nutcracker/ballerina"
    pr = api(f"repos/{repo}/pulls/{n}")
    body = CODERABBIT_BLOCK.sub("", pr.get("body") or "")
    tpl = api(f"repos/{repo}/contents/.github/pull_request_template.md?ref={pr['head']['sha']}")
    template = base64.b64decode(tpl["content"]).decode()
    want, got = sections(template), sections(body)
    got_lower = {h.lower(): b for h, b in got.items()}
    problems = []
    optional = re.search(r"remove sections that do(?:n't| not) apply", template, re.I)
    for heading, tbody in want.items():
        if heading.lower() not in got_lower:
            if optional:
                continue
            problems.append(f"MISSING     section '## {heading}'")
        elif heading in REQUIRED:
            hint = next((l.strip() for l in tbody.splitlines() if l.strip().startswith(">")), None)
            if not meaningful(got_lower[heading.lower()], hint):
                problems.append(f"EMPTY       section '## {heading}' has only the template hint")
    if "Fixes #<Issue Number>" in body:
        problems.append("PLACEHOLDER 'Fixes #<Issue Number>' left unchanged")
    elif not CLOSING.search(body) and not NO_ISSUE.search(body):
        problems.append("NO-ISSUE    no 'Fixes #N' (or Closes/Resolves), no 'Part of #N' and no line saying why there's no issue")
    for m in CLOSING.finditer(body):
        ref = m.group(3)
        num = re.search(r"(\d+)$", ref).group(1)
        if ref.startswith("http") and f"github.com/{repo}/issues/" not in ref:
            continue
        issue = api(f"repos/{repo}/issues/{num}")
        if issue.get("state") == "closed":
            problems.append(f"CLOSED      '{m.group(0)}' names #{num}, which is already closed ({issue.get('state_reason')})")
    pr_files = api(f"repos/{repo}/pulls/{n}/files")
    files = [f["filename"] for f in pr_files if f["status"] != "removed"]
    gone = {f["filename"]: "deletes it" for f in pr_files if f["status"] == "removed"}
    gone.update({f["previous_filename"]: f"renames it to {f['filename']}" for f in pr_files if f.get("previous_filename")})
    complete = len(pr_files) >= pr["changed_files"]
    if not complete:
        local = local_diff(pr)
        if local:
            files, gone, complete = local[0], {f: "deletes it" for f in local[1]}, True
        else:
            print(f"note: PATH and CHECKBOX checks skipped: GitHub lists {len(pr_files)} of the PR's {pr['changed_files']} "
                  "changed files; rerun inside a clone holding the PR's base and head commits", file=sys.stderr)
    top = {e["name"] for e in api(f"repos/{repo}/contents?ref={pr['head']['sha']}") if e["type"] == "dir"}
    unchanged = ({t for line in body.splitlines() if NOT_CHANGED.search(line) for t in PATH_TOKEN.findall(line)}
                 - {t for line in body.splitlines() if not NOT_CHANGED.search(line) for t in PATH_TOKEN.findall(line)})
    for token in dict.fromkeys(PATH_TOKEN.findall(body)) if complete else ():
        if token in unchanged:
            continue
        if FIXTURE_STEM.match(token):
            if STEM_FRAGMENT.match(token):
                continue
            stem = lambda f: f.rsplit("/", 1)[-1].split(".", 1)[0]
            if any(stem(f) == token for f in files):
                continue
            what = next((f"; the PR {v}" for k, v in gone.items() if stem(k) == token), "")
            problems.append(f"PATH        `{token}` names a corpus fixture the PR doesn't add or change{what}")
            continue
        if FILE_EXT.fullmatch(token):
            continue
        first = token.split("/")[0]
        if not FILE_EXT.search(token) and ("/" not in token or first not in top and not re.match(r"subset\d+$", first)):
            continue
        prefix = re.split(r"[{*…]|\.\.\.", token)[0]
        if prefix != token:
            hit = lambda f: prefix in f
        else:
            path = token.rstrip("/")
            hit = lambda f: (f == path or f.endswith("/" + path) or f.startswith(path + "/") or f"/{path}/" in f
                             or f.startswith("corpus/") and re.sub(r"\.[^./]*$", "", f).endswith("/" + path))
        if any(hit(f) for f in files):
            continue
        what = next((f"; the PR {v}" for k, v in gone.items() if hit(k)), "")
        problems.append(f"PATH        `{token}` is named in the body but the PR doesn't add or change it{what}")
    merge_base = None
    for line in body.splitlines():
        tests = {t for code in re.findall(r"`([^`]+)`", line) for t in TEST_FILE.findall(code)}
        counts = list(TEST_COUNT.finditer(line))
        if len(tests) != 1 or len(counts) != 1:
            continue
        token, said, new = tests.pop(), int(counts[0].group(1)), bool(re.search(r"\bnew\b", counts[0].group(0), re.I))
        path = next((f for f in files if f == token or f.endswith("/" + token)), token)
        have = test_funcs(repo, path, pr["head"]["sha"])
        if have is None:
            continue
        if new:
            if merge_base is None:
                merge_base = api(f"repos/{repo}/compare/{pr['base']['sha']}...{pr['head']['sha']}")["merge_base_commit"]["sha"]
            have -= test_funcs(repo, path, merge_base) or 0
        if have != said:
            where = "the PR adds" if new else "the file at head has"
            problems.append(f"COUNT       `{token}`: the body says {counts[0].group(0)}, {where} {have}")
    for clause in re.split(r";|\.\s", body):
        fixtures, counts = set(BAL_FIXTURE.findall(clause)), CASE_COUNT.findall(clause)
        if len(fixtures) != 1 or len(counts) != 1:
            continue
        token = fixtures.pop()
        path = next((f for f in files if f == token or f.endswith("/" + token)), token)
        src = api(f"repos/{repo}/contents/{path}?ref={pr['head']['sha']}", missing_ok=True)
        if not src or "content" not in src:
            continue
        have = len(OUTPUT_MARKER.findall(base64.b64decode(src["content"]).decode()))
        if have and have != int(counts[0]):
            problems.append(f"CASES       `{token}`: the body says {counts[0]} cases, the fixture at head has {have} `@output` markers")
    problems += stale_links(repo, n, pr, body, unchanged)
    ticked = [l for l in body.splitlines() if re.match(r"\s*[-*]\s*\[[xX]\]", l)]
    if ticked and complete:
        if any("corpus test" in l.lower() for l in ticked) and not any(f.startswith(("corpus/", "ls/corpus/")) for f in files):
            problems.append("CHECKBOX    corpus tests ticked, but the PR adds or changes no file under corpus/ or ls/corpus/")
        if any(SUBSET_DOC_ITEM.search(l) for l in ticked) and not any(re.match(r"doc/(lang|library)/subset\d+\.md$", f) for f in files):
            problems.append("CHECKBOX    subset doc ticked, but the PR doesn't change doc/lang/subset<N>.md or doc/library/subset<N>.md")
    for p in problems:
        print(p)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
