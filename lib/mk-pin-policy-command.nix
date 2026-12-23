# Build a maintenance command that checks pins against the lifecycle rules.
# Put the result in an mkMaintenance command tree, for example
#   commands.check.commands.pin-policy = lib.mkPinPolicyCommand { ... };
# See docs/lifecycle.md for the rules and lib/pin-policy.py for the checks.
{
  # GitHub owner of the sibling repositories.
  owner,
  # Regular expression selecting sibling repositories by name.
  repoPattern ? ".*",
  # Base branch -> provider branches a pinned sibling commit may be on.
  branches ? {
    main = [ "main" ];
    dev = [
      "dev"
      "main"
    ];
  },
  # Rules for base branches not listed in `branches`, such as stacked topics.
  defaultBase ? "dev",
  # Any of "branch" (rule 3), "shared" (rule 4), "consistency" (rule 5).
  checks ? [
    "branch"
    "shared"
  ],
  # "report" prints findings and succeeds; "enforce" fails on findings.
  mode ? "report",
  # Lock input that provides shared external inputs, or null to skip rule 4.
  sharedInput ? null,
  # Inputs whose own dependency graph may differ from the shared one.
  independentInputs ? [ ],
  # Repository-relative JSON file listing rule 5 exceptions.
  exceptionsFile ? null,
  # Siblings that only build and check others and never ship in a product.
  # Rule 5 ignores which revision of these a repository pins.
  toolingRepos ? [ ],
  # Also check revisions in `uses:` lines of .github/workflows.
  scanWorkflows ? true,
  description ? "Pins follow the lifecycle rules",
  # Merged into the command's CI metadata.
  ci ? { },
}:
let
  fail = reason: throw "phenix-flake-ci.mkPinPolicyCommand: ${reason}";
  known = [
    "branch"
    "shared"
    "consistency"
  ];
  valid =
    if !builtins.isString owner || owner == "" then
      fail "owner must be a non-empty string"
    else if !builtins.isList checks || !(builtins.all (c: builtins.elem c known) checks) then
      fail "checks must be a list of: ${builtins.concatStringsSep ", " known}"
    else if !(builtins.elem mode [
      "report"
      "enforce"
    ]) then
      fail "mode must be \"report\" or \"enforce\""
    else if !(builtins.hasAttr defaultBase branches) then
      fail "defaultBase `${defaultBase}` has no entry in branches"
    else if builtins.elem "shared" checks && sharedInput == null then
      fail "the shared check needs sharedInput"
    else
      true;
  config = builtins.toFile "pin-policy.json" (
    builtins.toJSON {
      inherit
        owner
        repoPattern
        branches
        defaultBase
        checks
        mode
        sharedInput
        independentInputs
        exceptionsFile
        toolingRepos
        scanWorkflows
        ;
    }
  );
in
assert valid;
{
  inherit description;
  ci = {
    enable = true;
    stage = "pin-policy";
    name = "Pin policy";
    stepName = "Pin policy";
    timeoutMinutes = 15;
    env = {
      GH_TOKEN = "\${{ github.token }}";
      PHENIX_PIN_BASE = "\${{ github.base_ref || github.ref_name }}";
    };
  }
  // ci;
  runtimeInputs = pkgs: [
    pkgs.git
    pkgs.nix
    pkgs.python3
  ];
  exec = ''
    cd "$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
    python3 -B ${./pin-policy.py} --config ${config} "$@"
  '';
}
