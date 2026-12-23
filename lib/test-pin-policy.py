#!/usr/bin/env python3
"""Tests for pin-policy.py. Run: python3 lib/test-pin-policy.py -v"""
import importlib.util
import sys
import json
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("pin_policy", Path(__file__).with_name("pin-policy.py"))
pp = importlib.util.module_from_spec(spec)
sys.modules["pin_policy"] = pp
spec.loader.exec_module(pp)

OWNER = "acme"
A = "a" * 40
B = "b" * 40
C = "c" * 40
D = "d" * 40


def gh(repo, rev, owner=OWNER):
    return {"locked": {"type": "github", "owner": owner, "repo": repo, "rev": rev}, "original": {}}


def cfg(**extra):
    base = {"owner": OWNER, "repoPattern": "^app", "sharedInput": "app-pins", "independentInputs": ["hypr"]}
    base.update(extra)
    return pp.Config.load(base)


def lock(nodes, root_inputs):
    nodes = dict(nodes)
    nodes["root"] = {"inputs": root_inputs}
    return pp.Lock({"version": 7, "root": "root", "nodes": nodes})


class FakeReach:
    def __init__(self, table):
        self.table = table  # (repo, rev) -> set of branches, or None for errors

    def on_branch(self, repo, rev, branch):
        v = self.table.get((repo, rev), set())
        return None if v is None else branch in v


def pins_nodes():
    """A shared-pins node with nixpkgs, a second nixpkgs, flake-parts and an independent hypr."""
    return {
        "app-pins": {**gh("app-pins", A), "inputs": {
            "nixpkgs": "nixpkgs", "nixpkgs-stable": "nixpkgs-stable",
            "flake-parts": "flake-parts", "hypr": "hypr", "app-ci": "app-ci"}},
        "nixpkgs": gh("nixpkgs", A, owner="NixOS"),
        "nixpkgs-stable": gh("nixpkgs", B, owner="NixOS"),
        "flake-parts": {**gh("flake-parts", A, owner="hercules-ci"), "inputs": {"nixpkgs-lib": ["app-pins", "nixpkgs"]}},
        "hypr": {**gh("Hypr", A, owner="hyprwm"), "inputs": {"nixpkgs": "nixpkgs_hypr"}},
        "nixpkgs_hypr": gh("nixpkgs", C, owner="NixOS"),
        "app-ci": gh("app-ci", A),
    }


class LockGraph(unittest.TestCase):
    def test_nested_follows_resolve_through_chains(self):
        nodes = {
            "x": {**gh("x", A, owner="o"), "inputs": {"y": "y", "nixpkgs": ["x", "y", "z", "nixpkgs"]}},
            "y": {**gh("y", A, owner="o"), "inputs": {"z": "z"}},
            "z": {**gh("z", A, owner="o"), "inputs": {"nixpkgs": ["np"]}},
            "np": gh("nixpkgs", A, owner="NixOS"),
        }
        lk = lock(nodes, {"x": "x", "np": "np"})
        self.assertEqual(lk.resolve(["x", "nixpkgs"]), "np")
        self.assertEqual(lk.resolve(["x", "y", "z", "nixpkgs"]), "np")
        self.assertIsNone(lk.resolve(["x", "missing"]))

    def test_upstream_key_ignores_revision_and_case(self):
        self.assertEqual(pp.upstream_key(gh("NixPkgs", A, "nixos")["locked"]), pp.upstream_key(gh("nixpkgs", B, "NixOS")["locked"]))
        self.assertEqual(pp.upstream_key({"type": "git", "url": "https://x/y.git?ref=main"}), ("git", "https://x/y"))


