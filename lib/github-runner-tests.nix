let
  render = import ./render-github-workflow.nix;
  jobs = [{
    id = "iso";
    name = "ISO";
    runner = "ubuntu-latest";
    timeout = 240;
    needs = [ ];
    env = { };
    cache = null;
    commands = [{ id = "build"; path = [ "build" ]; name = "Build"; }];
  }];
  workflow = render {
    inherit jobs;
    runDrafts = true;
    locked = true;
    pullRequestPaths = [ "installer/**" "flake.lock" ];
    jobOptions.iso = {
      runnerProfile = "ubuntu-kvm";
      artifacts = [ "vm-results/*.log" ];
    };
    nixCache = { enable = true; jobs = [ "iso" ]; primaryKey = "fixture"; };
  };
  flat = builtins.replaceStrings [ "\n" ] [ " " ] workflow;
  rejects = options: !(builtins.tryEval (builtins.deepSeq (render ({ inherit jobs; } // options)) true)).success;
in {
  githubRunnerProfileBeforeCache =
    assert builtins.match ".*Prepare runner and KVM.*test -e /dev/kvm.*install-nix-action.*Restore and save Nix store.*" flat != null;
    true;
  githubArtifactsAlways =
    assert builtins.match ".*Upload diagnostics.*if: always[(][)].*upload-artifact@.*vm-results/[*][.]log.*if-no-files-found: ignore.*" flat != null;
    true;
  githubDraftPathsAndLocked =
    assert builtins.match ".*pull_request:.*paths:.*installer/[*][*].*flake.lock.*" flat != null;
    assert builtins.match ".*draft == false.*" flat == null;
    assert builtins.match ".*nix run --quiet --no-update-lock-file --no-write-lock-file.*" flat != null;
    true;
  githubRunnerOptionsRejectInvalid =
    assert rejects { jobOptions.missing.artifacts = [ "x" ]; };
    assert rejects { jobOptions.iso.artifacts = [ "../secret" ]; };
    assert rejects { jobOptions.iso.runnerProfile = "unknown"; };
    assert rejects { pullRequestPaths = "installer/**"; };
    true;
}
