# Pure Nix checks for the build layer of a generated repository workflow:
# trust split, backends, cache authority and the single gate.
let
  sha = "0123456789abcdef0123456789abcdef01234567";
  repository = "example/repo";
  job = {
    id = "source";
    name = "Source";
    runner = "ubuntu-latest";
    timeout = 10;
    needs = [ ];
    env = { };
    commands = [
      {
        id = "check/format";
        path = [ "check" "format" ];
        name = "Format";
      }
    ];
  };
  render =
    args:
    import ./render-github-workflow.nix (
      {
        jobs = [ job ];
        clean = false;
      }
      // args
    );
  withBuild =
    build:
    render {
      inherit build repository;
      branches = [ "dev" "main" ];
      libraryRef = sha;
      gateName = "gate";
    };
  flat = builtins.replaceStrings [ "\n" ] [ " " ];
  has = pattern: text: builtins.match ".*${pattern}.*" (flat text) != null;
  count = needle: text: builtins.length (builtins.split needle text) / 2;
  invalid = value: !(builtins.tryEval (builtins.deepSeq value true)).success;

  legacy = render { };
  remote = withBuild { backend = "remote"; };
  local = withBuild { backend = "local"; };
  tiered = withBuild { backend = "remote"; pullRequests = "quick"; };
  tieredLocal = withBuild { backend = "local"; pullRequests = "quick"; };
  promoted = args: render ({
    build = { };
    inherit repository;
    branches = [ "dev" "main" ];
    libraryRef = sha;
    promoteMain = true;
  } // args);
  quickRun = "github.event_name == 'pull_request' && github.base_ref != 'main'";
  # The part of the workflow from a job's header to the next job.
  section = id: text: builtins.head (builtins.split "\n  [a-z-]+:\n" (builtins.elemAt (builtins.split "\n  ${id}:\n" text) 2));
in
{
  withoutBuildLayerKeepsMaintenanceGate =
    assert has "name: \"Maintenance checks\"" legacy;
    assert has "branches:       - \"main\"   workflow_dispatch" legacy;
    assert !(has "uses: matthis-k/phenix-flake-ci" legacy);
    assert has "cancel-in-progress: true" legacy;
    true;

  remoteBuildsTrustedRunsAndHostedBuildsForks =
    assert has "flake-nix-builders.yml@${sha}" (section "build" remote);
    assert has "flake-dag-staged.yml@${sha}" (section "build-untrusted" remote);
    assert has "github.event.pull_request.head.repo.full_name == '${repository}'" (section "build" remote);
    assert has "!\\(github.repository == '${repository}'" (section "build-untrusted" remote);
    assert has "github.ref == 'refs/heads/dev' \\|\\| github.ref == 'refs/heads/main'" remote;
    true;

  onlyTrustedJobGetsCredentialsAndCacheAuthority =
    assert has "id-token: write" (section "build" remote);
    assert has "actions: write" (section "build" remote);
    assert has "TS_OAUTH_CLIENT_ID" (section "build" remote);
    assert !(has "id-token" (section "build-untrusted" remote));
    assert !(has "actions: write" (section "build-untrusted" remote));
    assert !(has "secrets" (section "build-untrusted" remote));
    assert count "id-token: write" remote == 1;
    true;

  gateRequiresTheSelectedPathAndRejectsSkips =
    assert has "name: \"gate\"" remote;
    assert has "- build       - build-untrusted" remote;
    assert has "needs.build.result }}' == success && '.\\{\\{ needs.build-untrusted.result }}' == skipped" remote;
    assert has "needs.build-untrusted.result }}' == success && '.\\{\\{ needs.build.result }}' == skipped" remote;
    assert has "needs.source.result }}' == success" remote;
    true;

  branchRunsAreNeverCancelled =
    assert has "branches:       - \"dev\"       - \"main\"" remote;
    assert has "cancel-in-progress: .\\{\\{ github.event_name == 'pull_request' }}" remote;
    true;

  quickPullRequestsUseOneHostedJobWithoutSecrets =
    assert has "flake-local-dag.yml@${sha}" (section "build-quick" tiered);
    assert has "tier: \"quick\"" (section "build-quick" tiered);
    assert has "&& ${quickRun} }}" (section "build-quick" tiered);
    assert !(has "id-token" (section "build-quick" tiered));
    assert !(has "secrets" (section "build-quick" tiered));
    assert has "&& !\\(${quickRun}\\) &&" (section "build" tiered);
    assert has "&& !\\(${quickRun}\\) &&" (section "build-untrusted" tiered);
    assert !(has "tier:" (section "build" tiered));
    assert !(has "build-quick" remote);
    true;

  gateTellsQuickAndFullRunsApart =
    assert has "\\{\\{ ${quickRun} && 'quick' \\|\\| 'full' }}' == quick" tiered;
    assert has "needs.build-quick.result }}' == success ]]             \\[\\[ '.\\{\\{ needs.build.result }}' == skipped ]]             \\[\\[ '.\\{\\{ needs.build-untrusted.result }}' == skipped" tiered;
    assert has "else             \\[\\[ '.\\{\\{ needs.build-quick.result }}' == skipped" tiered;
    assert has "- build       - build-quick" tieredLocal;
    true;

  promotedMainStartsNoRunButStaysTrusted =
    assert has "branches:       - \"dev\"   workflow_dispatch" (promoted { });
    assert has "github.ref == 'refs/heads/main'" (promoted { });
    assert invalid (promoted { branches = [ "main" ]; });
    assert invalid (render { promoteMain = true; });
    true;

  localBackendIsOneJobForEveryRun =
    assert has "flake-local-dag.yml@${sha}" local;
    assert !(has "build-untrusted" local);
    assert !(has "id-token" local);
    assert has "needs.build.result }}' == success" local;
    true;

  twoWarmStoresFitByDefault =
    assert has "cache_max_store_size_linux: \"4G\"" remote;
    assert has "cache_max_store_size_linux: \"8G\"" (withBuild { backend = "remote"; cacheSize = "8G"; });
    true;

  remoteOptionsAreRendered =
    assert has "worker_count: 6       slots_per_worker: 3" (withBuild {
      backend = "remote";
      remote = {
        workers = 6;
        slotsPerWorker = 3;
      };
    });
    assert has "TS_AUTHKEY: .\\{\\{ secrets.TS_AUTHKEY }}" (withBuild {
      backend = "remote";
      remote.credentials = "authkey";
    });
    true;

  invalidBuildLayersAreRejected =
    assert invalid (withBuild { backend = "remote"; untrustedBackend = "remote"; });
    assert invalid (withBuild { backend = "nope"; });
    assert invalid (withBuild { backend = "dag"; remote.workers = 2; });
    assert invalid (withBuild { backend = "remote"; remote.workers = 0; });
    assert invalid (withBuild { backend = "remote"; cacheSize = "lots"; });
    assert invalid (withBuild { backend = "remote"; extra = true; });
    assert invalid (withBuild { config = "../outside.nix"; });
    assert invalid (withBuild { pullRequests = "fast"; });
    assert invalid (render { build = { }; libraryRef = sha; branches = [ "dev" ]; });
    assert invalid (render { build = { }; inherit repository; branches = [ "dev" ]; });
    true;
}
