"""CLI tests exercise real Cargo; no registry, dependencies, or project rules."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("architecture-evidence.py").resolve()


class EvidenceCli(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "Cargo.toml").write_text('[workspace]\nresolver = "2"\nmembers = ["a","b","c"]\n')
        for name in "abc":
            member = self.root / name
            (member / "src").mkdir(parents=True)
            (member / "src/lib.rs").touch()
            (member / "Cargo.toml").write_text(f'[package]\nname = "{name}"\nversion = "0.1.0"\nedition = "2021"\n')
        self.extend("a", '[dev-dependencies]\nb = { path = "../b" }\n'
                         '[target.\'cfg(windows)\'.dependencies]\nc = { path = "../c" }\n')
        self.extend("b", '[features]\nextra = []\n')
        self.lock()

    def extend(self, member, spec):
        with (self.root / member / "Cargo.toml").open("a") as out:
            out.write(spec)

    def lock(self):
        subprocess.run(["cargo", "generate-lockfile", "--offline"], cwd=self.root, check=True)

    def call(self, *args, ok=True, cwd=None):
        p = subprocess.run([sys.executable, str(SCRIPT), *args], cwd=cwd or self.root,
                           text=True, capture_output=True)
        self.assertEqual(p.returncode == 0, ok, p.stderr)
        return p

    def capture(self, *args):
        return json.loads(self.call("capture", *args).stdout)

    def test_scopes_and_target_filter(self):
        first = self.capture()
        self.assertEqual({(e["kind"], e["condition"]) for e in first["edges"]},
                         {("dev", None), ("normal", "cfg(windows)")})
        linux = self.capture("--resolved", "--target", "x86_64-unknown-linux-gnu")
        self.assertEqual([x["kind"] for x in linux["edges"]], ["dev"])
        self.assertNotIn(str(self.root), json.dumps(linux))
        self.call("capture", "--target", "x86_64-unknown-linux-gnu", ok=False)

    def test_diff_report_and_config_guard(self):
        base, head = self.root / "base.json", self.root / "head.json"
        base.write_text(self.call("capture").stdout)
        self.extend("c", '[dependencies]\nrenamed = { package = "b", path = "../b", '
                         'optional = true, features = ["extra"], default-features = false }\n')
        self.lock()
        head.write_text(self.call("capture").stdout)
        result = json.loads(self.call("compare", str(base), str(head)).stdout)
        self.assertEqual(result["edges"]["removed"], [])
        [edge] = result["edges"]["added"]
        self.assertEqual((edge["from"], edge["to"], edge["name"], edge["features"]),
                         ("c/Cargo.toml", "b/Cargo.toml", "renamed", ["extra"]))
        human = self.call("compare", str(base), str(head), "--format", "markdown").stdout
        self.assertIn("without default features; features: extra", human)
        head.write_text(self.call("capture", "--resolved").stdout)
        self.assertIn("selection", self.call("compare", str(base), str(head), ok=False).stderr)

    def test_determinism_move_and_render(self):
        first = self.call("capture").stdout
        self.assertEqual(self.call("capture").stdout, first)
        other = self.root / "other"
        other.mkdir()
        for name in ("Cargo.toml", "Cargo.lock"):
            shutil.copyfile(self.root / name, other / name)
        for name in "abc":
            shutil.copytree(self.root / name, other / name)
        self.assertEqual(self.call("capture", cwd=other).stdout, first)
        saved = self.root / "saved.json"
        saved.write_text(first)
        self.assertIn("2 typed edges", self.call("render", str(saved), "--format", "markdown").stdout)
        self.assertIn("style=dashed", self.call("render", str(saved), "--format", "dot").stdout)

    def test_html_review_is_deterministic_after_comment_only_edit(self):
        base, head = self.root / "base.json", self.root / "head.json"
        base.write_text(self.call("capture").stdout)
        self.extend("a", "# comment only\n")
        (self.root / "a/src/lib.rs").write_text("// not a dependency\n")
        head.write_text(self.call("capture").stdout)
        self.assertEqual(base.read_bytes(), head.read_bytes())
        opts = ("review", str(head), "--base", str(base))
        report = self.call(*opts).stdout
        self.assertEqual(report, self.call(*opts).stdout)
        self.assertIn("<h2>Added dependencies</h2><p>None.</p>", report)
        self.assertIn("<details><summary>", report)
        self.assertIn('<h2 id="crate-index">Crate index</h2>', report)
        self.assertNotIn(str(self.root), report)

    def test_html_review_escapes_text_and_rejects_mixed_selections(self):
        base, head = self.root / "base.json", self.root / "head.json"
        data = self.capture()
        data["nodes"][0]["name"] = '<script>alert(1)</script>'
        base.write_text(json.dumps(data))
        report = self.call("review", str(base)).stdout
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", report)
        self.assertNotIn("<script>", report)
        self.assertIn("no baseline", report)
        head.write_text(self.call("capture", "--resolved").stdout)
        self.assertIn("different selection",
                      self.call("review", str(head), "--base", str(base), ok=False).stderr)

    def test_no_silent_fallback(self):
        (self.root / "Cargo.lock").unlink()
        error = self.call("capture", "--resolved", ok=False)
        self.assertEqual(error.stdout, "")
        self.assertIn("cargo metadata failed", error.stderr)


if __name__ == "__main__":
    unittest.main()
