# Branch and pin lifecycle

This is the shared policy for every Phenix repository. A repository's own
`AGENTS.md` adds build commands and local constraints, never other branch rules.

## Rules

| # | Rule | Enforced by |
| --- | --- | --- |
| 1 | `dev` changes only through a PR that is up to date and passes `gate`. | Ruleset on `dev`: PR required, strict required checks, no force push or deletion. |
| 2 | `main` only fast-forwards to a `dev` commit whose own full CI run passed, with the owner's approval, providers before consumers. | [Promotion workflow](#release); `main` rulesets allow no other update. |
| 3 | Phenix pins match the branch. `main` pins only commits on a provider's `main`. `dev` may pin commits on its `dev` or `main`. | Pin check `branch`, on every PR and again at promotion. |
| 4 | Shared external inputs come from `phenix-pins`, including any exceptions. | Pin check `shared`. |
| 5 | A root release ships one version of each Phenix repo, unless an exception is listed with a reason. Pins that differ only in [tooling](#when-to-update-a-pin) agree. | Pin check `consistency` in the root. |

Branch names, rebase timing, commit style and draft PRs are guidance. Use
`feat/`, `fix/`, `chore/`, `docs/` and similar prefixes. Squash topic PRs into
`dev`. Use a merge commit instead when another open PR builds on this one or
pins its commit, as in [`phenix-flake-ci`](#change-phenix-flake-ci): a squash
replaces the commit they depend on. Merge `main` into `dev` with a merge commit,
never a squash.

## How much CI runs

The closer code is to `main`, the more CI it has passed. Keep the feedback on
a PR short and pay for thoroughness once, after the merge.

| Stage | Runs | Blocks |
| --- | --- | --- |
| Draft PR | nothing | |
| PR into `dev` | source checks, pin check, the [quick tier](ci.md#tiers) | the merge |
| Push to `dev` | every check, plus benchmarks and other slow workflows | promotion |
| Promotion to `main` | nothing is rebuilt: the full run on that exact `dev` commit must have passed, and pins must follow the `main` rules | the update of `main` |

A repository whose checks are fast keeps one tier; its PRs run everything.

- **`dev` can break.** A PR may pass the quick tier and fail the full run. Fix
  or revert that before merging anything else. `main` is not affected: a red
  commit cannot be promoted.
- **Check more before merging when the change is risky:** run the CI workflow
  manually on the branch. Manual runs are always full.
- **Merges in quick succession** may skip the full run of a commit in between.
  Promote the newest commit, or re-run the cancelled run.
- **Benchmarks and other slow workflows** start on pushes to `dev`, never on
  PRs. The account's concurrent jobs are shared by every repository, so each
  extra PR job delays the others.

## Provider order

1. `phenix-flake-ci`
2. `phenix-pins`
3. `phenix-plugins`, `phenix-qt-lib`
4. `phenix-ai`, `phenix-de`, `phenix-canvas`
5. `phenix-ai.nvim`, then `phenix-nvim`
6. `phenix-hosts`
7. `phenix` (root)

## When to update a pin

Update a pin when the consumer needs the provider's new behavior, or when a
release selects it. A provider commit that changes only tooling is not a
reason: relocking for it rebuilds every consumer and changes nothing they ship.

Tooling is `.github/`, `.githooks/`, `ci/`, `docs/`, Markdown,
`modules/development.nix`, `flake.lock` and revisions named in `flake.nix`.
`phenix-flake-ci` is tooling as a whole: bump it in the repositories that need
the fix. The lock of `phenix-pins` is its product and does count.

Topic PRs change only the pins they need. The root lock is updated in batches,
after the merges, by one change at a time.

## Update a pin

Land the provider change on `dev` first. Then, in each consumer in provider
order, open one PR that pins the landed commit:

```sh
# Flake input without a revision in its URL: lock the exact dev commit.
nix flake update phenix-pins --override-input phenix-pins github:matthis-k/phenix-pins/<sha>
# Flake input with a revision in its URL: edit the URL in flake.nix, then
nix flake update phenix-qt-lib
```

Also update every other place that names the revision: `rev` in `Cargo.toml`
plus `Cargo.lock`, `GIT_TAG` in CMake, and `uses: …@<sha>` with any
`library_ref` in workflows. After bumping `phenix-flake-ci`, regenerate
generated workflows and hooks from the maintenance declaration and commit them.
In `phenix-hosts`, edit `modules/inputs.nix` and run `nix run .#write-flake`.

## Change `phenix-flake-ci`

Its own CI does not run the workflows it gives to other repositories. Before
merging a change to a workflow, or to code a workflow runs:

1. Open a PR in `phenix-ai` that pins the head of the `phenix-flake-ci` PR.
   The pin check reports that commit as not on `dev` until step 3.
2. Start the CI workflow by hand on that branch. Manual runs are full.
3. When it passes, merge the `phenix-flake-ci` PR with a merge commit, not a
   squash. The tested commit is then on `dev`, so the pin in `phenix-ai` is
   valid as it stands and needs no second relock.

Collect related fixes in one PR. Every landed revision can cost each consumer a
relock and a CI run.

## Release

1. Pick `dev` commits, providers before consumers, root last.
2. For each repository, the owner runs **Promote to main** (Actions tab) with
   the commit. It refuses when the commit is not on `dev`, `main` is not its
   ancestor, a workflow started by its push to `dev` did not pass or is still
   running, or a pin is not on its provider's `main` (rule 3).
3. Promote a consumer only after its providers' `main` contains what it pins.

A consumer's caller workflow:

```yaml
name: Promote to main
on:
  workflow_dispatch:
    inputs:
      commit: { description: dev commit to promote, required: true, type: string }
      dry_run: { description: Verify only, default: false, type: boolean }
permissions:
  contents: read
jobs:
  promote:
    uses: matthis-k/phenix-flake-ci/.github/workflows/promote.yml@<sha>
    with:
      commit: ${{ inputs.commit }}
      library_ref: <same sha>
      dry_run: ${{ inputs.dry_run }}
      # The root adds: pin_policy_checks: branch consistency
    secrets:
      promotion_token: ${{ secrets.PROMOTION_TOKEN }}
```

`PROMOTION_TOKEN` belongs to an account that may update `main` under its
ruleset. The ruleset tool below proposes those rulesets.

## Exceptions

- Independent upstream inputs (rule 4) are listed in `phenix-pins` as
  `lib.independentNixpkgs`, each with a reason in a comment.
- Differences between Phenix revisions (rule 5) are listed in the root's
  `pin-exceptions.json`. Each entry names the consumer, provider, full
  revision, reason and issue link. An entry that no longer matches a pin is
  reported as unused. Remove it then.

## Pin check

`lib.mkPinPolicyCommand` returns a maintenance command. Add it to the existing
declaration:

```nix
commands.check.commands.pin-policy = inputs.phenix-flake-ci.lib.mkPinPolicyCommand {
  owner = "matthis-k";
  repoPattern = "^phenix";
  sharedInput = "phenix-pins";      # null in phenix-pins itself
  independentInputs = inputs.phenix-pins.lib.independentNixpkgs;
  mode = "report";                  # "enforce" once the repository is clean
  # Root only:
  # checks = [ "branch" "shared" "consistency" ];
  # exceptionsFile = "pin-exceptions.json";
  # toolingRepos = [ "phenix-flake-ci" ];
};
```

A repository without an `mkMaintenance` declaration exposes
`lib.mkPinPolicyApp { inherit pkgs; … }` (same arguments plus `pkgs`) as
`apps.<system>.pin-policy` and runs `nix run .#pin-policy` in a workflow job
that sets `GH_TOKEN` and `PHENIX_PIN_BASE`.

The command runs in its own CI job with network access. The base branch comes from the
PR, so a PR into `main` gets the `main` rules. Run it locally with
`nix run .#phenix-maintenance -- check pin-policy --base dev`.

### Fix a finding

| Finding | Fix |
| --- | --- |
| `[rule 3] … is not on dev or main` | The pin names an unmerged or rewritten commit. Pin the commit that landed on the provider's `dev`. |
| `[rule 3] … is not on main` (promotion) | Promote the provider first, or pin a commit already on its `main`. |
| `[rule 3] could not verify` | Network or rate limit. Rerun; set `GH_TOKEN` locally. |
| `[rule 4] … does not come from phenix-pins` | Add the `follows` the message names. If the input must differ, list it as independent in `phenix-pins` with a reason. |
| `[rule 4] … fix it in <repo> first` | The duplicate comes from a sibling. Fix that sibling, then relock it here. |
| `[rule 5] … pins X, but phenix selects Y` | Update the consumer in provider order, select the consumer's revision in the root, or add an exception with an issue. |
| `[rule 5] the lock holds 2 revisions` | Make the nested input follow the root's top-level input. |
| `[rule 5] unused exception` | Delete the entry from `pin-exceptions.json`. |

## Rulesets

`lib/rulesets.py` compares a repository's rulesets with
[`rulesets/lifecycle.json`](../rulesets/lifecycle.json) and prints the
difference. `--apply` makes the change and needs an admin token. The owner
decides when to apply it.

`dev` requires one check, `gate`, in every repository (see [CI](ci.md)).
Apply the ruleset to a repository only after its `ci.yml` produces `gate`.

```sh
python3 lib/rulesets.py --desired rulesets/lifecycle.json --repo matthis-k/phenix-pins
```
