#!/usr/bin/env python3
"""List stdlib extern registrations the PR adds that pass a function literal instead of a named function.

Usage: $TOOLS/skills/pr-review/scripts/check_extern_closures.py [base-ref]
  base-ref defaults to origin/main (merge-base with HEAD is used). Run it inside the PR worktree.

Each `runtime.RegisterExternFunction` call takes a named function, not an inline closure (SKILL.md, "Native stdlib
externs"; stdlib-review.md, "Externs"). A closure over `rt` or `types` becomes a named
function returning `extern.NativeFunc`. For each `RegisterExternFunction(` call on a line the PR adds to a non-test
Go file under lib/stdlibs/, this reads the call's last argument at head:

  CLOSURE  <file>:<line> "<extern>": inline function literal
  CLOSURE  <file>:<line> "<extern>": <name>, a function literal bound at line <N>
           the argument is `name` or `name(...)` and the file assigns `name := func(` / `var name = func(`

Calls to a named function that returns `extern.NativeFunc` (`readBodyBytes(types)`) aren't reported.
Exit status 1 when anything is reported.
"""
import re
import subprocess
import sys

CALL = re.compile(r"\bRegisterExternFunction\(")


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def added_lines(base, path):
    """Head line numbers (1-based) the PR adds to path."""
    added, line = set(), 0
    for text in git("diff", "-U0", "--no-color", f"{base}...HEAD", "--", path).split("\n"):
        hunk = re.match(r"@@ -\S+ \+(\d+)", text)
        if hunk:
            line = int(hunk.group(1))
        elif text.startswith("+") and not text.startswith("+++"):
            added.add(line)
            line += 1
    return added


def strip(line):
    """The line without string, rune and comment text, so brackets and commas in them don't count."""
    line = re.sub(r'"(\\.|[^"\\])*"|`[^`]*`|\'(\\.|[^\'\\])*\'', '""', line)
    return line.split("//", 1)[0]


def call_args(lines, i, start):
    """The top-level arguments of the call whose `(` ends at lines[i][:start]."""
    depth, args, cur = 1, [], ""
    for j in range(i, len(lines)):
        text = lines[j][start:] if j == i else lines[j]
        for ch in strip(text):
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth -= 1
                if depth == 0:
                    return args + [cur.strip()]
            if ch == "," and depth == 1:
                args.append(cur.strip())
                cur = ""
            else:
                cur += ch
        cur += " "
    return args + [cur.strip()]


def main():
    base_ref = sys.argv[1] if len(sys.argv) > 1 else "origin/main"
    base = git("merge-base", base_ref, "HEAD").strip()
    changed = git("diff", "--name-only", "--diff-filter=AM", f"{base}...HEAD", "--", "lib/stdlibs").split()
    found = 0
    for path in sorted(f for f in changed if f.endswith(".go") and not f.endswith("_test.go")):
        lines = git("show", f"HEAD:{path}").split("\n")
        added = added_lines(base, path)
        bound = {}
        for k, line in enumerate(lines):
            m = re.match(r"\s*(?:var\s+)?(\w+)\s*:?=\s*func\s*\(", strip(line))
            if m:
                bound[m.group(1)] = k + 1
        for i, line in enumerate(lines):
            m = CALL.search(strip(line))
            if not m or i + 1 not in added:
                continue
            args = call_args(lines, i, m.end())
            name = args[3] if len(args) > 4 else "?"
            if name == '""':
                literal = re.search(r'"([^"]*)"', lines[i][m.end():] + "".join(lines[i + 1:i + 3]))
                name = literal.group(1) if literal else "?"
            fn = args[-1]
            if re.match(r"func\s*\(", fn):
                what = "inline function literal"
            else:
                ref = re.match(r"(\w+)\s*(\(|$)", fn)
                if not ref or ref.group(1) not in bound:
                    continue
                what = f"{ref.group(1)}, a function literal bound at line {bound[ref.group(1)]}"
            found += 1
            print(f'CLOSURE  {path}:{i + 1} "{name}": {what}')
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
