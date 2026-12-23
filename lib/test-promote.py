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


class FakeGitHub:
    def __init__(self, compare, rules=("gate",), runs=(), jobs=None):
        self.compare = compare  # (base, head) -> status
        self.rules = [{"type": "required_status_checks",
                       "parameters": {"required_status_checks": [{"context": c} for c in rules]}}] if rules else []
        self.runs = list(runs)
        self.jobs = jobs or {}  # run id -> list of (name, conclusion)

    def get(self, path):
        if path.startswith("commits/") and path.count("/") == 1:
            return {"sha": SHA} if path.split("/")[1] in (SHA, SHA[:7]) else None
        if path.startswith("compare/"):
            base, head = path[len("compare/"):].split("...")
            return {"status": self.compare.get((base, head))} if (base, head) in self.compare else None
        if path.startswith("rules/branches/"):
            return self.rules
        raise AssertionError(path)

    def get_all(self, path, key=None):
        if path.startswith("actions/runs?"):
            return self.runs
        return [{"name": n, "conclusion": c} for n, c in self.jobs.get(int(path.split("/")[2]), [])]


def run(id=1, name="CI", event="push", branch="dev", sha=SHA, status="completed", conclusion="success", workflow=None):
    return {"id": id, "name": name, "event": event, "head_branch": branch, "head_sha": sha,
            "status": status, "conclusion": conclusion, "workflow_id": workflow or name}


GATE = {1: [("Source", "success"), ("gate", "success")]}


OK_COMPARE = {("dev", SHA): "behind", ("main", SHA): "ahead"}


class Verify(unittest.TestCase):
    def test_promotes_with_a_full_run_on_dev(self):
        gh = FakeGitHub(OK_COMPARE, runs=[run()], jobs=GATE)
        self.assertEqual(pr.verify(gh, SHA[:7], "dev", "main"), SHA)

    def test_pull_request_run_is_not_evidence(self):
        # It may be the quick tier, even when it ran for the very same commit.
        gh = FakeGitHub(OK_COMPARE, runs=[run(event="pull_request", branch="feat/x")], jobs=GATE)
        with self.assertRaisesRegex(pr.Refused, "CI did not run"):
            pr.verify(gh, SHA, "dev", "main")

    def test_every_workflow_the_push_started_must_pass(self):
        for state, message in (
            (dict(conclusion="failure"), "Benchmark=failure"),
            (dict(status="in_progress", conclusion=None), "Benchmark is in_progress"),
            (dict(conclusion="cancelled"), "Benchmark was cancelled; re-run it"),
        ):
            with self.subTest(message), self.assertRaisesRegex(pr.Refused, message):
                pr.verify(FakeGitHub(OK_COMPARE, runs=[run(), run(2, "Benchmark", **state)], jobs=GATE), SHA, "dev", "main")

    def test_manual_run_on_dev_replaces_the_push_run(self):
        runs = [run(conclusion="cancelled"), run(2, event="workflow_dispatch")]
        self.assertEqual(pr.verify(FakeGitHub(OK_COMPARE, runs=runs, jobs={2: GATE[1]}), SHA, "dev", "main"), SHA)

    def test_promotion_does_not_wait_for_itself(self):
        runs = [run(), run(2, "Promote to main", event="workflow_dispatch", status="in_progress", conclusion=None)]
        self.assertEqual(pr.verify(FakeGitHub(OK_COMPARE, runs=runs, jobs=GATE), SHA, "dev", "main"), SHA)

    def test_refuses_without_the_required_check(self):
        gh = FakeGitHub(OK_COMPARE, runs=[run()], jobs={1: [("gate", "skipped")]})
        with self.assertRaisesRegex(pr.Refused, "gate=missing"):
            pr.verify(gh, SHA, "dev", "main")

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

    def test_refuses_without_configured_checks(self):
        gh = FakeGitHub(OK_COMPARE, rules=())
        with self.assertRaisesRegex(pr.Refused, "no required checks"):
            pr.verify(gh, SHA, "dev", "main")

    def test_refuses_unknown_commit(self):
        with self.assertRaisesRegex(pr.Refused, "unknown commit"):
            pr.verify(FakeGitHub(OK_COMPARE), "f" * 40, "dev", "main")


if __name__ == "__main__":
    unittest.main()
