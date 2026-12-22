#!/usr/bin/env python3
"""Tests for promote.py. Run: python3 lib/test-promote.py -v"""
import importlib.util
import sys
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("promote", Path(__file__).with_name("promote.py"))
pr = importlib.util.module_from_spec(spec)
sys.modules["promote"] = pr
spec.loader.exec_module(pr)

SHA = "1" * 40
HEAD = "2" * 40


class FakeGitHub:
    def __init__(self, compare, rules=("CI gate",), pulls=(), checks=None, statuses=None):
        self.compare = compare  # (base, head) -> status
        self.rules = [{"type": "required_status_checks",
                       "parameters": {"required_status_checks": [{"context": c} for c in rules]}}] if rules else []
        self.pulls = list(pulls)
        self.checks = checks or {}  # sha -> list of (name, conclusion, completed_at)
        self.statuses = statuses or {}

    def get(self, path):
        if path.startswith("commits/") and path.count("/") == 1:
            return {"sha": SHA} if path.split("/")[1] in (SHA, SHA[:7]) else None
        if path.startswith("compare/"):
            base, head = path[len("compare/"):].split("...")
            return {"status": self.compare.get((base, head))} if (base, head) in self.compare else None
        if path.startswith("rules/branches/"):
            return self.rules
        if path.endswith("/pulls"):
            return self.pulls
        if path.endswith("/status"):
            sha = path.split("/")[1]
            return {"statuses": [{"context": n, "state": s} for n, s in self.statuses.get(sha, [])]}
        raise AssertionError(path)

    def get_all(self, path, key=None):
        sha = path.split("/")[1]
        return [{"name": n, "conclusion": c, "completed_at": t} for n, c, t in self.checks.get(sha, [])]


def merged_pr(number=7, base="dev", merge=SHA):
    return {"number": number, "merged_at": "x", "base": {"ref": base}, "merge_commit_sha": merge, "head": {"sha": HEAD}}


OK_COMPARE = {("dev", SHA): "behind", ("main", SHA): "ahead"}


class Verify(unittest.TestCase):
    def test_promotes_with_pr_evidence(self):
        gh = FakeGitHub(OK_COMPARE, pulls=[merged_pr()], checks={HEAD: [("CI gate", "success", "1")]})
        self.assertEqual(pr.verify(gh, SHA, "dev", "main"), SHA)

    def test_promotes_with_checks_on_commit(self):
        gh = FakeGitHub(OK_COMPARE, checks={SHA: [("CI gate", "success", "1")]})
        self.assertEqual(pr.verify(gh, SHA[:7], "dev", "main"), SHA)

    def test_commit_status_counts(self):
        gh = FakeGitHub(OK_COMPARE, statuses={SHA: [("CI gate", "success")]})
        self.assertEqual(pr.verify(gh, SHA, "dev", "main"), SHA)

    def test_nothing_to_do_when_identical(self):
        gh = FakeGitHub({("dev", SHA): "identical", ("main", SHA): "identical"})
        self.assertIsNone(pr.verify(gh, SHA, "dev", "main"))

    def test_refuses_commit_not_on_dev(self):
        gh = FakeGitHub({("dev", SHA): "diverged", ("main", SHA): "ahead"})
        with self.assertRaisesRegex(pr.Refused, "not on dev"):
            pr.verify(gh, SHA, "dev", "main")

    def test_refuses_non_fast_forward(self):
        gh = FakeGitHub({("dev", SHA): "behind", ("main", SHA): "diverged"})
        with self.assertRaisesRegex(pr.Refused, "merge main into dev first"):
            pr.verify(gh, SHA, "dev", "main")

    def test_refuses_failed_or_missing_checks(self):
        gh = FakeGitHub(OK_COMPARE, pulls=[merged_pr()], checks={HEAD: [("CI gate", "failure", "1")]})
        with self.assertRaisesRegex(pr.Refused, "CI gate=failure.*CI gate=missing"):
            pr.verify(gh, SHA, "dev", "main")

    def test_latest_rerun_wins(self):
        gh = FakeGitHub(OK_COMPARE, pulls=[merged_pr()],
                        checks={HEAD: [("CI gate", "failure", "1"), ("CI gate", "success", "2")]})
        self.assertEqual(pr.verify(gh, SHA, "dev", "main"), SHA)

    def test_ignores_pr_into_other_branch_or_other_merge(self):
        gh = FakeGitHub(OK_COMPARE, pulls=[merged_pr(base="feat/x"), merged_pr(merge="9" * 40)],
                        checks={HEAD: [("CI gate", "success", "1")]})
        with self.assertRaises(pr.Refused):
            pr.verify(gh, SHA, "dev", "main")

    def test_refuses_without_configured_checks(self):
        gh = FakeGitHub(OK_COMPARE, rules=())
        with self.assertRaisesRegex(pr.Refused, "no required checks"):
            pr.verify(gh, SHA, "dev", "main")

    def test_refuses_unknown_commit(self):
        with self.assertRaisesRegex(pr.Refused, "unknown commit"):
            pr.verify(FakeGitHub(OK_COMPARE), "f" * 40, "dev", "main")


if __name__ == "__main__":
    unittest.main()
