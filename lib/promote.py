#!/usr/bin/env python3
"""Verify that a commit may be promoted by fast-forwarding a target branch to it.

Refuses unless:
  - the commit is on the source branch (normally dev),
  - the target branch (normally main) is an ancestor of the commit, and
  - every workflow the commit's push to the source branch started passed, and
    those runs include the checks the source branch's rules require. Checks on
    the pull request do not count: they may be the quick tier only.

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


def source_runs(gh, sha: str, source: str) -> list[dict]:
    """Newest run of every workflow that a push of this commit to source started.

    A manual run on source replaces the push run of the same workflow. Manual
    runs of other workflows, such as this promotion, are not evidence.
    """
    query = urllib.parse.urlencode({"head_sha": sha, "branch": source})
    runs = [r for r in gh.get_all(f"actions/runs?{query}", "workflow_runs")
            if r.get("head_sha") == sha and r.get("head_branch") == source
            and r.get("event") in ("push", "workflow_dispatch")]
    pushed = {r["workflow_id"] for r in runs if r["event"] == "push"}
    newest: dict[int, dict] = {}
    for run in runs:
        workflow = run["workflow_id"]
        if workflow in pushed and (workflow not in newest or run["id"] > newest[workflow]["id"]):
            newest[workflow] = run
    return sorted(newest.values(), key=lambda r: r["name"])


def evidence(gh, sha: str, source: str, needed: list[str]) -> str:
    """Return a description of the evidence or raise Refused.

    A pull request may run only the quick tier, so its checks are not evidence.
    """
    runs = source_runs(gh, sha, source)
    if not runs:
        raise Refused(f"CI did not run for {sha[:12]} on {source}")
    problems = []
    for run in runs:
        if run.get("status") != "completed":
            problems.append(f"{run['name']} is {run.get('status')}; wait for it")
        elif run.get("conclusion") == "cancelled":
            problems.append(f"{run['name']} was cancelled; re-run it or promote a newer commit")
        elif run.get("conclusion") not in ("success", "skipped", "neutral"):
            problems.append(f"{run['name']}={run.get('conclusion')}")
    if not problems:
        passed = {job["name"] for run in runs
                  for job in gh.get_all(f"actions/runs/{run['id']}/jobs", "jobs")
                  if job.get("conclusion") == "success"}
        problems = [f"{name}=missing" for name in needed if name not in passed]
    if problems:
        raise Refused(f"full CI on {source} did not pass for {sha[:12]}: " + "; ".join(problems))
    return f"{source} runs: " + ", ".join(run["name"] for run in runs)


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
    print(f"evidence: {', '.join(needed)} passed; {label}", file=sys.stderr)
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
