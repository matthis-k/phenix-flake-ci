# Render the build layer of a repository's CI: the jobs that build every flake
# check, plus the lines the gate uses to verify them.
#
# Trusted runs (pushes and manual runs on protected branches, and pull requests
# from branches in this repository) use `backend`. Pull requests from forks
# never receive secrets, so they use `untrustedBackend`.
#
# With `pullRequests = "quick"`, pull requests into any branch but `mainBranch`
# instead build the quick tier in one hosted job: no builders to queue for and
# no secrets, so forks take the same path. Every other run stays full.
#
# To add a backend, add an entry to `backends`: the reusable workflow it calls,
# whether it needs repository secrets, and the inputs it takes.
{
  repository,
  branches,
  mainBranch,
  libraryRef,
  build,
  draftCondition,
}:
let
  inherit (builtins)
    attrNames
    concatStringsSep
    elem
    isAttrs
    isBool
    isInt
    isList
    isString
    match
    toJSON
    ;

  fail = message: throw "phenix-flake-ci: ${message}";
  keysWithin = attrs: allowed: builtins.all (key: elem key allowed) (attrNames attrs);
  expr = value: "\${{ ${value} }}";

  config = build.config or "ci/flake-check-config.nix";
  backend = build.backend or "remote";
  untrustedBackend = build.untrustedBackend or (if backends.${backend}.trusted or false then "dag" else backend);
  remote = build.remote or { };
  workers = remote.workers or 4;
  slotsPerWorker = remote.slotsPerWorker or 2;
  credentials = remote.credentials or "oidc";
  # Two warm stores (dev and main) must fit in GitHub's 10 GB per repository.
  cacheSize = build.cacheSize or "4G";
  pullRequests = build.pullRequests or "full";
  tiered = pullRequests == "quick";

  backends = {
    # One job builds every check in one Nix store. Branch pushes save that
    # store and remove the branch's older ones, so it needs `actions: write`.
    local = {
      workflow = "flake-local-dag.yml";
      trusted = false;
      inputs = [ "cache_max_store_size_linux: ${toJSON cacheSize}" ];
      permissions = [ "actions: write" ];
      secrets = [ ];
    };
    # GitHub-hosted jobs: a shared frontier, parallel shards and a join.
    dag = {
      workflow = "flake-dag-staged.yml";
      trusted = false;
      inputs = [ "cache_max_store_size_linux: ${toJSON cacheSize}" ];
      permissions = [ ];
      secrets = [ ];
    };
    # One coordinator schedules every derivation onto ephemeral builders that
    # share a tailnet. It saves the warm store for its branch and removes that
    # branch's older stores, so it needs `actions: write`.
    remote = {
      workflow = "flake-nix-builders.yml";
      trusted = true;
      inputs = [
        "worker_count: ${toString workers}"
        "slots_per_worker: ${toString slotsPerWorker}"
        "cache_max_store_size_linux: ${toJSON cacheSize}"
      ];
      permissions = [
        "id-token: write"
        "actions: write"
      ];
      secrets =
        if credentials == "oidc" then
          [
            ("TS_OAUTH_CLIENT_ID: " + expr "secrets.TS_OAUTH_CLIENT_ID || vars.TS_OAUTH_CLIENT_ID")
            ("TS_AUDIENCE: " + expr "format('api.tailscale.com/{0}', secrets.TS_OAUTH_CLIENT_ID || vars.TS_OAUTH_CLIENT_ID)")
          ]
        else
          [ ("TS_AUTHKEY: " + expr "secrets.TS_AUTHKEY") ];
    };
  };

  safeRepository = value: isString value && match "[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+" value != null;
  safeBranch = value: isString value && match "[A-Za-z0-9_]+([./-][A-Za-z0-9_]+)*" value != null;
  safePath =
    value:
    isString value
    && match "[A-Za-z0-9_./-]+" value != null
    && !(elem ".." (builtins.filter isString (builtins.split "/" value)))
    && builtins.substring 0 1 value != "/";

  valid =
    if !isAttrs build || !keysWithin build [ "config" "backend" "untrustedBackend" "remote" "cacheSize" "pullRequests" ] then
      fail "build accepts config, backend, untrustedBackend, remote, cacheSize and pullRequests"
    else if !safeRepository repository then
      fail "a build layer requires repository = \"owner/name\""
    else if !isList branches || branches == [ ] || !(builtins.all safeBranch branches) then
      fail "a build layer requires the protected branches it trusts"
    else if !isString libraryRef || match "[0-9a-f]{40}" libraryRef == null then
      fail "a build layer requires libraryRef, the exact phenix-flake-ci commit"
    else if !safePath config then
      fail "build.config must be a repository-relative path"
    else if !(backends ? ${backend}) then
      fail "build.backend must be one of: ${concatStringsSep ", " (attrNames backends)}"
    else if !(backends ? ${untrustedBackend}) then
      fail "build.untrustedBackend must be one of: ${concatStringsSep ", " (attrNames backends)}"
    else if backends.${untrustedBackend}.trusted then
      fail "build.untrustedBackend `${untrustedBackend}` needs secrets that forks never get"
    else if !isAttrs remote || !keysWithin remote [ "workers" "slotsPerWorker" "credentials" ] then
      fail "build.remote accepts workers, slotsPerWorker and credentials"
    else if remote != { } && backend != "remote" then
      fail "build.remote requires backend = \"remote\""
    else if !isInt workers || workers < 1 || workers > 16 then
      fail "build.remote.workers must be between 1 and 16"
    else if !isInt slotsPerWorker || slotsPerWorker < 1 || slotsPerWorker > 32 then
      fail "build.remote.slotsPerWorker must be between 1 and 32"
    else if !(elem credentials [ "oidc" "authkey" ]) then
      fail "build.remote.credentials must be oidc or authkey"
    else if !isString cacheSize || match "[1-9][0-9]*[KMG]" cacheSize == null then
      fail "build.cacheSize must look like 4G"
    else if !(elem pullRequests [ "full" "quick" ]) then
      fail "build.pullRequests must be full or quick"
    else if !safeBranch mainBranch then
      fail "mainBranch must be a branch name"
    else
      true;

  # A run is trusted when it can only run code that already passed review into
  # a protected branch, or code pushed by someone with write access.
  onBranches = concatStringsSep " || " (map (branch: "github.ref == 'refs/heads/${branch}'") branches);
  trusted =
    "github.repository == '${repository}' && ("
    + "((github.event_name == 'push' || github.event_name == 'workflow_dispatch') && (${onBranches}))"
    + " || (github.event_name == 'pull_request' && github.event.pull_request.head.repo.full_name == '${repository}'))";
  ready = "(github.event_name != 'pull_request' || ${draftCondition})";
  quick = "github.event_name == 'pull_request' && github.base_ref != '${mainBranch}'";
  # Full jobs step aside when this run is quick.
  full = if tiered then "${ready} && !(${quick})" else ready;
  split = backend != untrustedBackend;

  renderJob =
    {
      id,
      name,
      condition,
      kind,
      extraInputs ? [ ],
    }:
    let
      spec = backends.${kind};
    in
    [
      "  ${id}:"
      "    if: ${expr condition}"
      "    name: ${toJSON name}"
      "    permissions:"
      "      contents: read"
    ]
    ++ map (line: "      ${line}") spec.permissions
    ++ [
      "    uses: matthis-k/phenix-flake-ci/.github/workflows/${spec.workflow}@${libraryRef}"
      "    with:"
      "      config: ${toJSON config}"
      "      library_ref: ${toJSON libraryRef}"
    ]
    ++ map (line: "      ${line}") (spec.inputs ++ extraInputs)
    ++ (if spec.secrets == [ ] then [ ] else [ "    secrets:" ] ++ map (line: "      ${line}") spec.secrets)
    ++ [ "" ];

  fullJobLines =
    if split then
      renderJob {
        id = "build";
        name = "Build";
        condition = "${full} && (${trusted})";
        kind = backend;
      }
      ++ renderJob {
        id = "build-untrusted";
        name = "Build (untrusted)";
        condition = "${full} && !(${trusted})";
        kind = untrustedBackend;
      }
    else
      renderJob {
        id = "build";
        name = "Build";
        condition = full;
        kind = backend;
      };

  jobLines =
    fullJobLines
    ++ (
      if tiered then
        renderJob {
          id = "build-quick";
          name = "Build (quick)";
          condition = "${ready} && ${quick}";
          kind = "local";
          extraInputs = [ "tier: \"quick\"" ];
        }
      else
        [ ]
    );
  fullJobIds = if split then [ "build" "build-untrusted" ] else [ "build" ];

  # A skipped build never counts as a pass: exactly the path this run was
  # meant to take must succeed, and the other must have been skipped.
  fullGateLines =
    if split then
      [
        ("          if [[ '" + expr "(${trusted}) && 'trusted' || 'untrusted'" + "' == trusted ]]; then")
        ("            [[ '" + expr "needs.build.result" + "' == success && '" + expr "needs.build-untrusted.result" + "' == skipped ]]")
        "          else"
        ("            [[ '" + expr "needs.build-untrusted.result" + "' == success && '" + expr "needs.build.result" + "' == skipped ]]")
        "          fi"
      ]
    else
      [ ("          [[ '" + expr "needs.build.result" + "' == success ]]") ];
  result = id: "'" + expr "needs.${id}.result" + "'";
  gateLines =
    if tiered then
      [
        ("          if [[ '" + expr "${quick} && 'quick' || 'full'" + "' == quick ]]; then")
        ("            [[ ${result "build-quick"} == success ]]")
      ]
      ++ map (id: "            [[ ${result id} == skipped ]]") fullJobIds
      ++ [
        "          else"
        "            [[ ${result "build-quick"} == skipped ]]"
      ]
      ++ map (line: "  ${line}") fullGateLines
      ++ [ "          fi" ]
    else
      fullGateLines;
in
assert valid;
{
  inherit jobLines gateLines;
  jobIds = fullJobIds ++ (if tiered then [ "build-quick" ] else [ ]);
}
