# User-facing runtime command; reports are not required checks.
{ pkgs, rustToolchain ? null }:
let
  sources = pkgs.linkFarm "phenix-architecture-diff-source" [
    { name = "architecture-diff.py"; path = ./architecture-diff.py; }
    { name = "architecture-evidence.py"; path = ./architecture-evidence.py; }
    { name = "public-api-evidence.py"; path = ./public-api-evidence.py; }
  ];
in pkgs.writeShellScriptBin "phenix-architecture-diff" ''
  export PATH="${pkgs.lib.makeBinPath ([ pkgs.git ] ++ pkgs.lib.optional (rustToolchain != null) rustToolchain)}:$PATH"
  exec ${pkgs.python3}/bin/python3 ${sources}/architecture-diff.py "$@"
''
