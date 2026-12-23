#!/usr/bin/env python3
"""Ensure reusable CI Nix store retention is configurable and consistent."""

from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = (
    "flake-checks.yml",
    "flake-dag-staged.yml",
    "flake-nix-builders.yml",
)
SETTING = "cache_max_store_size_linux"


class CacheRetentionWorkflowTests(unittest.TestCase):
    def test_every_reusable_workflow_declares_and_uses_the_same_policy(self):
        defaults = set()
        for name in WORKFLOWS:
            with self.subTest(workflow=name):
                source = (ROOT / ".github" / "workflows" / name).read_text()
                declaration = re.search(
                    r"^\s+" + SETTING
                    + r":(?:\s*\{[^}]*default:\s*[\"']?(\d+G)[\"']?[^}]*\}|"
                    + r"\s*\n(?:\s+[^\n]*\n)*?\s+default:\s*[\"']?(\d+G)[\"']?)",
                    source,
                    re.MULTILINE,
                )
                self.assertIsNotNone(declaration, name)
                defaults.add(next(value for value in declaration.groups() if value is not None))
                self.assertEqual(
                    source.count(
                        "gc-max-store-size-linux: ${{ inputs." + SETTING + " }}"
                    ),
                    1,
                    "only the shared cache writer must own GC retention",
                )
                self.assertNotIn('gc-max-store-size-linux: "4G"', source)
        self.assertEqual(defaults, {"6G"})

    def test_read_only_shards_never_publish_shared_store(self):
        for name in ("flake-checks.yml", "flake-dag-staged.yml"):
            source = (ROOT / ".github" / "workflows" / name).read_text()
            self.assertIn("save: false", source)

    def test_staged_pr_prebuild_restores_trusted_main_read_only(self):
        source = (ROOT / ".github" / "workflows" / "flake-dag-staged.yml").read_text()
        self.assertIn("permissions:\n  contents: read", source)
        self.assertNotIn("id-token: write", source)
        self.assertNotIn("TS_OAUTH_CLIENT_ID", source)
        self.assertNotIn("secrets: inherit", source)
        writer = source.split("  shared:\n", 1)[1].split("  leaf:\n", 1)[0]
        self.assertIn(
            "primary-key: ${{ needs.plan.outputs.cache_prefix }}-${{ github.sha }}",
            writer,
        )
        self.assertIn(
            "restore-prefixes-first-match: |\n"
            "            remote-${{ needs.plan.outputs.cache_prefix }}-\n"
            "            ${{ needs.plan.outputs.cache_prefix }}-",
            writer,
        )
        self.assertNotIn("primary-key: remote-", writer)
        # PR-origin data never overwrites or publishes trusted-main cache keys.
        self.assertNotIn("TS_", writer)
        for job in ("  leaf:\n", "  join:\n"):
            section = source.split(job, 1)[1]
            if job == "  leaf:\n":
                section = section.split("  join:\n", 1)[0]
            self.assertIn("save: false", section)
            self.assertNotIn("save: true", section)
            self.assertNotIn("secrets: inherit", section)
            self.assertNotIn(
                "remote-${{ needs.plan.outputs.cache_prefix }}-", section,
                "leaf/join must restore the exact-head prebuild cache",
            )

    def test_remote_builder_cache_stays_in_trusted_coordinator(self):
        source = (ROOT / ".github" / "workflows" / "flake-nix-builders.yml").read_text()
        self.assertIn("Restore and save trusted remote Nix store", source)
        self.assertIn("remote-${{ needs.plan.outputs.cache_prefix }}-", source)

    def test_changed_lock_restores_older_store_of_the_same_family(self):
        # The exact prefix comes first; the family (without the key-file hash)
        # is the fallback. Purging covers the family, so older locks' stores
        # of the same branch do not pile up.
        remote = (ROOT / ".github" / "workflows" / "flake-nix-builders.yml").read_text()
        self.assertIn('echo "cache_family=${prefix%-*}"', remote)
        self.assertLess(remote.index("remote-${{ needs.plan.outputs.cache_prefix }}-"),
                        remote.index("remote-${{ needs.plan.outputs.cache_family }}-"))
        self.assertIn("format('remote-{0}-', needs.plan.outputs.cache_family)", remote)
        local = (ROOT / ".github" / "workflows" / "flake-local-dag.yml").read_text()
        self.assertIn('echo "cache_family=${prefix%-*}"', local)
        self.assertIn("local-${{ steps.plan.outputs.cache_family }}-", local)
        self.assertIn("remote-${{ steps.plan.outputs.cache_family }}-", local)

    def test_every_store_writer_roots_built_outputs_before_trimming(self):
        for name in ("flake-nix-builders.yml", "flake-local-dag.yml"):
            source = (ROOT / ".github" / "workflows" / name).read_text()
            self.assertEqual(source.count("flake-check-dag.py retain"), 1, name)
            self.assertLess(source.index("flake-check-dag.py verify"), source.index("flake-check-dag.py retain"))

    def test_builders_outlive_a_long_coordinator(self):
        remote = (ROOT / ".github" / "workflows" / "flake-nix-builders.yml").read_text()
        self.assertIn("hold --timeout 3600", remote)


if __name__ == "__main__":
    unittest.main()