class SharedInputs(unittest.TestCase):
    def test_passes_when_everything_follows_pins(self):
        nodes = pins_nodes() | {
            "stylix": {**gh("stylix", A, owner="s"), "inputs": {"nixpkgs": ["app-pins", "nixpkgs"]}},
        }
        lk = lock(nodes, {
            "app-pins": "app-pins", "nixpkgs": ["app-pins", "nixpkgs"],
            "flake-parts": ["app-pins", "flake-parts"], "stylix": "stylix",
        })
        self.assertEqual(pp.check_shared(cfg(), lk, "app-x"), [])

    def test_second_pins_nixpkgs_is_allowed(self):
        lk = lock(pins_nodes(), {"app-pins": "app-pins", "stable": ["app-pins", "nixpkgs-stable"]})
        self.assertEqual(pp.check_shared(cfg(), lk, "app-x"), [])

    def test_local_duplicate_fails_with_named_fix(self):
        nodes = pins_nodes() | {"flake-parts_2": gh("flake-parts", B, owner="hercules-ci")}
        lk = lock(nodes, {"app-pins": "app-pins", "flake-parts": "flake-parts_2"})
        [f] = pp.check_shared(cfg(), lk, "app-x")
        self.assertEqual(f.location, "flake.lock:flake-parts")
        self.assertIn("hercules-ci/flake-parts bbbbbbbbbbbb", f.message)
        self.assertIn('inputs.flake-parts.follows = "app-pins/flake-parts"', f.fix)

    def test_nested_nixpkgs_below_dependency_fails(self):
        nodes = pins_nodes() | {
            "tool": {**gh("tool", A, owner="t"), "inputs": {"nixpkgs": "nixpkgs_2"}},
            "nixpkgs_2": gh("nixpkgs", D, owner="NixOS"),
        }
        lk = lock(nodes, {"app-pins": "app-pins", "tool": "tool"})
        [f] = pp.check_shared(cfg(), lk, "app-x")
        self.assertEqual(f.location, "flake.lock:tool/nixpkgs")
        self.assertIn("inputs.tool.inputs.nixpkgs.follows", f.fix)

    def test_below_sibling_points_to_sibling(self):
        nodes = pins_nodes() | {
            "app-lib": {**gh("app-lib", A), "inputs": {"nixpkgs": "nixpkgs_2"}},
            "nixpkgs_2": gh("nixpkgs", D, owner="NixOS"),
        }
        lk = lock(nodes, {"app-pins": "app-pins", "app-lib": "app-lib"})
        [f] = pp.check_shared(cfg(), lk, "app-x")
        self.assertIn("fix it in app-lib first", f.fix)

    def test_independent_input_exempts_its_subgraph(self):
        lk = lock(pins_nodes(), {"app-pins": "app-pins", "hypr": ["app-pins", "hypr"]})
        self.assertEqual(pp.check_shared(cfg(), lk, "app-x"), [])
        self.assertEqual(len(pp.check_shared(cfg(independentInputs=[]), lk, "app-x")), 1)

    def test_own_copy_of_independent_input_is_flagged_but_not_its_subgraph(self):
        nodes = pins_nodes() | {
            "hypr_2": {**gh("Hypr", B, owner="hyprwm"), "inputs": {"nixpkgs": "nixpkgs_3"}},
            "nixpkgs_3": gh("nixpkgs", D, owner="NixOS"),
        }
        lk = lock(nodes, {"app-pins": "app-pins", "hypr": "hypr_2"})
        [f] = pp.check_shared(cfg(), lk, "app-x")
        self.assertEqual(f.location, "flake.lock:hypr")
        self.assertIn('inputs.hypr.follows = "app-pins/hypr"', f.fix)

    def test_sibling_repos_are_not_shared_inputs(self):
        nodes = pins_nodes() | {"app-ci_2": gh("app-ci", B)}
        lk = lock(nodes, {"app-pins": "app-pins", "app-ci": "app-ci_2"})
        self.assertEqual(pp.check_shared(cfg(), lk, "app-x"), [])

    def test_missing_shared_input(self):
        lk = lock({"nixpkgs": gh("nixpkgs", A, owner="NixOS")}, {"nixpkgs": "nixpkgs"})
        [f] = pp.check_shared(cfg(), lk, "app-x")
        self.assertIn("no input named app-pins", f.message)

    def test_disabled_without_shared_input(self):
        lk = lock({"nixpkgs": gh("nixpkgs", A, owner="NixOS")}, {"nixpkgs": "nixpkgs"})
        self.assertEqual(pp.check_shared(cfg(sharedInput=None), lk, "app-pins"), [])


