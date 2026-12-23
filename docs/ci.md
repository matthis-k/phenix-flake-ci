# CI for a Phenix repository

Every repository declares its CI the same way, in one Nix declaration. The
library generates one workflow, `.github/workflows/ci.yml`, with one required
check: `gate`.

The declaration answers three separate questions:

| Question | Where | Example |
| --- | --- | --- |
| What gets built and tested? | the flake's `checks.<system>.*` | a package build, a test suite |
| Which cheap source checks run? | `mkMaintenance` commands | formatting, statix, the pin check |
| How do the checks get built? | `ci.github.build` | remote builders, hosted shards, one job |

Keep them apart:

- Anything that builds or tests is a flake check. `nix flake check` locally
  runs what CI runs. Do not put `nix build` or test runs in workflow YAML or
  in maintenance commands.
- Maintenance commands stay cheap and need no builders.
- The backend changes how checks are built, never which checks run.

## Declare it

```nix
maintenance = phenix-flake-ci.lib.mkMaintenance {
  name = "maintenance";
  commands = { /* source checks: formatting, linters, the pin check */ };
  ci.github = {
    enable = true;
    repository = "matthis-k/phenix-example";
    branches = [ "dev" "main" ];
    libraryRef = phenix-flake-ci.rev;
    build = {
      config = "ci/flake-check-config.nix"; # system, shard count, cache key
      backend = "remote";
    };
  };
};
```

Write the workflow from the declaration and commit it. The maintenance
workflow-sync check fails when the two differ:

```sh
nix eval --raw .#packages.x86_64-linux.phenix-maintenance.phenixMaintenance.ci.github.workflow \
  > .github/workflows/ci.yml
```

`libraryRef` must be the exact commit of the locked `phenix-flake-ci` input,
so the reusable workflows and the library code always match.

## Backends

| `backend` | Runs as | Use when |
| --- | --- | --- |
| `remote` | One Nix scheduler and ephemeral builders joined over Tailscale | Cold builds take more than about 5 minutes |
| `dag` | GitHub-hosted jobs: shared frontier, parallel shards, join | The build parallelises, but there are no builders |
| `local` | One job, one Nix store | Small repositories |

To add a backend, add an entry to `backends` in `lib/render-build-jobs.nix`:
its reusable workflow, whether it needs secrets, and its inputs. Repositories
then select it by name.

Options:

- `remote = { workers = 4; slotsPerWorker = 2; credentials = "oidc"; }`
  (defaults shown; `credentials = "authkey"` uses `TS_AUTHKEY` instead).
- `untrustedBackend`, used for forks. Defaults to `dag` when `backend` needs
  secrets, otherwise to `backend`.
- `cacheSize`, the largest store kept per branch. Defaults to `4G`.

## Trust

| Run | Backend | Cache |
| --- | --- | --- |
| Push or manual run on `branches` | `backend` | restores, then saves |
| Pull request from a branch in this repository | `backend` | restores only |
| Pull request from a fork, or a manual run elsewhere | `untrustedBackend` | restores only |

Only the trusted build job gets `id-token: write`, `actions: write` and the
Tailscale secrets. Forks never receive secrets from GitHub, and the untrusted
job never asks for them.

A pull request from a branch in this repository runs its own code on the
builders. Anyone who can push a branch can do that, so only give write access
to people you would let push to `dev` through a pull request.

The remote builders need `TS_OAUTH_CLIENT_ID` (secret or variable) and a
tailnet set up as in [distributed Nix builders](distributed-nix-builders.md).

Builder jobs queue when the account runs out of concurrent jobs. The
coordinator then builds with the builders that started within five minutes, or
alone, and warns. A builder that joins but fails its Nix store check fails the
run. A builder nobody claimed retires without failing.

## Caches

With the `remote` and `local` backends, pushes to `dev` and `main` each keep
one warm Nix store. After saving a new store, a run removes the older stores
of its own branch. Two stores fit in GitHub's 10 GB per repository at the
default `cacheSize`. The `dag` backend also saves a store scoped to the pull
request, so its shard jobs can share the frontier they built.

A pull request restores from its own scope first, then from its base branch,
then from the default branch. A branch made from `dev` therefore starts with
`dev`'s store, and its run only builds what changed.

## The gate

`gate` passes only when every maintenance job passed and the build path this
run was meant to take passed. The other build path must have been skipped. A
skipped build never counts as a pass.

Require `gate` in the `dev-policy` ruleset. Changing the backend never
changes the required check.

Runs on `branches` are never cancelled, so every merge leaves a warm store.
A newer push to a pull request cancels its older run.

## Runnable test packages

Besides `checks`, a flake may expose executable tests as
`packages.<system>."test.<name>"`. The `remote` backend builds them with the
checks, then runs each in its own read-only job without rebuilding. The gate
requires all of them.

For Rust, `mkCargoTestPackage` compiles a Cargo workspace's test binaries
once, without running them, and exposes them as one `test.*` package:

```nix
packages.${system}."test.cargo-workspace" = phenix-flake-ci.lib.mkCargoTestPackage {
  inherit pkgs;
  src = pkgs.lib.cleanSource ./.;
  lockFile = ./Cargo.lock;
};
```

## Before `ci.github.build`

`mkFlakeCiWorkflows` and `mkFlakeCiWorkflow` write separate build workflows
with their own checks. They still work, but new repositories should use
`ci.github.build`. To migrate:

1. Move build and test work into flake checks.
2. Add `ci.github.build`, regenerate `ci.yml` and delete the old
   `flake-ci-*.yml` and `pin-policy.yml` workflows.
3. Change the repository's required check to `gate`.
