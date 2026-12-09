"""Exercise the worktree command with real Git and controlled Cargo outputs."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


CARGO = r'''
import json
import os
from pathlib import Path
import sys

args = sys.argv[1:]
if args[0] == "--version":
    print("cargo fixture")
elif args[0] == "metadata":
    assert "--offline" in args and "--locked" in args
    root = Path.cwd()
    package = root.name
    print(json.dumps({"workspace_root": str(root), "workspace_members": ["x"],
                      "packages": [{"id": "x", "name": package, "manifest_path": str(root / "Cargo.toml"),
                                    "targets": [{"kind": ["lib"]}], "dependencies": []}]}))
elif args[0] == "rustdoc":
    assert "--offline" in args and "--locked" in args
    if os.environ.get("TEST_RUSTDOC_ERROR"):
        sys.exit("fixture rustdoc failed")
    target = args[args.index("--target") + 1]
    out = Path(args[args.index("--target-dir") + 1]) / target / "doc"
    out.mkdir(parents=True)
    (out / "demo.json").write_text(json.dumps({
        "root": 0, "format_version": 61, "includes_private": False,
        "target": {"triple": target, "target_features": []},
        "index": {"0": {"crate_id": 0, "name": "demo", "inner": {"module": {"items": []}}}},
        "paths": {}}))
else:
    raise AssertionError(args)
'''


class WorktreeCommand(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.base = self.root / "base"
        self.head = self.root / "head"
        self.out = self.root / "report"
        self.base.mkdir()
        self.git(self.base, "init", "-q")
        (self.base / "Cargo.toml").write_text("[workspace]\n")
        self.git(self.base, "add", "Cargo.toml")
        self.git(self.base, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "commit", "-qm", "base")
        self.git(self.base, "worktree", "add", "-qd", str(self.head), "HEAD")
        self.cargo = self.root / "fake-cargo"
        self.cargo.write_text(f"#!{sys.executable}\n" + CARGO)
        self.cargo.chmod(0o755)
        self.command = ([os.environ["PHENIX_ARCHITECTURE_DIFF_BIN"]] if "PHENIX_ARCHITECTURE_DIFF_BIN" in os.environ
                        else [sys.executable, str(Path(__file__).with_name("architecture-diff.py"))])

    def git(self, root, *args):
        return subprocess.run(["git", *args], cwd=root, check=True, text=True, capture_output=True).stdout

    def call(self, *args, out=None, failure=False, env=None):
        p = subprocess.run(self.command + ["--base", str(self.base), "--head", str(self.head),
                          "--out", str(out or self.out), "--cargo", str(self.cargo), *args],
                           env={**os.environ, "RUSTDOC": str(self.cargo), **(env or {})},
                           text=True, capture_output=True)
        self.assertEqual(p.returncode == 0, not failure, p.stderr)
        return p

    def test_help_names_the_diff_command(self):
        help_text = subprocess.run(self.command + ["--help"], check=True, text=True,
                                   capture_output=True).stdout
        self.assertIn("usage: phenix-architecture-diff", help_text)

    def test_manifest_mode_does_not_run_rustdoc_and_is_repeatable(self):
        self.call(env={"TEST_RUSTDOC_ERROR": "1"})
        data = json.loads((self.out / "provenance.json").read_text())
        self.assertIsNone(data["rustdoc"])
        self.assertEqual(data["head"], self.git(self.head, "rev-parse", "HEAD").strip())
        self.assertFalse((self.out / "api-review.md").exists())
        other = self.root / "second"
        self.call(out=other)
        self.assertEqual({f.name: f.read_bytes() for f in self.out.iterdir()},
                         {f.name: f.read_bytes() for f in other.iterdir()})

    def test_both_modes_emitted(self):
        self.call("--crate", "demo", "--target", "x86_64-unknown-linux-gnu")
        self.assertTrue((self.out / "index.html").is_file())
        self.assertTrue((self.out / "api-review.md").is_file())
        self.assertEqual(json.loads((self.out / "api-diff.json").read_text()), [])

    def test_rustdoc_failure_leaves_no_report_or_temp_dir(self):
        p = self.call("--crate", "demo", "--target", "x86_64-unknown-linux-gnu",
                      failure=True, env={"TEST_RUSTDOC_ERROR": "1"})
        self.assertIn("fixture rustdoc failed", p.stderr)
        self.assertFalse(self.out.exists())
        self.assertEqual(list(self.root.glob(".phenix-review-*")), [])

    def test_declines_dirty_checkout_and_existing_output(self):
        (self.head / "not-committed").write_text("dirty")
        self.assertIn("clean", self.call(failure=True).stderr)
        (self.head / "not-committed").unlink()
        self.out.mkdir()
        (self.out / "keep").write_text("original")
        self.assertIn("already exists", self.call(failure=True).stderr)
        self.assertEqual((self.out / "keep").read_text(), "original")

    def test_refuses_to_write_to_either_checkout(self):
        self.assertIn("outside both worktrees", self.call(out=self.head / "report", failure=True).stderr)
        self.assertFalse((self.head / "report").exists())


if __name__ == "__main__":
    unittest.main()
