# The pin check as a standalone program, for repositories without an
# mkMaintenance declaration. Takes pkgs plus the mkPinPolicyCommand arguments.
# Expose it as a flake app and run `nix run .#pin-policy` in CI.
{ pkgs, ... }@args:
let
  command = import ./mk-pin-policy-command.nix (builtins.removeAttrs args [ "pkgs" ]);
in
pkgs.writeShellApplication {
  name = "pin-policy";
  runtimeInputs = command.runtimeInputs pkgs;
  text = command.exec;
}
