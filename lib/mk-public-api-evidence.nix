# Render already-generated public rustdoc JSON. Capture configuration stays
# with the consumer's Rust package, not with the report builder.
{ pkgs, base, head, scope }:
pkgs.runCommand "phenix-public-api-evidence" {
  inherit base head scope;
} ''
  ${pkgs.python3}/bin/python3 ${./public-api-evidence.py} "$base" "$head" --scope "$scope" --out "$out"
''
