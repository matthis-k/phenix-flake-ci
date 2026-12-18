"""Regression examples for both languages, comparisons and non-blocking output."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from checks import analyze
from report import annotate

HERE = Path(__file__).resolve().parent


def rules(path, source, policy=None, deps=None):
    findings, _ = analyze(path, source, policy or {}, deps or {})
    return [(f.rule, f.level) for f in findings]


class Signals(unittest.TestCase):
    def test_rust_notes_and_foreign_contracts(self):
        src = '''/// # Safety
/// Caller keeps p alive.
#[no_mangle]
pub unsafe extern "C" fn read(p: *const u8) {
    // SAFETY: the caller guarantees validity.
    unsafe { *p };
    unsafe { /* SAFETY: same lifetime. */ *p };
    let s = r#"unsafe { *p }"#;
    /* unsafe { *p } */
}'''
        self.assertEqual(rules("src/lib.rs", src), [])
        changed = src.replace("# Safety", "Usage").replace("SAFETY: the", "the")
        self.assertCountEqual(rules("src/lib.rs", changed),
                              [("R8.api", "critical"), ("R8.block", "critical")])

    def test_safety_note_before_a_binding_or_return(self):
        src = """// SAFETY: allocator layout is forwarded unchanged.
        let ptr = unsafe { System.alloc(layout) };
        // SAFETY: pointer remains valid until release.
        let mut result: *mut u8 =
            unsafe { obtain(ptr) };
        // SAFETY: this operation consumes the original handle.
        return unsafe { finish(result) };"""
        self.assertEqual(rules("src/lib.rs", src), [])

    def test_safety_note_cannot_cross_a_statement_or_come_from_an_attribute(self):
        src = """// SAFETY: valid for the first operation only.
        let p = unsafe { read() };
        let other = unsafe { write(p) };
        #[doc = "SAFETY: string in an attribute"]
        unsafe { third() };"""
        self.assertEqual(rules("src/lib.rs", src), [("R8.block", "critical")] * 2)

    def test_ordinary_counts_do_not_emit_findings(self):
        src = 'pub fn f() { let s = ".unwrap()"; x.unwrap(); }'
        findings, counts = analyze("lib.rs", src, {}, {})
        self.assertEqual((findings, counts["Rust unwrap calls"]), ([], 1))

    def test_layout_owner(self):
        source = """import QtQuick.Layouts 1.15 as L
L.RowLayout {
    Item { Layout.fillWidth: true
        Item { anchors.fill: parent }
        // anchors.top: parent.top
        property string sample: "anchors.left: parent.left"
        property string literal: `anchors.fill: parent`
    }
    Button { anchors.fill: undefined }
}"""
        self.assertEqual(rules("A.qml", source), [])
        self.assertEqual(rules("A.qml", source.replace("undefined", "parent")),
                         [("Q3.geometry", "critical")])

    def test_explicit_visual_parent_is_a_hint_in_either_order(self):
        for properties in ("parent: wide ? header : slot; anchors.fill: parent",
                           "anchors.fill: parent; parent: slot"):
            src = "import QtQuick.Layouts\nRowLayout { Editor { " + properties + " } }"
            self.assertEqual(rules("Form.qml", src), [("Q3.parent", "review")])

    def test_nested_or_commented_parent_cannot_downgrade_a_warning(self):
        src = """import QtQuick.Layouts
RowLayout {
    Item { parent: slot }
    Item {
        Item { parent: other }
        // parent: slot
        property Item view: wide ? parent : other
        anchors.fill: parent
    }
}"""
        self.assertEqual(rules("Form.qml", src), [("Q3.geometry", "critical")])

    def test_imports_are_scoped(self):
        policy = {"imports": {"Phenix/*": ["Quickshell"]}}
        src = "import Quickshell.Io\nItem {}"
        self.assertEqual(rules("Phenix/Ui/X.qml", src, policy), [("Q5.import", "critical")])
        self.assertEqual(rules("demo/X.qml", src, policy), [])
        self.assertEqual(rules("Phenix/X.qml", "// " + src, policy), [])

    def test_binding_write_is_only_a_review_request(self):
        src = "Item {\n enabled: model.ready\n onClicked: enabled = false\n}"
        self.assertEqual(rules("X.qml", src), [("Q2.write", "review")])

    def test_renamed_inherited_and_target_dependencies(self):
        source = """[package]
