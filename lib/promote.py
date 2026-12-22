#!/usr/bin/env python3
"""Verify that a commit may be promoted by fast-forwarding a target branch to it.

Refuses unless:
  - the commit is on the source branch (normally dev),
  - the target branch (normally main) is an ancestor of the commit, and
  - the checks the source branch's rules require passed for the commit: either on
    the pull request whose merge produced it, or on the commit itself.

The pin check (rule 3 for the target branch) runs separately in the workflow,
because it needs the repository's own configuration.
Prints `promote=<sha>` or `promote=` (nothing to do) on success.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request


class Refused(Exception):
    pass


class GitHub:
    def __init__(self, repo: str, token: str | None):
        self.repo = repo
        self.token = token

    def get(self, path: str):
        url = f"https://api.github.com/repos/{self.repo}/{path}"
        req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json"})
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise Refused(f"GitHub API {path}: HTTP {e.code}") from e

    def get_all(self, path: str, key: str | None = None):
        out, page = [], 1
        while True:
            sep = "&" if "?" in path else "?"
            data = self.get(f"{path}{sep}per_page=100&page={page}")
            items = (data or {}).get(key, []) if key else (data or [])
            out += items
            if len(items) < 100:
                return out
            page += 1


def compare_status(gh, base: str, head: str) -> str | None:
    data = gh.get(f"compare/{urllib.parse.quote(base, safe='')}...{urllib.parse.quote(head, safe='')}")
    return None if data is None else data.get("status")


def required_checks(gh, branch: str) -> list[str]:
    rules = gh.get(f"rules/branches/{urllib.parse.quote(branch, safe='')}") or []
    names = []
    for rule in rules:
        if rule.get("type") == "required_status_checks":
            for c in rule.get("parameters", {}).get("required_status_checks", []):
                if c["context"] not in names:
                    names.append(c["context"])
    return names


def passed_checks(gh, sha: str) -> dict[str, str]:
    """Latest conclusion per check name (check runs and commit statuses)."""
    result: dict[str, tuple[str, str]] = {}
    for run in gh.get_all(f"commits/{sha}/check-runs", "check_runs"):
        stamp = run.get("completed_at") or run.get("started_at") or ""
        name = run["name"]
        if name not in result or stamp > result[name][0]:
            result[name] = (stamp, run.get("conclusion") or run.get("status") or "")
    status = gh.get(f"commits/{sha}/status") or {}
    for s in status.get("statuses", []):
        name = s["context"]
        if name not in result:
            result[name] = (s.get("updated_at", ""), s.get("state", ""))
    return {k: v[1] for k, v in result.items()}


def evidence(gh, sha: str, source: str, needed: list[str]) -> str:
    """Return a description of the evidence or raise Refused."""
    candidates = []
    for pr in gh.get(f"commits/{sha}/pulls") or []:
        if pr.get("merged_at") and pr["base"]["ref"] == source and pr.get("merge_commit_sha") == sha:
            candidates.append((f"PR #{pr['number']} head {pr['head']['sha'][:12]}", pr["head"]["sha"]))
    candidates.append((f"commit {sha[:12]}", sha))
    problems = []
    for label, target in candidates:
        got = passed_checks(gh, target)
        missing = [n for n in needed if got.get(n) != "success"]
        if not missing:
            return label
        problems.append(f"{label}: " + ", ".join(f"{n}={got.get(n, 'missing')}" for n in missing))
    raise Refused("required checks did not pass: " + "; ".join(problems))


def verify(gh, commit: str, source: str, target: str) -> str | None:
    """Returns the full SHA to promote, or None when the target already points at it."""
    info = gh.get(f"commits/{urllib.parse.quote(commit, safe='')}")
    if info is None:
        raise Refused(f"unknown commit {commit}")
    sha = info["sha"]
    on_source = compare_status(gh, source, sha)
    if on_source not in ("behind", "identical"):
        raise Refused(f"{sha[:12]} is not on {source} (compare status: {on_source})")
    ff = compare_status(gh, target, sha)
    if ff == "identical":
        return None
    if ff != "ahead":
        raise Refused(f"{target} is not an ancestor of {sha[:12]} (compare status: {ff}); merge {target} into {source} first")
    needed = required_checks(gh, source)
    if not needed:
        raise Refused(f"no required checks are configured for {source}; refusing to promote without evidence")
    label = evidence(gh, sha, source, needed)
    print(f"evidence: {', '.join(needed)} passed on {label}", file=sys.stderr)
    return sha


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY"), help="owner/name")
    ap.add_argument("--commit", required=True)
    ap.add_argument("--source", default="dev")
    ap.add_argument("--target", default="main")
    args = ap.parse_args(argv)
    if not args.repo:
        ap.error("--repo is required outside GitHub Actions")
    gh = GitHub(args.repo, os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN"))
    try:
        sha = verify(gh, args.commit, args.source, args.target)
    except Refused as e:
        print(f"promotion refused: {e}", file=sys.stderr)
        return 1
    if sha is None:
        print(f"{args.target} already points at {args.commit}; nothing to do", file=sys.stderr)
    print(f"promote={sha or ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