class Branch(unittest.TestCase):
    def refs(self):
        return [
            pp.Ref("app-lib", A, "flake.lock:app-lib", "flake"),
            pp.Ref("app-lib", B, "Cargo.lock", "cargo"),
        ]

    def test_dev_base_allows_dev_or_main(self):
        reach = FakeReach({("app-lib", A): {"main", "dev"}, ("app-lib", B): {"dev"}})
        self.assertEqual(pp.check_branch(cfg(), self.refs(), "dev", "app-x", reach), [])

    def test_main_base_requires_main(self):
        reach = FakeReach({("app-lib", A): {"main", "dev"}, ("app-lib", B): {"dev"}})
        [f] = pp.check_branch(cfg(), self.refs(), "main", "app-x", reach)
        self.assertEqual(f.location, "Cargo.lock")
        self.assertIn("not on main", f.message)
        self.assertIn("Cargo.toml", f.fix)

    def test_unknown_base_uses_default(self):
        reach = FakeReach({("app-lib", A): {"dev"}, ("app-lib", B): {"dev"}})
        self.assertEqual(pp.check_branch(cfg(), self.refs(), "feat/x", "app-x", reach), [])

    def test_unverifiable_is_reported_not_passed(self):
        reach = FakeReach({("app-lib", A): None, ("app-lib", B): {"dev"}})
        [f] = pp.check_branch(cfg(), self.refs(), "dev", "app-x", reach)
        self.assertIn("could not verify", f.message)

    def test_self_references_are_skipped(self):
        reach = FakeReach({})
        self.assertEqual(pp.check_branch(cfg(), self.refs(), "dev", "app-lib", reach), [])

    def test_flake_fix_names_input(self):
        reach = FakeReach({})
        f = pp.check_branch(cfg(), self.refs()[:1], "dev", "app-x", reach)[0]
        self.assertIn("nix flake update app-lib --override-input app-lib", f.fix)


class Scanning(unittest.TestCase):
    def test_finds_cargo_cmake_and_workflow_refs(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "Cargo.lock").write_text(
                f'source = "git+https://github.com/{OWNER}/app-lib.git?rev={A}#{A}"\n'
                f'source = "git+https://github.com/other/app-lib.git?rev={B}#{B}"\n')
            (root / "sub").mkdir()
            (root / "sub/CMakeLists.txt").write_text(
                f"FetchContent_Declare(x\n  GIT_REPOSITORY https://github.com/{OWNER}/app-ui.git\n  GIT_TAG {B}\n)")
            (root / ".github/workflows").mkdir(parents=True)
            (root / ".github/workflows/ci.yml").write_text(
                f"    uses: {OWNER}/app-ci/.github/workflows/x.yml@{C}\n    uses: actions/checkout@{D}\n")
            files = ["Cargo.lock", "sub/CMakeLists.txt", ".github/workflows/ci.yml"]
            refs = pp.scan_files(cfg(), root, files, workflows=True)
            self.assertEqual({(r.repo, r.rev, r.kind) for r in refs},
                             {("app-lib", A, "cargo"), ("app-ui", B, "cmake"), ("app-ci", C, "workflow")})
            self.assertEqual(len(pp.scan_files(cfg(), root, files, workflows=False)), 2)


