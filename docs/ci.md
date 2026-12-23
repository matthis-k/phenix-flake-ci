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

- `pullRequests = "quick"` builds the [quick tier](#tiers) for pull requests.
  Defaults to `"full"`.
- `remote = { workers = 4; slotsPerWorker = 2; credentials = "oidc"; }`
  (defaults shown; `credentials = "authkey"` uses `TS_AUTHKEY` instead).
- `untrustedBackend`, used for forks. Defaults to `dag` when `backend` needs
  secrets, otherwise to `backend`.
- `cacheSize`, the largest store kept per branch. Defaults to `4G`.

## Tiers

A repository with slow checks can split them:

| Tier | Builds | Used for |
| --- | --- | --- |
| quick | every check except `deferredChecks`, in one hosted job | pull requests into any branch but `mainBranch` |
| full | every check, on `backend` | everything else |

Turn it on in the declaration and name the slow checks in the check
configuration:

```nix
# ci.github
build.pullRequests = "quick";
promoteMain = true;

# ci/flake-check-config.nix
deferredChecks = [ "integration" ];
```

- A new check is quick until you defer it. Unknown names fail in both tiers.
- Defer a check when it is slow and mostly repeats what quick checks cover.
  Keep a check that often finds real mistakes.
- The quick tier uses no builders, so it does not queue for them, and no
  secrets, so forks take the same path.
- Move the repository's `promote-main.yml` to the same `phenix-flake-ci` commit
  in the change that turns this on. Older revisions accept the pull request's
  gate as evidence, which may now be the quick tier.
- A notice on the run lists what was left out. The full run on `dev` builds it,
  and [promotion](lifecycle.md#release) requires that run.

`promoteMain = true` starts no run for pushes to `mainBranch`. Use it when
`main` moves only through the promotion workflow, which already requires the
full run on the same commit. Manual runs on `main` still work.

## Trust

| Run | Backend | Cache |
| --- | --- | --- |
| Push or manual run on `branches` | `backend` | restores, then saves |
| Pull request, with `pullRequests = "quick"` | one hosted job | restores only |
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
alone, and warns. A builder that joins in time but fails its Nix store check
fails the run. A builder that starts later than that is not needed: it stops at
once, and never fails or delays the gate.

The plan job restores the warm store and counts what is left to build. With
fewer than 24 missing derivations the scheduler builds them itself and starts
no builders.

Otherwise a run occupies `workers` + 1 jobs while it builds. The limit on concurrent
jobs is shared by every repository of the account, so more workers can make CI
slower overall.

## Caches

With the `remote` and `local` backends, every branch whose pushes run CI keeps
one warm Nix store. After saving a new store, a run removes the older stores
of its own branch. Two stores fit in GitHub's 10 GB per repository at the
default `cacheSize`. Saving trims the store to `cacheSize` first; a run roots
what it built, so the trim drops downloads and never a build result. The `dag`
backend also saves a store scoped to the pull
request, so its shard jobs can share the frontier they built.

A pull request restores from its own scope first, then from its base branch,
then from the default branch. A branch made from `dev` therefore starts with
`dev`'s store, and its run only builds what changed.

### Builds outside the checks

A workflow that needs a build for something other than a check, such as a VM
test with screenshots or a benchmark, starts from CI's store with the
`cached-build` action instead of `nix build`:

```yaml
- uses: cachix/install-nix-action@<sha>
- uses: matthis-k/phenix-flake-ci/cached-build@<sha>
  with:
    installables: .#qt-verification
    out-link: result
```

If the checks do not build those outputs, set `name`. Pushes to `dev` then keep
a separate store under that name, which needs `actions: write`. All stores
share GitHub's 10 GB per repository.

A store only helps when the build inputs stay the same. Give each derivation
only the files it compiles, and do not embed the commit in a build that tests
use: either one makes every commit rebuild everything.

## The gate

`gate` passes only when every maintenance job passed and the build path this
run was meant to take passed. Every other build path must have been skipped. A
skipped build never counts as a pass.

Require `gate` in the `dev-policy` ruleset. Changing the backend never
changes the required check.

A run on `branches` is never cancelled once it started, so merges leave a warm
store. GitHub keeps only the newest waiting run, so of several quick merges
only the last may get one.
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
