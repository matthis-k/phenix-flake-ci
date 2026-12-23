let
  ciSchemaVersion = 3;
  mkCi = import ./mk-ci.nix;
  mkArchitectureEvidence = import ./mk-architecture-evidence.nix;
  mkArchitectureReport = import ./mk-architecture-report.nix;
  mkPublicApiEvidence = import ./mk-public-api-evidence.nix;
  mkArchitectureDiff = import ./mk-architecture-diff.nix;
  mkFlakeCheckConfig = import ./mk-flake-check-config.nix;
  mkFlakeCiWorkflow = import ./mk-flake-ci-workflow.nix;
  mkFlakeCiWorkflows = import ./mk-flake-ci-workflows.nix;
  mkCargoTestPackage = import ./mk-cargo-test-package.nix;
  mkTest = import ./mk-test.nix;
  testAssert = import ./test-assert.nix;
  mkTestCases = import ./mk-test-cases.nix;
  mkCargoTestPackages = import ./mk-cargo-test-packages.nix;
  rustCheckStrategy = import ./rust-check-strategy.nix;
  renderMaintenance = import ./render-maintenance-with-cache.nix;
  renderGithubWorkflow = import ./render-github-workflow.nix;
  normalizeGitHooks = import ./normalize-git-hooks.nix;
  maintenanceCommandGraph = import ./maintenance-command-graph.nix;
  scopeOutputName = import ./scope-output-name.nix;
  mkMaintenance = import ./mk-maintenance.nix {
    inherit
      ciSchemaVersion
      normalizeGitHooks
      renderMaintenance
      renderGithubWorkflow
      ;
  };
  mkMaintenancePackage = import ./mk-maintenance-package.nix;
  mkPinPolicyCommand = import ./mk-pin-policy-command.nix;
  mkPinPolicyApp = import ./mk-pin-policy-app.nix;

  mkMaintenanceOutputs =
    {
      maintenance,
      systems,
      pkgsFor,
      outputName ? "phenix-maintenance",
    }:
    let
      graph = maintenanceCommandGraph { inherit maintenance; };
      scopePaths = graph.commandPaths;

      materialized =
        system:
        let
          root = mkMaintenancePackage {
            pkgs = pkgsFor system;
            inherit maintenance outputName;
          };
          scoped = builtins.map (
            path: {
              inherit path;
              value = mkMaintenancePackage {
                pkgs = pkgsFor system;
                inherit maintenance outputName;
                commandPath = path;
              };
            }
          ) scopePaths;
        in
        { inherit root scoped; };

      perSystem =
        {
          selector,
          includeGitHooks ? false,
        }:
        builtins.listToAttrs (
          builtins.map (
            system:
            let
              value = materialized system;
              scopedOutputs = builtins.listToAttrs (
                builtins.map (entry: {
                  name = scopeOutputName {
                    inherit outputName;
                    path = entry.path;
                  };
                  value = selector entry.value;
                }) value.scoped
              );
              hookOutputs =
                if includeGitHooks && value.root.gitHooksPackage != null then
                  {
                    "${outputName}-git-hooks" = value.root.gitHooksPackage;
                  }
                else
                  { };
            in
            {
              name = system;
              value = {
                ${outputName} = selector value.root;
              }
              // scopedOutputs
              // hookOutputs;
            }
          ) systems
        );
    in
    {
      packages = perSystem {
        selector = value: value.package;
        includeGitHooks = true;
      };
      apps = perSystem {
        selector = value: value.app;
      };
    };
in
{
  version = "0.16.0";
  tests = (import ./tests.nix) // (import ./test-api-tests.nix) // (import ./nix-cache-tests.nix) // (import ./github-runner-tests.nix) // (import ./flake-ci-workflow-tests.nix) // (import ./flake-ci-workflows-tests.nix) // (import ./pin-policy-tests.nix) // (import ./repository-ci-tests.nix);
  inherit
    ciSchemaVersion
    maintenanceCommandGraph
    mkCi
    mkArchitectureEvidence
    mkArchitectureReport
    mkPublicApiEvidence
    mkArchitectureDiff
    mkTest
    testAssert
    mkTestCases
    mkFlakeCheckConfig
    mkFlakeCiWorkflow
    mkFlakeCiWorkflows
    mkCargoTestPackage
    mkCargoTestPackages
    rustCheckStrategy
    mkMaintenance
    mkMaintenanceOutputs
    mkMaintenancePackage
    mkPinPolicyCommand
    mkPinPolicyApp
    renderGithubWorkflow
    renderMaintenance
    scopeOutputName
    ;
}
