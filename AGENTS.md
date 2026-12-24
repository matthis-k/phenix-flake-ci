# Agent guidance

This repository owns CI semantics, generation and reusable workflows. Check an actual consumer and its pinned workflow revision. Keep build scheduling in Nix when using remote builders.

## Issues and pull requests

- Before filing, search open and closed issues and PRs in the owning and affected repositories. Reuse the matching thread. Report bugs as the [shared guide](https://github.com/matthis-k/phenix/blob/dev/CONTRIBUTING.md) describes.
- Follow the [branch and pin lifecycle](docs/lifecycle.md) for branches, PRs, pins and releases. Link issues with `Refs owner/repo#N` and report checks and gaps in the PR.
- Before merging a workflow change, try it in `phenix-ai`, then use a merge commit: see [Change `phenix-flake-ci`](docs/lifecycle.md#change-phenix-flake-ci).
- Merge only with delegated authority. Never push to `main`; it moves only through the promotion workflow.
