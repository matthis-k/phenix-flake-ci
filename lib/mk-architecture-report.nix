# Optional output: a deterministic render from already-captured evidence.
# Keep extraction separate so render nodes never need Cargo caches or source.
{ pkgs, head, base ? null }:
let
  tool = import ./mk-architecture-evidence.nix { inherit pkgs; };
in
pkgs.runCommand "phenix-architecture-report" { } ''
  mkdir -p "$out"
  cp ${head} "$out/graph.json"
  ${tool}/bin/phenix-architecture review "$out/graph.json" ${if base == null then "" else "--base ${base}"} > "$out/index.html"
  ${tool}/bin/phenix-architecture render "$out/graph.json" --format dot > "$out/graph.dot"
  ${if base == null then "" else ''
    ${tool}/bin/phenix-architecture compare ${base} "$out/graph.json" > "$out/diff.json"
  ''}
''
