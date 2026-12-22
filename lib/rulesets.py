#!/usr/bin/env python3
"""Show, and optionally apply, the difference between actual and desired rulesets.

  rulesets.py --desired rulesets/lifecycle.json --repo owner/a --repo owner/b
  rulesets.py ... --apply        # create, update, then delete; needs an admin token

Desired file: {"rulesets": [<GitHub ruleset>...], "remove": ["old name", ...]}.
Only rulesets named there are managed; others are left alone.
A rule whose "parameters" is "inherit" copies the parameters of the same rule type
from a current ruleset that covers the same refs (for example per-repository
required check names). Exit status: 0 no difference, 2 differences, 1 error.
"""
from __future__ import annotations

import argparse
import copy
import difflib
import json
import os
import sys
import urllib.error
import urllib.request

FIELDS = ("name", "target", "enforcement", "conditions", "rules", "bypass_actors")


class Api:
    def __init__(self, token: str | None):
        self.token = token

    def call(self, method: str, path: str, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(f"https://api.github.com/{path}", data=data, method=method,
                                     headers={"Accept": "application/vnd.github+json"})
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            raise SystemExit(f"{method} {path}: HTTP {e.code}: {e.read().decode(errors='replace')[:500]}") from e

    def actual(self, repo: str) -> list[dict]:
        summaries = self.call("GET", f"repos/{repo}/rulesets?includes_parents=false") or []
        return [self.call("GET", f"repos/{repo}/rulesets/{s['id']}") for s in summaries if s.get("source_type", "Repository") == "Repository"]


def normalize(rs: dict) -> dict:
    out = {k: copy.deepcopy(rs.get(k)) for k in FIELDS}
    out["bypass_actors"] = sorted(out["bypass_actors"] or [], key=lambda a: (a.get("actor_type", ""), a.get("actor_id") or 0))
    rules = []
    for r in out["rules"] or []:
        r = {"type": r["type"], **({"parameters": r["parameters"]} if r.get("parameters") else {})}
        p = r.get("parameters")
        if isinstance(p, dict) and isinstance(p.get("required_status_checks"), list):
            p["required_status_checks"] = sorted(p["required_status_checks"], key=lambda c: c["context"])
            for c in p["required_status_checks"]:
                if c.get("integration_id") is None:
                    c.pop("integration_id", None)
        rules.append(r)
    out["rules"] = sorted(rules, key=lambda r: r["type"])
    cond = out["conditions"] or {}
    for key in ("include", "exclude"):
        if key in cond.get("ref_name", {}):
            cond["ref_name"][key] = sorted(cond["ref_name"][key])
    return out


def refs(rs: dict) -> set[str]:
    return set((rs.get("conditions") or {}).get("ref_name", {}).get("include", []))


def resolve(desired: dict, actual: list[dict], repo: str) -> dict:
    rs = copy.deepcopy(desired)
    for rule in rs.get("rules", []):
        if rule.get("parameters") != "inherit":
            continue
        want = refs(rs)
        found = None
        for cur in actual:
            if want & refs(cur):
                for r in cur.get("rules", []):
                    if r["type"] == rule["type"] and r.get("parameters"):
                        found = copy.deepcopy(r["parameters"])
                        break
            if found:
                break
        if found is None:
            raise SystemExit(f"{repo}: {rs['name']}: no current {rule['type']} rule covering {sorted(want)} to inherit from")
        rule["parameters"] = found
    return rs


def plan(spec: dict, actual: list[dict], repo: str) -> list[tuple[str, str, dict | None, dict | None]]:
    """List of (action, name, current, desired) with action in create/update/delete/same."""
    by_name = {a["name"]: a for a in actual}
    steps = []
    for d in spec.get("rulesets", []):
        want = resolve(d, actual, repo)
        cur = by_name.get(want["name"])
        if cur is None:
            steps.append(("create", want["name"], None, want))
        elif normalize(cur) != normalize(want):
            steps.append(("update", want["name"], cur, want))
        else:
            steps.append(("same", want["name"], cur, want))
    for name in spec.get("remove", []):
        if name in by_name:
            steps.append(("delete", name, by_name[name], None))
    order = {"create": 0, "update": 1, "same": 2, "delete": 3}
    return sorted(steps, key=lambda s: order[s[0]])


def render(repo: str, steps) -> str:
    lines = []
    for action, name, cur, want in steps:
        if action == "same":
            continue
        a = json.dumps(normalize(cur), indent=2, sort_keys=True).splitlines() if cur else []
        b = json.dumps(normalize(want), indent=2, sort_keys=True).splitlines() if want else []
        lines.append(f"### {repo}: {action} ruleset {name!r}")
        lines += difflib.unified_diff(a, b, "actual", "desired", lineterm="", n=3)
        lines.append("")
    return "\n".join(lines)


def apply(api: Api, repo: str, steps) -> None:
    for action, name, cur, want in steps:
        body = {k: want[k] for k in FIELDS if want and want.get(k) is not None}
        if action == "create":
            api.call("POST", f"repos/{repo}/rulesets", body)
        elif action == "update":
            api.call("PUT", f"repos/{repo}/rulesets/{cur['id']}", body)
        elif action == "delete":
            api.call("DELETE", f"repos/{repo}/rulesets/{cur['id']}")
        if action != "same":
            print(f"{repo}: {action}d {name}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--desired", required=True)
    ap.add_argument("--repo", action="append", required=True, help="owner/name; repeat for several")
    ap.add_argument("--apply", action="store_true", help="make the changes (default: show them)")
    args = ap.parse_args(argv)
    spec = json.load(open(args.desired))
    api = Api(os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN"))
    changed = False
    for repo in args.repo:
        steps = plan(spec, api.actual(repo), repo)
        text = render(repo, steps)
        if text:
            changed = True
            print(text)
        else:
            print(f"### {repo}: no difference\n")
        if args.apply and text:
            apply(api, repo, steps)
    return 2 if changed and not args.apply else 0


if __name__ == "__main__":
    sys.exit(main())
