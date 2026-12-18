"""Report review evidence from tracked blobs. Findings never affect exit status."""
import argparse
from collections import Counter
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import tomllib

from checks import analyze, policy_config


def git(*args):
    return subprocess.check_output(["git", *args], stderr=subprocess.DEVNULL)


def revision(ref):
    return git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()


def tree(commit):
    files = {}
    for entry in git("ls-tree", "-rz", "--full-tree", commit).split(b"\0"):
        if not entry:
            continue
        meta, name = entry.split(b"\t", 1)
        mode, _, oid = meta.split()
        if mode not in (b"100644", b"100755"):  # no symlinks or submodules
            continue
        path = name.decode("utf-8")
        if path.endswith((".rs", ".qml")) or PurePosixPath(path).name == "Cargo.toml":
            files[path] = oid.decode()
        elif path == ".github/code-quality.toml":
            files[path] = oid.decode()
    return files


def read(oid):
    return git("cat-file", "blob", oid).decode("utf-8-sig")


def config(files, name):
    return tomllib.loads(read(files[name])) if name in files else {}


def collect(head, base=None):
    """Reuse identical blobs only when all policy and workspace inputs match."""
    cache, problems = {}, []
    current = tree(head)
    previous = tree(base) if base else {}
    policy = policy_config(config(current, ".github/code-quality.toml"))

    def snapshot(files, label):
        workspace = config(files, "Cargo.toml").get("workspace", {}).get("dependencies", {})
        results, counts = {}, Counter()
        for path, oid in sorted(files.items()):
            if path == ".github/code-quality.toml":
                continue
            key = path, oid, files.get("Cargo.toml") if path.endswith(".toml") else None
            try:
                if key not in cache:
                    cache[key] = analyze(path, read(oid), policy, workspace)
                findings, metrics = cache[key]
            except (UnicodeError, ValueError, KeyError, TypeError, AttributeError) as exc:
                problems.append({"revision": label, "path": path, "error": type(exc).__name__})
                continue
            results[path] = findings
            counts.update(metrics)
        return results, counts

    old, before = snapshot(previous, "base")
    new, after = snapshot(current, "head")
    # Match exact moves one-to-one. A second copy still counts as new.
    moves = {}
    for path in sorted(old.keys() - new.keys(), reverse=True):
        moves.setdefault(previous[path], []).append(path)
    rows = []
    for path, findings in new.items():
        prior = path
        if path not in old and moves.get(current[path]):
            prior = moves[current[path]].pop()
        known = Counter((item.rule, item.key) for item in old.get(prior, []))
        for item in findings:
            key = item.rule, item.key
            state = "current" if not base else "existing" if known[key] else "new"
            if known[key]:
                known[key] -= 1
            rows.append(dict(rule=item.rule, level=item.level, path=path,
                             line=item.line, message=item.message, state=state))
    rows.sort(key=lambda r: (r["state"] == "existing", r["level"],
                             r["path"], r["line"], r["rule"], r["message"]))
    return dict(schema=1, head=head, base=base, problems=problems, findings=rows,
                status="incomplete" if problems else "complete",
                scanned=len(new), before=dict(before) if base else None, after=dict(after))


def warnings(data):
    if data["status"] != "complete":
        return []
    return [r for r in data["findings"]
            if r["state"] != "existing" and r["level"] == "critical"]


def markdown(data, limit=None):
    comparisons = data["base"] is not None
    critical = len(warnings(data)) if data["status"] == "complete" else "unknown"
    state = "new" if comparisons else "current"
    lines = ["## Code quality · advisory", "",
             f'**{data["status"].upper()}** · {data["scanned"]} files analyzed · '
             f'**{critical} {state} critical** · {len(data["findings"])} total findings', "",
             f'Head `{data["head"]}`  ']
    if comparisons:
        lines.append(f'Base `{data["base"]}`')
    if data["problems"]:
        lines += ["", "**Coverage incomplete. Inspect the problems in report.json.**"]
    lines += ["", "| Source signal | Base | Head |", "| --- | ---: | ---: |"]
    before, after = data["before"] or {}, data["after"]
    for name in sorted(before.keys() | after.keys()):
        old = before.get(name, 0) if comparisons else "—"
        lines.append(f"| {name} | {old} | {after.get(name, 0)} |")
    lines += ["", "Counts include tests. Review intent and scope before changing code.", ""]
    for row in data["findings"][:limit]:
        place = row["path"]
        # Keep arbitrary Git names out of Markdown formatting and HTML.
        place = re.sub(r"[^a-zA-Z0-9._ /+-]", "?", place)
        if row["line"]:
            place += f':{row["line"]}'
        message = re.sub(r"[^a-zA-Z0-9._ /:()'+-]", "?", row["message"])
        lines.append(f'- **{row["state"]} · {row["level"]} · {row["rule"]}** `{place}` — {message}')
    if limit is not None:
        lines += ["", "See the code-quality artifact for all locations and exact paths."]
    return "\n".join(lines) + "\n"


def annotate(data):
    if data["problems"]:
        print("::notice::Code quality coverage is incomplete. See the report.")
    for row in warnings(data)[:10]:
        path = row["path"]
        if not re.fullmatch(r"[a-zA-Z0-9._ /+-]+", path):
            print("::warning::Critical finding in a path listed in report.json")
            continue
        pos = f',line={row["line"]}' if row["line"] else ""
        msg = row["message"].replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        print(f'::warning file={path}{pos},title=Code quality {row["rule"]}::{msg}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--base")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--github", action="store_true")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    try:
        data = collect(revision(args.head), revision(args.base) if args.base else None)
    except (subprocess.CalledProcessError, ValueError, TypeError, AttributeError, OSError) as exc:
        data = dict(schema=1, status="incomplete", head=None, base=None, scanned=0,
                    problems=[{"error": type(exc).__name__}], findings=[], before=None, after={})
    (args.out / "report.json").write_text(json.dumps(data, sort_keys=True, indent=2) + "\n")
    (args.out / "report.md").write_text(markdown(data))
    (args.out / "summary.md").write_text(markdown(data, 10))
    if args.github:
        annotate(data)
    if data["status"] == "incomplete":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
