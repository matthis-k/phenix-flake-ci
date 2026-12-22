let
  mkPinPolicyCommand = import ./mk-pin-policy-command.nix;
  mkMaintenance = import ./mk-maintenance.nix {
    ciSchemaVersion = 3;
    normalizeGitHooks = import ./normalize-git-hooks.nix;
    renderMaintenance = import ./render-maintenance-with-cache.nix;
    renderGithubWorkflow = import ./render-github-workflow.nix;
  };

  command = mkPinPolicyCommand {
    owner = "acme";
    repoPattern = "^app";
    sharedInput = "app-pins";
    independentInputs = [ "hypr" ];
  };

  maintenance = mkMaintenance {
    commands.check.commands = {
      pin-policy = command;
      format = {
        ci = {
          enable = true;
          stage = "source";
          name = "Source";
        };
        exec = "true";
      };
    };
    ci.github.enable = true;
  };
  workflow = builtins.replaceStrings [ "\n" ] [ " " ] maintenance.ci.github.workflow;

  rejects = args: !(builtins.tryEval (builtins.deepSeq (mkPinPolicyCommand args) true)).success;
in
{
  pinPolicyRendersOwnStageWithTokenAndBase =
    assert builtins.match ".*name: \"Pin policy\".*" workflow != null;
    assert builtins.match ".*GH_TOKEN: \"\\$\\{\\{ github.token }}\".*" workflow != null;
    assert
      builtins.match ".*PHENIX_PIN_BASE: \"\\$\\{\\{ github.base_ref \\|\\| github.ref_name }}\".*" workflow
      != null;
    assert builtins.match ".*command\\\\\":\\\\\"check/pin-policy.*" workflow != null;
    true;

  pinPolicyDefaultsToReportMode =
    assert builtins.match ".*pin-policy.py --config .*" command.exec != null;
    assert command.ci.stage == "pin-policy";
    true;

  pinPolicyRejectsInvalidConfiguration =
    assert rejects { owner = ""; };
    assert rejects {
      owner = "acme";
      mode = "strict";
    };
    assert rejects {
      owner = "acme";
      checks = [ "typo" ];
    };
    assert rejects {
      owner = "acme";
      checks = [ "shared" ];
    };
    assert rejects {
      owner = "acme";
      sharedInput = "p";
      defaultBase = "trunk";
    };
    true;

  pinPolicyAppWrapsTheCommand =
    let
      fakePkgs = {
        git = "git";
        nix = "nix";
        python3 = "python3";
        writeShellApplication = a: a;
      };
      app = import ./mk-pin-policy-app.nix {
        pkgs = fakePkgs;
        owner = "acme";
        checks = [ "branch" ];
      };
    in
    assert app.name == "pin-policy";
    assert
      app.runtimeInputs == [
        "git"
        "nix"
        "python3"
      ];
    assert builtins.match ".*pin-policy.py --config .*" app.text != null;
    true;
}
