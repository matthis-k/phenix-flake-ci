#!/usr/bin/env python3
"""Tests for rulesets.py. Run: python3 lib/test-rulesets.py -v"""
import importlib.util
import sys
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("rulesets", Path(__file__).with_name("rulesets.py"))
rs = importlib.util.module_from_spec(spec)
sys.modules["rulesets"] = rs
spec.loader.exec_module(rs)


def ruleset(name, refs, rules, id_=1, bypass=()):
    return {"id": id_, "name": name, "target": "branch", "enforcement": "active",
            "conditions": {"ref_name": {"include": list(refs), "exclude": []}},
            "rules": rules, "bypass_actors": list(bypass)}


CHECKS = {"type": "required_status_checks",
          "parameters": {"strict_required_status_checks_policy": True, "required_status_checks": [{"context": "CI"}]}}
PR = {"type": "pull_request", "parameters": {"required_approving_review_count": 0}}
CURRENT = [ruleset("old", ["refs/heads/main", "refs/heads/dev"], [CHECKS, PR, {"type": "deletion"}])]


class Plan(unittest.TestCase):
    def test_inherit_copies_parameters_from_covering_ruleset(self):
        want = ruleset("dev-policy", ["refs/heads/dev"], [{"type": "required_status_checks", "parameters": "inherit"}])
        resolved = rs.resolve(want, CURRENT, "o/r")
        self.assertEqual(resolved["rules"][0]["parameters"], CHECKS["parameters"])

    def test_inherit_without_source_fails(self):
        want = ruleset("x", ["refs/heads/other"], [{"type": "required_status_checks", "parameters": "inherit"}])
        with self.assertRaises(SystemExit):
            rs.resolve(want, CURRENT, "o/r")

    def test_create_update_delete_order(self):
        spec = {"rulesets": [ruleset("new", ["refs/heads/dev"], [{"type": "deletion"}]),
                             ruleset("old", ["refs/heads/dev"], [{"type": "deletion"}])],
                "remove": ["old", "absent"]}
        actions = [(a, n) for a, n, _, _ in rs.plan(spec, CURRENT, "o/r")]
        self.assertEqual(actions, [("create", "new"), ("update", "old"), ("delete", "old")])

    def test_rule_and_ref_order_do_not_matter(self):
        same = ruleset("old", ["refs/heads/dev", "refs/heads/main"], [{"type": "deletion"}, PR, CHECKS], id_=9)
        [(action, *_)] = rs.plan({"rulesets": [same]}, CURRENT, "o/r")
        self.assertEqual(action, "same")
        self.assertEqual(rs.render("o/r", rs.plan({"rulesets": [same]}, CURRENT, "o/r")), "")

    def test_unmanaged_rulesets_are_left_alone(self):
        self.assertEqual(rs.plan({"rulesets": []}, CURRENT, "o/r"), [])

    def test_desired_file_in_repository_is_valid(self):
        import json
        spec = json.loads((Path(__file__).parent.parent / "rulesets/lifecycle.json").read_text())
        current = [dict(CURRENT[0], name="promotion-policy")]
        steps = rs.plan(spec, current, "o/r")
        self.assertEqual(sorted(a for a, *_ in steps), ["create", "create", "create", "delete"])


if __name__ == "__main__":
    unittest.main()
