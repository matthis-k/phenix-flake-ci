{ pkgs }:
pkgs.writeShellScriptBin "phenix-architecture" ''
  exec ${pkgs.python3}/bin/python3 ${./architecture-evidence.py} "$@"
''
