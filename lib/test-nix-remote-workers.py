#!/usr/bin/env python3
"""Offline contract checks for ephemeral remote-builder naming and scheduling."""
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

source = Path(__file__).with_name("nix-remote-workers.py")
spec = importlib.util.spec_from_file_location("remote_workers", source)
remote = importlib.util.module_from_spec(spec)
spec.loader.exec_module(remote)


class RemoteBuildersTest(unittest.TestCase):
    def test_build_children_share_remote_config_and_preserve_arguments(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            machines = root / "machines"
            machines.write_text("verified-worker\n")
            # Execute real children, recording their environment and argv rather
            # than only asserting the parent's subprocess.run keyword arguments.
            recorder = root / "dag.py"
            recorder.write_text(
                "import json, os, sys\n"
                "with open(os.environ['CHILD_RECORD'], 'a') as f:\n"
                "    f.write(json.dumps([sys.argv, os.environ['NIX_CONFIG']]) + '\\n')\n")
            packages = root / "flake-test-packages.py"
            packages.write_text(recorder.read_text())
            record = root / "children.jsonl"
            args = [sys.executable, str(source), "build", "--machines", str(machines),
                    "--dag", str(recorder), "--plan", "checks.json", "--graph", "graph.json",
                    "--evidence", "evidence.json", "--timing", str(root / "timing.json"),
                    "--test-packages", "tests.json", "--test-root", "roots"]
            # Copy the actual coordinator beside the recording package helper.
            coordinator = root / source.name
            coordinator.write_text(source.read_text())
            args[1] = str(coordinator)
            env = {**os.environ, "NIX_CONFIG": "experimental-features = nix-command flakes",
                   "CHILD_RECORD": str(record)}
            subprocess.run(args, env=env, check=True)
            children = [json.loads(line) for line in record.read_text().splitlines()]
            self.assertEqual([child[0] for child in children], [
                [str(recorder), "build", "--plan", "checks.json", "--graph", "graph.json",
                 "--output", "evidence.json"],
                [str(packages), "build", "--plan", "tests.json", "--root", "roots"],
            ])
            expected = (env["NIX_CONFIG"] + f"\nbuilders = @{machines}\nmax-jobs = 0\n"
                        "builders-use-substitutes = true\n")
            self.assertEqual([child[1] for child in children], [expected, expected])
            self.assertEqual(json.loads((root / "timing.json").read_text())["workerCount"], 1)
            packages.write_text("raise SystemExit(7)\n")
            result = subprocess.run(args, env=env, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("exit status 7", result.stderr)
            self.assertEqual(json.loads((root / "timing.json").read_text())["mode"],
                             "remote-nix-ssh-ng")

    def test_exact_pool_names_are_disjoint(self):
        names = {remote.worker_name(38350788475, 1, count, i)
                 for count in (2, 4, 8) for i in range(1, count + 1)}
        self.assertEqual(len(names), 14)
        self.assertEqual(remote.worker_name(123, 2, 2, 1), "fc-123-2-n2-w1")
        with self.assertRaises(ValueError):
            remote.worker_name(123, 1, 4, 5)
        with self.assertRaises(ValueError):
            remote.positive(0)
        with self.assertRaises(ValueError):
            remote.positive(17)

    def test_peers_only_accept_ipv4_tailnet_nodes(self):
        status = {"Peer": {"a": {"HostName": "fc-123-1-n2-w1",
                                 "TailscaleIPs": ["fd7a:115c:a1e0::1", "100.77.3.8"]},
                           "b": {"HostName": "evil", "TailscaleIPs": ["8.8.8.8"]},
                           "c": {"HostName": "other", "TailscaleIPs": []}}}
        self.assertEqual(remote.peers(status), {"fc-123-1-n2-w1": "100.77.3.8"})

    def test_peer_ip_validation_rejects_non_tailnet_or_malformed_addresses(self):
        name = remote.worker_name(34, 1, 1, 1)
        for bad in (None, 5, "100.1.2.3", "100.128.0.1",
                    "100.999.2.3", "100.64.01.2",
                    "8.8.8.8", "fd7a:115c:a1e0::1"):
            with self.subTest(bad=bad):
                self.assertEqual(remote.peers({"Peer": {"a": {
                    "HostName": name, "TailscaleIPs": [bad]}}}), {})
        self.assertEqual(remote.peers({"Peer": {"a": {
            "HostName": name, "TailscaleIPs": [None, "8.8.8.8", "100.127.255.255"]
        }}}), {name: "100.127.255.255"})

    def test_tailnet_peer_table_can_be_null_while_initializing(self):
        self.assertEqual(remote.peers({"Peer": None}), {})
        self.assertEqual(remote.peers({"Peer": []}), {})
        self.assertEqual(remote.peers({}), {})
        self.assertEqual(remote.peers(None), {})

    def test_discovery_waits_for_peer_snapshot_after_successful_tailnet_up(self):
        with tempfile.TemporaryDirectory() as directory:
            args = type("Args", (), {
                "count": 1, "system": "x86_64-linux", "slots": 2,
                "run_id": 122, "attempt": 1, "timeout": 10,
                "machines": str(Path(directory, "machines")),
                "hosts": str(Path(directory, "hosts.json")),
            })()
            expected = remote.worker_name(122, 1, 1, 1)
            replies = iter([
                {"Peer": None},
                {"Peer": {"only": {
                    "HostName": expected, "TailscaleIPs": ["100.66.1.2"],
                }}},
            ])

            def invoke(*cmd, **kwargs):
                if cmd[:2] == ("tailscale", "status"):
                    return type("Reply", (), {"stdout": json.dumps(next(replies))})()
                if cmd[:2] == ("sudo", "ssh"):
                    self.assertEqual(cmd[-2:], ("touch", remote.STARTED))
                else:
                    self.assertEqual(cmd[:3], ("sudo", remote.LOCAL_NIX, "store"))
                return type("Reply", (), {"stdout": ""})()

            with mock.patch.object(remote, "invoke", side_effect=invoke), \
                 mock.patch.object(remote, "ssh_config"), \
                 mock.patch.object(remote.time, "sleep") as sleep:
                remote.discover(args)
            sleep.assert_called_once_with(4)
            self.assertIn("ssh-ng://runner@100.66.1.2", Path(args.machines).read_text())
            self.assertEqual(json.loads(Path(args.hosts).read_text()), {expected: "100.66.1.2"})

    def test_discovery_retries_transient_tailnet_status_failures(self):
        with tempfile.TemporaryDirectory() as directory:
            args = type("Args", (), {
                "count": 1, "system": "x86_64-linux", "slots": 2,
                "run_id": 333, "attempt": 1, "timeout": 20,
                "machines": str(Path(directory, "machines")),
                "hosts": str(Path(directory, "hosts.json")),
            })()
            name = remote.worker_name(333, 1, 1, 1)
            replies = iter([
                subprocess.CalledProcessError(1, ["tailscale", "status", "--json"]),
                subprocess.TimeoutExpired(["tailscale", "status", "--json"], 15),
                "{not json",
                json.dumps({"Peer": {"a": {
                    "HostName": name, "TailscaleIPs": ["100.90.1.7"]}}}),
            ])

            def invoke(*cmd, **kwargs):
                if cmd[:2] == ("tailscale", "status"):
                    value = next(replies)
                    if isinstance(value, Exception):
                        raise value
                    return type("Reply", (), {"stdout": value})()
                if cmd[:2] == ("sudo", "ssh"):
                    self.assertEqual(cmd[-2:], ("touch", remote.STARTED))
                else:
                    self.assertEqual(cmd[:3], ("sudo", remote.LOCAL_NIX, "store"))
                return type("Reply", (), {"stdout": ""})()

            with mock.patch.object(remote, "invoke", side_effect=invoke), \
                 mock.patch.object(remote, "ssh_config"), \
                 mock.patch.object(remote.time, "sleep") as sleep:
                remote.discover(args)
            self.assertEqual(sleep.call_count, 3)
            self.assertEqual(json.loads(Path(args.hosts).read_text()),
                             {name: "100.90.1.7"})
            self.assertIn("ssh-ng://runner@100.90.1.7",
                          Path(args.machines).read_text())

    def test_persistent_tailnet_status_failure_respects_discovery_deadline(self):
        with tempfile.TemporaryDirectory() as directory:
            args = type("Args", (), {
                "count": 1, "system": "x86_64-linux", "slots": 2,
                "run_id": 333, "attempt": 1, "timeout": 1,
                "machines": str(Path(directory, "machines")),
                "hosts": str(Path(directory, "hosts.json")),
            })()
            command = ["tailscale", "status", "--json"]
            with mock.patch.object(
                    remote, "invoke",
                    side_effect=subprocess.CalledProcessError(1, command)), \
                 mock.patch.object(remote.time, "monotonic",
                                   side_effect=[0, 0, 2]), \
                 mock.patch.object(remote.time, "sleep") as sleep, \
                 redirect_stdout(io.StringIO()) as output:
                with self.assertRaisesRegex(RuntimeError, "0 of 1 authenticated"):
                    remote.discover(args)
            sleep.assert_called_once_with(4)
            self.assertEqual(output.getvalue().count(
                "Tailscale peer inventory not ready"), 1)
            self.assertFalse(Path(args.machines).exists())

    def test_cleanup_releases_workers_after_missing_discovery_file(self):
        with tempfile.TemporaryDirectory() as directory:
            names = [remote.worker_name(234, 1, 2, i) for i in (1, 2)]
            args = type("Args", (), {
                "hosts": str(Path(directory, "missing-hosts.json")),
                "run_id": 234, "attempt": 1, "count": 2, "timeout": 8,
            })()
            responses = iter([
                {"Peer": None},
                {"Peer": {
                    "a": {"HostName": names[0], "TailscaleIPs": ["100.64.1.1"]},
                    "b": {"HostName": names[1], "TailscaleIPs": ["100.64.1.2"]},
                    "unrelated": {"HostName": "other", "TailscaleIPs": ["100.64.1.3"]},
                }},
            ])
            released = []

            def invoke(*cmd, **kwargs):
                if cmd[:2] == ("tailscale", "status"):
                    return type("Reply", (), {"stdout": json.dumps(next(responses))})()
                self.assertEqual(cmd[:2], ("sudo", "ssh"))
                released.append(cmd[2])
                return type("Reply", (), {"stdout": ""})()

            with mock.patch.object(remote, "invoke", side_effect=invoke), \
                 mock.patch.object(remote.time, "sleep") as sleep:
                remote.stop(args)
            sleep.assert_called_once_with(3)
            self.assertEqual(released, ["runner@100.64.1.1", "runner@100.64.1.2"])

    def release(self, claimed, unreachable):
        """Run stop() with two builders on the tailnet; return the SSH targets."""
        names = [remote.worker_name(234, 1, 2, i) for i in (1, 2)]
        ips = dict(zip(names, ("100.64.1.1", "100.64.1.2")))
        attempts = []

        def invoke(*cmd, **kwargs):
            if cmd[:2] == ("tailscale", "status"):
                return type("Reply", (), {"stdout": json.dumps({"Peer": {
                    n: {"HostName": n, "TailscaleIPs": [ip]} for n, ip in ips.items()}})})()
            attempts.append(cmd[2])
            if ips[names[unreachable - 1]] in cmd[2]:
                raise subprocess.CalledProcessError(255, cmd)
            return type("Reply", (), {"stdout": ""})()

        with tempfile.TemporaryDirectory() as directory:
            hosts = Path(directory, "hosts.json")
            hosts.write_text(json.dumps({names[i - 1]: ips[names[i - 1]] for i in claimed}))
            args = type("Args", (), {"hosts": str(hosts), "run_id": 234, "attempt": 1,
                                     "count": 2, "timeout": 8})()
            with mock.patch.object(remote, "invoke", side_effect=invoke), \
                 mock.patch.object(remote.time, "sleep"):
                try:
                    remote.stop(args)
                except RuntimeError as error:
                    return attempts, str(error)
        return attempts, None

    def test_unreachable_late_builder_does_not_fail_a_verified_build(self):
        attempts, error = self.release(claimed=[1], unreachable=2)
        self.assertIsNone(error)
        self.assertEqual(attempts, ["runner@100.64.1.1", "runner@100.64.1.2"])

    def test_unreachable_claimed_builder_is_retried_then_fails(self):
        attempts, error = self.release(claimed=[1, 2], unreachable=2)
        self.assertIn("ssh_failures=1", error)
        self.assertEqual(attempts.count("runner@100.64.1.2"), 3)

    def test_late_builder_skips_every_step_after_the_pool_check(self):
        text = (source.parents[1] / ".github/workflows/flake-nix-builders.yml").read_text()
        worker = text.split("  worker:\n", 1)[1].split("  coordinator:\n", 1)[0]
        check, rest = worker.split("        id: pool\n", 1)
        self.assertNotIn("uses:", check)
        steps = rest.split("\n      - ")[1:]
        self.assertEqual(len(steps), 5)
        for step in steps:
            self.assertIn("if: steps.pool.outputs.closed != 'true'", step)
        # The check reads names this workflow defines elsewhere.
        self.assertIn("name: Nix DAG scheduler / ${{ inputs.worker_count }} builders", text)
        self.assertIn("      - name: Discover authenticated ssh-ng workers", text)

    def test_unclaimed_worker_retires_without_waiting_full_build_timeout(self):
        args = type("Args", (), {
            "timeout": 1800, "startup_timeout": 1,
        })()
        with mock.patch.object(remote.Path, "is_file", return_value=False), \
             mock.patch.object(remote.time, "monotonic",
                               side_effect=[0, 0, 0, 2]), \
             mock.patch.object(remote.time, "sleep"):
            remote.hold(args)  # returns: an unclaimed builder is not a failure

    def test_claimed_worker_still_fails_when_never_released(self):
        args = type("Args", (), {
            "timeout": 2, "startup_timeout": 1,
        })()
        with mock.patch.object(remote.Path, "is_file",
                               side_effect=[False, True, False, True]), \
             mock.patch.object(remote.time, "monotonic",
                               side_effect=[0, 0, 0, 1, 3]), \
             mock.patch.object(remote.time, "sleep"):
            with self.assertRaisesRegex(RuntimeError, "did not release"):
                remote.hold(args)

    def test_scheduler_builds_alone_when_no_builders_are_requested(self):
        text = (source.parents[1] / ".github/workflows/flake-nix-builders.yml").read_text()
        off = "if: needs.plan.outputs.builders == '0'"
        on = "needs.plan.outputs.builders != '0'"
        self.assertEqual(text.count(off), 1)
        # Builder jobs, joining the tailnet, discovery and release.
        self.assertEqual(text.count(on), 4)
        gate = text.split("  acceptance:\n", 1)[1]
        self.assertIn('if [ "$BUILDERS" = 0 ]; then\n            test "$WORKERS" = skipped', gate)

    def test_discovery_checks_actual_nix_store_protocol_and_emits_machine_list(self):
        with tempfile.TemporaryDirectory() as directory:
            machines = Path(directory, "machines")
            hosts = Path(directory, "hosts.json")
            args = type("Args", (), {"count": 2, "system": "x86_64-linux", "slots": 3,
                                     "run_id": 22, "attempt": 1, "timeout": 4,
                                     "machines": str(machines), "hosts": str(hosts)})()
            status = {"Peer": {str(i): {"HostName": remote.worker_name(22, 1, 2, i),
                                        "TailscaleIPs": [f"100.64.0.{i}"]}
                               for i in (1, 2)}}
            with mock.patch.object(remote, "invoke", return_value=type(
                    "Result", (), {"stdout": json.dumps(status)})()) as runner, \
                 mock.patch.object(remote, "ssh_config") as sshconf:
                remote.discover(args)
            self.assertEqual(runner.call_count, 5)
            ping = [call for call in runner.call_args_list if
                    call.args[:3] == ("sudo", remote.LOCAL_NIX, "store")]
            claims = [call for call in runner.call_args_list if
                      call.args[:2] == ("sudo", "ssh")]
            self.assertEqual(len(ping), 2)
            self.assertEqual(len(claims), 2)
            for call in ping:
                self.assertIn("remote-program=", call.args[5])
            for call in claims:
                self.assertEqual(call.args[-2:], ("touch", remote.STARTED))
            sshconf.assert_called_once()
            lines = machines.read_text().splitlines()
            self.assertEqual(lines, [
                "ssh-ng://runner@100.64.0.1?remote-program=/nix/var/nix/profiles/default/bin/nix-daemon x86_64-linux - 3 1 - -",
                "ssh-ng://runner@100.64.0.2?remote-program=/nix/var/nix/profiles/default/bin/nix-daemon x86_64-linux - 3 1 - -",
            ])
            self.assertEqual(len(json.loads(hosts.read_text())), 2)

    def test_missing_builders_leave_an_empty_machine_list(self):
        with tempfile.TemporaryDirectory() as directory:
            args = type("Args", (), {"count": 2, "system": "x86_64-linux", "slots": 2,
                                     "run_id": 22, "attempt": 1, "timeout": 1,
                                     "machines": str(Path(directory, "machines")),
                                     "hosts": str(Path(directory, "hosts"))})()
            with mock.patch.object(remote, "invoke", return_value=type(
                    "Result", (), {"stdout": '{"Peer":{}}'})()), \
                 mock.patch.object(remote.time, "sleep"):
                remote.discover(args)
            self.assertEqual(Path(args.machines).read_text(), "")
            self.assertEqual(json.loads(Path(args.hosts).read_text()), {})

    def test_partial_discovery_lists_only_proven_builders(self):
        with tempfile.TemporaryDirectory() as directory:
            args = type("Args", (), {"count": 2, "system": "x86_64-linux", "slots": 2,
                                     "run_id": 22, "attempt": 1, "timeout": 1,
                                     "machines": str(Path(directory, "machines")),
                                     "hosts": str(Path(directory, "hosts"))})()
            # Only builder 1 joined the tailnet; an unrelated peer is ignored.
            status = {"Peer": {
                "1": {"HostName": remote.worker_name(22, 1, 2, 1),
                      "TailscaleIPs": ["100.64.0.1"]},
                "x": {"HostName": "unrelated", "TailscaleIPs": ["100.64.0.9"]},
            }}
            with mock.patch.object(remote, "invoke", return_value=type(
                    "Result", (), {"stdout": json.dumps(status)})()), \
                 mock.patch.object(remote, "ssh_config"), \
                 mock.patch.object(remote.time, "sleep"):
                remote.discover(args)
            lines = Path(args.machines).read_text().splitlines()
            self.assertEqual(len(lines), 1)
            self.assertIn("runner@100.64.0.1", lines[0])
            self.assertEqual(json.loads(Path(args.hosts).read_text()),
                             {remote.worker_name(22, 1, 2, 1): "100.64.0.1"})

    def test_build_without_builders_runs_locally(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            machines = root / "machines"
            machines.write_text("")
            recorder = root / "dag.py"
            recorder.write_text(
                "import os\n"
                "open(os.environ['CHILD_RECORD'], 'w').write(os.environ['NIX_CONFIG'])\n")
            record = root / "config"
            coordinator = root / source.name
            coordinator.write_text(source.read_text())
            subprocess.run([sys.executable, str(coordinator), "build", "--machines", str(machines),
                            "--dag", str(recorder), "--plan", "p", "--graph", "g",
                            "--evidence", "e", "--timing", str(root / "timing.json")],
                           env={**os.environ, "NIX_CONFIG": "", "CHILD_RECORD": str(record)},
                           check=True)
            config = record.read_text()
            self.assertIn("max-jobs = auto", config)
            self.assertNotIn("builders =", config)
            self.assertEqual(json.loads((root / "timing.json").read_text())["workerCount"], 0)


    def test_discovery_exposes_ssh_ng_error_without_repeated_spam(self):
        with tempfile.TemporaryDirectory() as directory:
            args = type("Args", (), {"count": 1, "system": "x86_64-linux",
                                     "slots": 2, "run_id": 22, "attempt": 1,
                                     "timeout": 1,
                                     "machines": str(Path(directory, "machines")),
                                     "hosts": str(Path(directory, "hosts"))})()
            status = {"Peer": {"1": {"HostName": remote.worker_name(22, 1, 1, 1),
                                     "TailscaleIPs": ["100.64.0.1"]}}}

            def fake_invoke(*command, **kwargs):
                if command[:2] == ("tailscale", "status"):
                    return type("Result", (), {"stdout": json.dumps(status)})()
                raise subprocess.CalledProcessError(1, command, stderr="remote Nix store denied")

            with mock.patch.object(remote, "invoke", side_effect=fake_invoke), \
                 mock.patch.object(remote, "ssh_config"), \
                 mock.patch.object(remote.time, "monotonic", side_effect=[0, 0, 2]), \
                 mock.patch.object(remote.time, "sleep"), \
                 redirect_stdout(io.StringIO()) as output:
                with self.assertRaises(RuntimeError):
                    remote.discover(args)
            self.assertEqual(output.getvalue().count("remote Nix store denied"), 1)
            self.assertFalse(Path(args.machines).exists())

    def test_reusable_workflow_uses_distinct_artifacts_for_each_pool_size(self):
        # Reusable calls run in the *same* GitHub workflow run. artifact v4
        # refuses duplicate names, including across sequential 2/4/8 calls.
        workflow = (Path(__file__).parent.parent / ".github/workflows/flake-nix-builders.yml").read_text()
        self.assertEqual(
            workflow.count("name: remote-nix-plan-${{ inputs.worker_count }}"), 4
        )
        self.assertEqual(
            workflow.count("name: remote-nix-evidence-${{ inputs.worker_count }}"), 2
        )
        self.assertNotIn("name: remote-nix-plan\n", workflow)
        self.assertNotIn("name: remote-nix-evidence\n", workflow)


    def test_same_run_cold_warm_namespace_isolated_without_altering_default_cache(self):
        # Reusable cold and warm jobs share github.run_id and github.sha.
        # A unique run namespace must isolate the cold trial from existing
        # caches, while phase suffixes prevent artifact-v4 collisions.
        workflow = (Path(__file__).parent.parent /
                    ".github/workflows/flake-nix-builders.yml").read_text()
        self.assertIn('cache_namespace: { type: string, default: "" }', workflow)
        self.assertIn('artifact_namespace: { type: string, default: "" }', workflow)
        self.assertIn("inputs.cache_namespace", workflow)
        self.assertIn("inputs.artifact_namespace", workflow)
        self.assertEqual(workflow.count("name: remote-nix-plan-${{ inputs.worker_count }}${{"), 4)
        self.assertEqual(workflow.count("name: remote-nix-evidence-${{ inputs.worker_count }}${{"), 2)
        coordinator = workflow.split("  coordinator:\n", 1)[1].split("  test:\n", 1)[0]
        self.assertIn("restore-prefixes-first-match:", coordinator)
        # The namespace appears in both the primary and restore prefix.
        self.assertGreaterEqual(coordinator.count("inputs.cache_namespace"), 2)
        self.assertIn("github.sha", coordinator)
        self.assertIn("gc-max-store-size-linux: ${{ inputs.cache_max_store_size_linux }}", coordinator)

    def test_runnable_jobs_only_start_after_native_coordinator(self):
        workflow = (Path(__file__).parent.parent /
                    ".github/workflows/flake-nix-builders.yml").read_text()
        test_stage = workflow.split("  test:\n", 1)[1].split("  acceptance:\n", 1)[0]
        acceptance = workflow.split("  acceptance:\n", 1)[1]
        coordinator = workflow.split("  coordinator:\n", 1)[1].split("  test:\n", 1)[0]
        self.assertIn("--test-packages ci-plan/test-packages.json --test-root ci-result/test-package-roots",
                      coordinator)
        self.assertNotIn("flake-test-packages.py build", coordinator)
        self.assertIn("needs: [plan, coordinator]", test_stage)
        self.assertIn("needs.coordinator.result == 'success'", test_stage)
        self.assertIn("fromJSON(needs.plan.outputs.test_matrix)", test_stage)
        self.assertIn("save: false", test_stage)
        self.assertNotIn("TS_AUTHKEY:", test_stage)
        self.assertNotIn("TS_OAUTH_CLIENT_ID:", test_stage)
        self.assertIn("flake-test-packages.py run", test_stage)
        self.assertIn("--run-id \"${{ github.run_id }}\"", coordinator)
        self.assertIn("--attempt \"${{ github.run_attempt }}\"", coordinator)
        self.assertIn("--count \"${{ inputs.worker_count }}\"", coordinator)
        self.assertIn("needs: [plan, worker, coordinator, test]", acceptance)
        self.assertIn("flake-test-packages.py verify", acceptance)
        self.assertIn("test \"$TESTS\" = success", acceptance)
        self.assertIn("test \"$TESTS\" = skipped", acceptance)

    def test_remote_coordinator_has_trusted_cross_run_nix_cache(self):
        """A second full run should actually reuse Nix output paths.

        A fresh GitHub runner has a cold Nix store by default. Re-running
        without restoring a cache is not a warm benchmark.
        """
        workflow = (Path(__file__).parent.parent /
                    ".github/workflows/flake-nix-builders.yml").read_text()
        plan = workflow.split("  plan:\n", 1)[1].split("  worker:\n", 1)[0]
        worker = workflow.split("  worker:\n", 1)[1].split("  coordinator:\n", 1)[0]
        coordinator = workflow.split("  coordinator:\n", 1)[1].split("  test:\n", 1)[0]
        self.assertIn("cache_prefix: ${{ steps.plan.outputs.cache_prefix }}", plan)
        self.assertIn("cache_prefix=", plan)
        self.assertIn("cachePrefix", plan)
        self.assertIn("nix-community/cache-nix-action@7df957e333c1e5da7721f60227dbba6d06080569", coordinator)
        self.assertIn("primary-key: remote-${{ needs.plan.outputs.cache_prefix }}-${{ inputs.cache_namespace && format('{0}-', inputs.cache_namespace) || '' }}${{ github.sha }}", coordinator)
        self.assertIn("restore-prefixes-first-match:", coordinator)
        self.assertIn("remote-${{ needs.plan.outputs.cache_prefix }}-", coordinator)
        self.assertIn("gc-max-store-size-linux: ${{ inputs.cache_max_store_size_linux }}", coordinator)
        self.assertLess(coordinator.index("Restore and save trusted remote Nix store"),
                        coordinator.index("Native Nix scheduler executes all exact-head checks"))
        self.assertNotIn("cache-nix-action", worker)
        self.assertIn("name: Require all builders, runnable tests and exact-head shipping evidence", workflow)


if __name__ == "__main__":
    unittest.main()