name = "core"
[target.'cfg(unix)'.dependencies]
alias.workspace = true
[dev-dependencies]
product = "1"
"""
        policy = {"dependencies": {"core": ["product*"]}}
        self.assertEqual(rules("Cargo.toml", source, policy, {"alias": {"package": "product"}}),
                         [("S2.dependency", "critical")])
        self.assertEqual(rules("Cargo.toml", source, policy, {"alias": "0.1"}), [])


class Reports(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.org")

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True)

    def commit(self):
        self.git("add", "-A", "--", ".", ":!out")
        self.git("commit", "-qm", "example")

    def report(self, *args, status=0):
        proc = subprocess.run([sys.executable, str(HERE / "report.py"), "--github",
                               "--out", "out", *args], cwd=self.root, capture_output=True, text=True)
        self.assertEqual(proc.returncode, status, proc.stderr)
        out = self.root / "out"
        self.assertTrue((out / "report.md").read_text())
        self.assertTrue((out / "summary.md").read_text())
        return json.loads((out / "report.json").read_text()), proc.stdout

    def test_new_existing_removed_and_repeatability(self):
        file = self.root / "api.rs"
        file.write_text("unsafe { old() }\nunsafe { gone() }\n")
        self.commit()
        file.write_text("// moved down\nunsafe { old() }\nunsafe { new() }\n")
        self.commit()
        file.write_text("uncommitted content")
        data, log = self.report("--base", "HEAD^")
        self.assertEqual([x["state"] for x in data["findings"]], ["new", "existing"])
        self.assertEqual(log.count("::warning"), 1)
        self.assertIn("line=3", log)
        first = {p.name: p.read_bytes() for p in (self.root / "out").iterdir()}
        self.report("--base", "HEAD^")
        self.assertEqual(first, {p.name: p.read_bytes() for p in (self.root / "out").iterdir()})

    def test_renames_and_symlinks(self):
        (self.root / "a.rs").write_text("unsafe { old() }")
        (self.root / "link.rs").symlink_to("/nonexistent")
        self.commit()
        (self.root / "a.rs").rename(self.root / "b.rs")
        self.commit()
        data, log = self.report("--base", "HEAD^")
        self.assertEqual((data["scanned"], log), (1, ""))
        self.assertEqual(data["findings"][0]["state"], "existing")

    def test_missing_base_and_invalid_policy_are_visible(self):
        (self.root / "lib.rs").write_text("unsafe { new() }")
        self.commit()
        d, log = self.report("--base", "missing", status=2)
        self.assertEqual(d["status"], "incomplete")
        self.assertIn("::notice", log)
        (self.root / ".github").mkdir()
        (self.root / ".github/code-quality.toml").write_text('[imports]\npath = "oops"')
        self.commit()
        d, log = self.report(status=2)
        self.assertEqual(d["status"], "incomplete")

    def test_unsafe_path_does_not_create_commands(self):
        (self.root / "a\n::error::oops.rs").write_text("unsafe { new() }")
        self.commit()
        data, log = self.report()
        self.assertNotIn("::error", log)
        self.assertEqual(data["findings"][0]["state"], "current")
        self.assertNotIn("::error", (self.root / "out/summary.md").read_text())

    def test_annotations_are_bounded_and_review_items_silent(self):
        example = dict(rule="R8.block", path="a.rs", line=5, message="test", state="new")
        buf = io.StringIO()
        with redirect_stdout(buf):
            annotate(dict(status="complete", problems=[], findings=[
                dict(example, level="review"), *[dict(example, level="critical")] * 16]))
        self.assertEqual(buf.getvalue().count("::warning"), 10)


if __name__ == "__main__":
    unittest.main()