class Consistency(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.trees = {}

    def tearDown(self):
        self.tmp.cleanup()

    def tree(self, repo, rev, lock_nodes=None, root_inputs=None, cargo=None):
        d = self.root / "trees" / f"{repo}-{rev[:4]}"
        d.mkdir(parents=True)
        if lock_nodes is not None:
            nodes = dict(lock_nodes)
            nodes["root"] = {"inputs": root_inputs}
            (d / "flake.lock").write_text(json.dumps({"version": 7, "root": "root", "nodes": nodes}))
        if cargo:
            (d / "Cargo.lock").write_text(f'source = "git+https://github.com/{OWNER}/{cargo[0]}.git?rev={cargo[1]}#{cargo[1]}"\n')
        self.trees[(repo, rev)] = d

    def fetch(self, owner, repo, rev):
        return self.trees[(repo, rev)]

    def root_lock(self, nodes, inputs):
        nodes = dict(nodes)
        nodes["root"] = {"inputs": inputs}
        (self.root / "flake.lock").write_text(json.dumps({"version": 7, "root": "root", "nodes": nodes}))

    def run_check(self, exceptions=()):
        return pp.check_consistency(cfg(exceptionsFile="exc.json"), self.root, "app", list(exceptions), fetch=self.fetch)

    def test_consistent_graph_passes(self):
        self.root_lock({"app-lib": gh("app-lib", A), "app-ui": gh("app-ui", B)}, {"app-lib": "app-lib", "app-ui": "app-ui"})
        self.tree("app-lib", A)
        self.tree("app-ui", B, {"app-lib": gh("app-lib", A)}, {"app-lib": "app-lib"}, cargo=("app-lib", A))
        findings, used = self.run_check()
        self.assertEqual(findings, [])

    def test_stale_consumer_pin_fails(self):
        self.root_lock({"app-lib": gh("app-lib", A), "app-ui": gh("app-ui", B)}, {"app-lib": "app-lib", "app-ui": "app-ui"})
        self.tree("app-lib", A)
        self.tree("app-ui", B, cargo=("app-lib", C))
        [f] = self.run_check()[0]
        self.assertEqual((f.repo, f.location), ("app-ui", "Cargo.lock"))
        self.assertIn("pins app-lib cccccccccccc, but app selects aaaaaaaaaaaa", f.message)

    def drifted(self, change, **config):
        """app-ui pins app-lib C, the root selects A; change() edits tree C."""
        self.root_lock({"app-lib": gh("app-lib", A), "app-ui": gh("app-ui", B)}, {"app-lib": "app-lib", "app-ui": "app-ui"})
        self.tree("app-lib", A)
        self.tree("app-lib", C)
        self.tree("app-ui", B, cargo=("app-lib", C))
        for rev in (A, C):
            d = self.trees[("app-lib", rev)]
            (d / "src").mkdir()
            (d / "src/lib.rs").write_text("pub fn a() {}\n")
            (d / "flake.nix").write_text(f'x = "{A}";\n')
        change(self.trees[("app-lib", C)])
        notes = []
        findings, _ = pp.check_consistency(cfg(**config), self.root, "app", [], fetch=self.fetch, notes=notes)
        return findings, notes

    def test_pins_that_differ_only_in_tooling_agree(self):
        def tooling(d):
            (d / ".github/workflows").mkdir(parents=True)
            (d / ".github/workflows/ci.yml").write_text("x")
            (d / "README.md").write_text("x")
            (d / "flake.lock").write_text("{}")
            (d / "flake.nix").write_text(f'x = "{B}";\n')
        findings, notes = self.drifted(tooling)
        self.assertEqual(findings, [])
        self.assertIn("same product as the selected", notes[0])

    def test_any_product_change_still_fails(self):
        changes = {
            "source": lambda d: (d / "src/lib.rs").write_text("pub fn b() {}\n"),
            "new file": lambda d: (d / "src/new.rs").write_text(""),
            "mode": lambda d: (d / "src/lib.rs").chmod(0o755),
            "flake": lambda d: (d / "flake.nix").write_text("other"),
        }
        for name, change in changes.items():
            with self.subTest(name):
                self.tearDown(); self.setUp()
                self.assertEqual(len(self.drifted(change)[0]), 1)

    def test_the_shared_pins_lock_is_product(self):
        lock = lambda d: (d / "flake.lock").write_text("{}")
        self.assertEqual(len(self.drifted(lock, sharedInput="app-lib")[0]), 1)

    def test_tooling_repositories_may_differ(self):
        change = lambda d: (d / "src/lib.rs").write_text("other")
        self.assertEqual(self.drifted(change, toolingRepos=["app-lib"])[0], [])

    def test_listed_exception_passes_and_is_reported_used(self):
        self.root_lock({"app-lib": gh("app-lib", A), "app-ui": gh("app-ui", B)}, {"app-lib": "app-lib", "app-ui": "app-ui"})
        self.tree("app-lib", A)
        self.tree("app-ui", B, cargo=("app-lib", C))
        exc = pp.Exception_("app-ui", "app-lib", C, "compat", "https://example/1")
        findings, used = self.run_check([exc])
        self.assertEqual((findings, used), ([], [exc]))

    def test_exception_for_other_revision_does_not_hide_drift(self):
        self.root_lock({"app-lib": gh("app-lib", A), "app-ui": gh("app-ui", B)}, {"app-lib": "app-lib", "app-ui": "app-ui"})
        self.tree("app-lib", A)
        self.tree("app-ui", B, cargo=("app-lib", C))
        findings, used = self.run_check([pp.Exception_("app-ui", "app-lib", D, "old", "https://example/1")])
        self.assertEqual((len(findings), used), (1, []))

    def test_two_revisions_in_root_lock_fail(self):
        nodes = {
            "app-lib": gh("app-lib", A),
            "app-ui": {**gh("app-ui", B), "inputs": {"app-lib": "app-lib_2"}},
            "app-lib_2": gh("app-lib", C),
        }
        self.root_lock(nodes, {"app-lib": "app-lib", "app-ui": "app-ui"})
        self.tree("app-lib", A)
        self.tree("app-ui", B)
        findings, _ = self.run_check()
        self.assertTrue(any(f.location == "flake.lock:app-ui/app-lib" and "2 revisions" in f.message for f in findings))

    def test_exceptions_file_validation(self):
        path = self.root / "exc.json"
        path.write_text(json.dumps({"exceptions": [{"consumer": "a", "provider": "b", "revision": "abc", "reason": "r", "issue": "i"}]}))
        with self.assertRaises(SystemExit):
            pp.load_exceptions(path)
        path.write_text(json.dumps({"exceptions": [{"consumer": "a", "provider": "b", "revision": A}]}))
        with self.assertRaises(SystemExit):
            pp.load_exceptions(path)


class Driver(unittest.TestCase):
    def test_report_mode_exits_zero_and_enforce_fails(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            nodes = pins_nodes() | {"flake-parts_2": gh("flake-parts", B, owner="hercules-ci")}
            nodes["root"] = {"inputs": {"app-pins": "app-pins", "flake-parts": "flake-parts_2"}}
            (root / "flake.lock").write_text(json.dumps({"version": 7, "root": "root", "nodes": nodes}))
            conf = root / "c.json"
            conf.write_text(json.dumps({"owner": OWNER, "repoPattern": "^app", "sharedInput": "app-pins", "checks": ["shared"]}))
            args = ["--config", str(conf), "--root", d, "--repo", "app-x", "--base", "dev"]
            self.assertEqual(pp.main(args), 0)
            self.assertEqual(pp.main(args + ["--mode", "enforce"]), 1)

    def test_rejects_unknown_configuration(self):
        with self.assertRaises(SystemExit):
            pp.Config.load({"owner": "o", "typo": 1})
        with self.assertRaises(SystemExit):
            pp.Config.load({"owner": "o", "mode": "strict"})


if __name__ == "__main__":
    unittest.main()
