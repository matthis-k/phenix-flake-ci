"""Generate two-revision Cargo and optional Rust API evidence in one run."""
import argparse
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import tempfile

LIB = Path(__file__).parent
manifest_evidence = runpy.run_path(str(LIB / "architecture-evidence.py"))
api_evidence = runpy.run_path(str(LIB / "public-api-evidence.py"))


def execute(command, cwd):
    process = subprocess.run(command, cwd=cwd, text=True, capture_output=True, check=False)
    if process.returncode:
        # Keep the actual compiler reason rather than publishing an empty report.
        lines = (process.stderr or process.stdout).strip().splitlines()[-25:]
        raise ValueError(f"{Path(command[0]).name} {command[1]} exited {process.returncode}:\n" + "\n".join(lines))
    return process.stdout


def revision(root):
    top = Path(execute(["git", "rev-parse", "--show-toplevel"], root).strip()).resolve()
    if top != root:
        raise ValueError("base and head must be checkout roots")
    if execute(["git", "--no-optional-locks", "status", "--porcelain=v1", "--untracked-files=normal"], root):
        raise ValueError("worktree must be clean (including untracked files)")
    return execute(["git", "rev-parse", "HEAD"], root).strip()


def write_json(path, value):
    path.write_text(api_evidence["stable"](value), encoding="utf-8")


def capture_api(cargo, root, target_dir, crate, target, features, no_defaults):
    command = [cargo, "rustdoc", "--offline", "--locked", "--manifest-path", str(root / "Cargo.toml"),
               "--package", crate, "--lib", "--target", target, "--target-dir", str(target_dir)]
    if features:
        command += ["--features", ",".join(features)]
    if no_defaults:
        command.append("--no-default-features")
    execute(command + ["--", "-Z", "unstable-options", "--output-format", "json"], root)
    outputs = list((target_dir / target / "doc").glob("*.json"))
    if len(outputs) != 1:
        raise ValueError("expected exactly one library rustdoc JSON output")
    return json.loads(outputs[0].read_text(encoding="utf-8"))


def paired_version(command, roots):
    versions = tuple(execute([command, "--version"], r).strip() for r in roots)
    if versions[0] != versions[1]:
        raise ValueError(f"base and head select different {Path(command).name} versions")
    return versions[0]


def generate(options):
    roots = (options.base.resolve(strict=True), options.head.resolve(strict=True))
    output = options.out.resolve()
    # Do not publish into a checkout being observed, including its ignored files.
    if any(output == root or root in output.parents for root in roots):
        raise ValueError("output must be outside both worktrees")
    if options.out.is_symlink() or output.exists():
        raise ValueError("output already exists")
    if not output.parent.is_dir():
        raise ValueError("output parent must already exist")
    revs = tuple(revision(root) for root in roots)
    cargo = paired_version(options.cargo, roots)
    rustdoc = paired_version(os.environ.get("RUSTDOC", "rustdoc"), roots) if options.crate else None
    with tempfile.TemporaryDirectory(prefix=".phenix-review-", dir=output.parent) as temp:
        temp = Path(temp)
        result = temp / "report"
        result.mkdir()
        base, head = [manifest_evidence["snapshot"](root / "Cargo.toml", options.cargo, False, None)
                      for root in roots]
        write_json(result / "cargo-base.json", base)
        write_json(result / "cargo-head.json", head)
        write_json(result / "cargo-diff.json", manifest_evidence["delta"](base, head))
        (result / "index.html").write_text(manifest_evidence["html_report"](head, base), encoding="utf-8")
        if options.crate:
            features = sorted(set(options.feature))
            profile = json.dumps({"target": options.target, "package": options.crate,
                                  "features": features, "defaultFeatures": not options.no_default_features},
                                 sort_keys=True, ensure_ascii=False)
            snapshots = [capture_api(options.cargo, root, temp / f"target-{i}", options.crate,
                                     options.target, features, options.no_default_features)
                         for i, root in enumerate(roots)]
            a, a_locations = api_evidence["capture"](snapshots[0], profile)
            b, b_locations = api_evidence["capture"](snapshots[1], profile)
            if any(x["target"]["triple"] != options.target for x in (a, b)):
                raise ValueError("rustdoc JSON target differs from requested target")
            delta = api_evidence["compare"](a, b)
            write_json(result / "api-diff.json", delta)
            write_json(result / "api-locations.json", {"base": a_locations, "head": b_locations})
            write_json(result / "api-base.json", a)
            write_json(result / "api-head.json", b)
            (result / "api-review.md").write_text(api_evidence["review"](a, b, a_locations, b_locations),
                                                   encoding="utf-8")
        if tuple(revision(root) for root in roots) != revs:
            raise ValueError("source revisions changed during capture")
        if output.exists():
            raise ValueError("output already exists")
        write_json(result / "provenance.json", {"schema": 1, "base": revs[0], "head": revs[1],
                                                "cargo": cargo, "rustdoc": rustdoc})
        result.rename(output)


def main():
    parser = argparse.ArgumentParser(prog="phenix-architecture-diff", description=__doc__)
    parser.add_argument("--base", required=True, type=Path)
    parser.add_argument("--head", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--cargo", default="cargo")
    parser.add_argument("--crate", help="Opt in to compiling public rustdoc JSON for one library")
    parser.add_argument("--target")
    parser.add_argument("--feature", action="append", default=[])
    parser.add_argument("--no-default-features", action="store_true")
    args = parser.parse_args()
    if args.crate and (not args.target or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]*", args.target)):
        parser.error("--crate requires an explicit built-in target triple")
    if not args.crate and (args.target or args.feature or args.no_default_features):
        parser.error("--target and feature switches require --crate")
    if any(not feature or feature.startswith("-") or "," in feature or any(c.isspace() for c in feature)
           for feature in args.feature):
        parser.error("pass one feature name per --feature")
    try:
        # Resolve command paths once, not relative to each checkout.
        if "/" in args.cargo:
            args.cargo = os.path.abspath(args.cargo)
        generate(args)
    except (OSError, KeyError, TypeError, ValueError, subprocess.CalledProcessError) as error:
        detail = getattr(error, "stderr", None) or str(error)
        parser.exit(1, f"phenix-architecture-diff: {detail.strip()}\n")
    print(args.out)


if __name__ == "__main__":
    main()
