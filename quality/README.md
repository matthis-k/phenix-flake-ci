# Advisory code quality

Use this action in a separate read-only workflow. Pin the action to the
reviewed commit. Give the job `continue-on-error: true`, no secrets and no
dependents. It checks out the selected tree itself. It never runs Cargo,
Nix, Qt or other commands supplied by the consumer.

Pull requests compare the GitHub merge tree with its first parent (the PR
base). Pushes compare the last commit with its first parent. Manual runs
show the current inventory. The `code-quality` artifact contains `report.md`,
`report.json` and a short `summary.md`. Both sides use the head policy.
Read the [review guide](https://github.com/matthis-k/phenix/blob/dev/docs/code-quality.md)
for design questions that require human judgment.

## Run locally

From the checkout to inspect, set `quality` to this directory in a separate
trusted checkout of phenix-flake-ci. Use Python 3.11 or newer and Git.

```sh
venv=$(mktemp -d)
python3 -m venv "$venv"
"$venv/bin/python" -m pip install --no-deps --only-binary=:all: --require-hashes -r "$quality/requirements.txt"
"$venv/bin/python" "$quality/test_report.py" -v
"$venv/bin/python" "$quality/report.py" --base HEAD^1 --head HEAD --out "$venv/report"
```

Omit `--base` for an inventory. Only committed regular files are read, including
tests. Symlinks, submodules, build outputs outside Git and uncommitted changes
are excluded. Invalid input produces an incomplete report and local exit 2.
In CI, analysis failures are advisory and marked incomplete. Finding counts
never set the exit code. The provider tests verify reporter behavior.

## Interpret the results

| Rule | Evidence | Review |
| --- | --- | --- |
| S2.dependency | A normal or build dependency matches a prohibited package pattern, including target tables, aliases and root workspace inheritance. | Inspect the declaration and ownership. Development dependencies are excluded. |
| R8.api | A public unsafe function has no preceding Rustdoc Safety heading. | Document the caller obligations. |
| R8.block | An unsafe block has no adjacent SAFETY comment with text. Notes can also precede a simple let binding or return. | Explain the guarantee at that operation. |
| Q3.geometry | A direct child of an imported Qt Quick layout sets an anchor without an explicit parent binding. | Check who manages that item. |
| Q5.import | A file imports a prohibited module or submodule. | Move host behavior to a consumer. |
| Q2.write | A simple signal handler assigns a property name that is also bound to a member in the file. | Check object identity and binding intent. This hint never emits a warning. |
| Q3.parent | An anchored child declares its own visual parent. | Inspect the possible parents. This hint never emits a warning. |

The first five rules label candidates critical for review. A comparison
annotates up to ten new critical candidates. A manual run annotates up to
ten current ones. Existing findings stay visible in the artifact. The
summary counts declarations and calls, including test code, without
grading them. A zero count proves no broader property.

The scanner masks comments and literals using Pygments. It cannot resolve
types, macros, dynamic object ownership or all QML scopes. Cargo analysis
covers declarations and root workspace inheritance, not resolved features
or nested workspaces. Findings match within a file by rule and a short
normalized signature, ignoring line movement. Exact file moves are paired
one to one. Edited renames, identical signatures and policy changes can
affect that comparison. JSON retains exact paths. Display paths are sanitized.

## Optional repository policy

Set only the boundaries the repository actually owns in
`.github/code-quality.toml`. Package names use case-sensitive shell globs.
Import rules use repository-relative path globs where `*` includes slashes.
Module names include submodules.

```toml
[dependencies]
phenix-graph = ["phenix-kernel", "phenix-storage*"]

[imports]
"Phenix/*.qml" = ["Quickshell"]
```
