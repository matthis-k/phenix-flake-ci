# Architecture evidence

Compare two clean Rust worktrees with `architecture-diff`, or generate an
optional standalone snapshot. Outputs describe the observed structure, not
architecture correctness. They do not gate consumer CI.

## Compare two clean Git worktrees

The optional command generates the workspace HTML, graph JSON and revision
provenance together. A single flag opts into the slower public-API capture.
Register it separately from your required checks:

```nix
packages.${system}.architecture-diff = ciLib.mkArchitectureDiff {
  inherit pkgs;
  # Optional: rustToolchain = yourPinnedCargoRustcRustdocPackage;
};
```

From a real workspace with a pinned Cargo available:

```sh
nix run .#architecture-diff -- --base ../canvas-base --head ../canvas-head \
  --out /tmp/phenix-architecture-diff
```

Add `--crate canvas-core --target x86_64-unknown-linux-gnu` for `api-review.md`
and its JSON files. Use the same toolchain in both worktrees; Rustdoc must emit
the supported JSON format. Pass `--no-default-features` or repeat the
`--feature` option if that is the comparison profile. The workspace graph
remains declared Cargo dependencies, not feature-resolved edges, in either
mode. Cargo and Rustdoc come from the supplied toolchain or the executing
environment; manifest-only mode needs no Rustdoc. Python and Git are packaged
by Nix, so no additional tool setup is needed for those.

This is a local runtime command over worktrees, not an impure Nix derivation.
It uses offline, locked Cargo commands. Populate the project's dependency cache
before asking for the API capture. Running Rustdoc may execute Cargo build
scripts or proc macros; only run it for trusted revisions. For sandboxed or
distributed rendering, keep using `mkArchitectureReport` and
`mkPublicApiEvidence` with pre-generated JSON as declared inputs. The command
does not check out commits or overwrite previous reports. It rejects dirty
worktrees, captures both revision IDs, and leaves no output directory if
capture fails.

## Capture Cargo evidence directly

Zero project configuration for Cargo workspaces. Requires Python 3 and the
project's Cargo. The Nix wrapper is optional and intentionally uses the consumer's
Cargo rather than substituting a toolchain.

```nix
ci.lib.mkArchitectureEvidence { inherit pkgs; }
```

With that wrapper on PATH:

```sh
phenix-architecture capture --manifest-path Cargo.toml > evidence.json
phenix-architecture render evidence.json --format markdown > overview.md
phenix-architecture render evidence.json --format dot | dot -Tsvg > dependencies.svg
phenix-architecture compare base.json evidence.json --format markdown
```

Without Nix, substitute `python3 /path/to/phenix-flake-ci/lib/architecture-evidence.py`.
Capture a base revision and head revision in separate checkouts with the same
toolchain and settings. Existing CI can archive these files without checking
in a baseline. No output is a pass/fail architecture verdict. Extraction itself
fails visibly when it cannot produce evidence. No network is used by the utility.

**Declared path** (default): Cargo's manifest model, restricted to declared
path dependencies between workspace members. It includes conditional/optional
declarations and requested dependency features, not necessarily enabled ones;
registry/git dependencies and redirected registry aliases are intentionally
excluded. **Resolved** (`capture --resolved --target x86_64-unknown-linux-gnu`):
Cargo's resolved workspace-to-workspace edges, for the selected target if given.
It needs the locked dependencies already cached. This is Cargo's metadata graph,
not a particular target's full compiler invocation graph. A build category
means a build dependency, not a Nix derivation. Neither mode inspects use sites,
imports within crates, runtime registrations, platform ABI, or authority.
Compare only like-for-like snapshots. Crate IDs are manifest paths relative to
the workspace; a moved manifest appears as removal/addition. Missing cache is
reported, never silently swapped for a declared report.
## Optional offline review

```sh
phenix-architecture review head.json --base base.json > index.html
```

Open `index.html` without a service or JavaScript. The report leads with changes,
then groups workspace packages by their existing top-level paths. Expand a crate
for its incoming and outgoing dependencies, along with manifest paths, Cargo edge
kinds and conditions. A manifest dependency is not evidence that code uses it.

To expose the same artifact as an ordinary Nix package (not as a check):

```nix
packages.${system}.architecture-report = ciLib.mkArchitectureReport {
  inherit pkgs;
  head = ./head.json;
  base = ./base.json; # optional
};
```

Build with `nix build .#architecture-report`. The output contains `index.html`, `graph.dot`,
`graph.json`, and, with a matching baseline, `diff.json`. Render from fresh pinned
captures; the JSON in this example is input data, not a second hand-maintained
description of the architecture. This Nix output requires no checkout or Cargo
cache once those captures exist. Module/type diagrams and symbol indexing are
not part of this package.
## Public API evidence from captured Rustdoc JSON

The manifest report cannot see a provider type leaking through a dependency
that already existed. Try a separate, optional compiler-backed view before
reading the broader graph. Produce public-only Rustdoc JSON for the same
crate, target, toolchain and Cargo features in base and head. The pilot used
format 61 (Rust 1.100.1 as installed in the experiment); the renderer rejects
other formats rather than guessing. The [JSON interface is unstable](https://doc.rust-lang.org/rustdoc/unstable-features.html).
For production use a pinned toolchain with that format; the local pilot enabled
unstable rustdoc on its fixed installed toolchain for the experiment.

```nix
packages.${system}.public-api-evidence = ciLib.mkPublicApiEvidence {
  inherit pkgs;
  base = ./base.rustdoc.json;
  head = ./head.rustdoc.json;
  scope = "x86_64 Linux · Cargo default features";
};
```

The capsule `review.md` lists named relationships in public free functions,
reachable public trait functions, public struct fields, and public enum variant
fields, with source declaration locations. Payload-free variants are included
as declarations. Public inherent functions on reachable structs and enums are
identified by their complete supported impl target and name, so specialized
implementations do not collapse into one declaration. Trait implementations
are not traversed. Unsupported impl target forms (e.g. const generic arguments)
are omitted and counted in the report. Generic parameter renaming may change
the displayed identity; impl bounds are not captured. The JSON files
preserve canonical snapshots, the diff and separate source locations. Local
re-exports lead to the underlying canonical compiler definition; the displayed
definition path is not a consumer import path. Alias-only changes and ambiguous
globs are not reported as API verdicts. Common type forms in fields and function signatures also preserve
nesting, so `Option<Vec<T>>` is distinct from `Vec<Option<T>>` even when
the named relationships are identical. Function shapes are recorded by
argument position and return; unsupported forms are omitted rather than
guessed. Snapshot schema 3 includes this additional evidence and must be
compared with a fresh schema 3 baseline.

No prose or function bodies enter the graph. This is not API compatibility
checking: trait implementations, external re-exports,
attributes, and generic/trait bounds are outside scope. Cargo feature consistency is the caller's
responsibility; the renderer compares the supplied scope and recorded target
profile. Compare the same workspace revision selection and locked inputs, not
arbitrarily generated documentation.

In one Canvas pilot the Cargo graph was byte-identical across the change. The
803-byte packet pointed a blind reviewer to a concrete Geometry provider exposed
through `Option` on a public composition API. The reviewer did not flag the
second new API, which took a permitted shared input type. An internal use was
not in the packet, by design. That is evidence of a focused handoff, not a
measured advantage over reading a short Git diff.
