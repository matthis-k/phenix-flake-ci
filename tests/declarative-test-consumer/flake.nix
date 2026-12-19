
{
  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/e7a3ca8092b61ff85b6a45bf863ea2b2d6a661b3";
    phenix-flake-ci.url = "path:../..";
  };

  outputs =
    { nixpkgs, phenix-flake-ci, ... }:
    let
      system = "x86_64-linux";
      pkgs = import nixpkgs { inherit system; };
      ciLib = phenix-flake-ci.lib;
      a = ciLib.testAssert;
      cli = pkgs.writeShellScriptBin "fixture-cli" ''
        case "$1" in
          status)
            printf '{"status":"ready","count":2}\n'
            ;;
          invalid)
            printf 'invalid configuration\n' >&2
            exit 7
            ;;
          init)
            printf 'ready' > state.json
            ;;
          create)
            printf '{"id":"session-created"}\n'
            ;;
          echo-id)
            printf '{"id":"%s"}\n' "$2"
            ;;
          write)
            printf '{"state":"ready","count":2}\n' > state.json
            ;;
          inspect)
            if test -f state.json; then
              printf '{"initialized":true}\n'
            else
              printf '{"initialized":false}\n'
            fi
            ;;
          *)
            exit 12
            ;;
        esac
      '';
      sources = phenix-flake-ci.outPath + "/lib";
      program = "${cli}/bin/fixture-cli";
      socket = ciLib.testRef.socket "rpc";
      serverScript = pkgs.writeText "rpc-server.py" ''
        import socket
        import sys
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(sys.argv[1])
            server.listen(5)
            while True:
                conn, _ = server.accept()
                with conn:
                    payload = conn.recv(1024)
                    conn.sendall(b"pong" if payload == b"ping" else b"error")
      '';
      clientScript = pkgs.writeText "rpc-client.py" ''
        import socket
        import sys
        with socket.socket(socket.AF_UNIX) as client:
            client.connect(sys.argv[1])
            client.sendall(b"ping")
            print(client.recv(1024).decode())
      '';
      suite = ciLib.mkSuite {
        inherit pkgs;
        defaults = {
          sockets = [ "rpc" ];
          services.server = {
            command = {
              program = "${pkgs.python3}/bin/python";
              args = [ "${serverScript}" socket ];
            };
            ready = { unixSocket = "rpc"; timeoutSeconds = 5; };
          };
          command = {
            program = "${pkgs.python3}/bin/python";
            args = [ "${clientScript}" socket ];
          };
        };
        tests = {
          rpc.expect.stdout.contains = "pong";
          rpc-repeat.expect.stdout.contains = "pong";
        };
      };
    in
    {
      checks.${system} = {
        architecture-evidence-unit = pkgs.runCommand "architecture-evidence-unit" { nativeBuildInputs = [ pkgs.cargo ]; } ''
          ${pkgs.python3}/bin/python -B ${sources}/test-architecture-evidence.py -v
          touch "$out"
        '';
        public-api-evidence-unit = pkgs.runCommand "public-api-evidence-unit" { } ''
          ${pkgs.python3}/bin/python -B ${sources}/test-public-api-evidence.py -v
          touch "$out"
        '';
        architecture-diff-unit = pkgs.runCommand "architecture-diff-unit" {
          nativeBuildInputs = [ pkgs.git ];
          PHENIX_ARCHITECTURE_DIFF_BIN = "${ciLib.mkArchitectureDiff { inherit pkgs; }}/bin/phenix-architecture-diff";
        } ''
          ${pkgs.python3}/bin/python -B ${sources}/test-architecture-diff.py -v
          touch "$out"
        '';
        cli = ciLib.mkTest {
          inherit pkgs;
          name = "cli-contract";
          command = {
            inherit program;
            args = [ "status" ];
          };
          expect = {
            exitCode = 0;
            stderr.empty = true;
            stdout.json = {
              "/status" = a.eq "ready";
              "/count" = a.gte 2;
            };
          };
        };
        expected-failure = ciLib.mkTest {
          inherit pkgs;
          name = "expected-failure";
          command = {
            inherit program;
            args = [ "invalid" ];
          };
          expect = {
            exitCode = 7;
            stderr.contains = [ "invalid" "configuration" ];
            stdout.empty = true;
          };
        };
        references = ciLib.mkTest {
          inherit pkgs;
          name = "cross-step-references";
          steps = [
            {
              id = "create";
              command = { inherit program; args = [ "create" ]; };
            }
            {
              id = "echo";
              command = {
                inherit program;
                args = [
                  "echo-id"
                  { ref = { step = "create"; field = "stdout"; json = "/id"; }; }
                ];
              };
              expect.stdout.json."/id" = {
                eq = { ref = { step = "create"; field = "stdout"; json = "/id"; }; };
              };
            }
          ];
        };
        multi-artifact = ciLib.mkTest {
          inherit pkgs;
          name = "multi-artifact";
          command = { inherit program; args = [ "write" ]; };
          expect.files =
            (a.files.required [ "state.json" ])
            // (a.files.absent [ "unexpected.log" ]);
        };
        file-content = ciLib.mkTest {
          inherit pkgs;
          name = "file-content";
          command = { inherit program; args = [ "write" ]; };
          expect.files."state.json" = {
            exists = true;
            text.contains = "ready";
            json."/count" = { gte = 2; };
            size = { gt = 10; };
          };
        };
        lifecycle = ciLib.mkTest {
          inherit pkgs;
          name = "lifecycle";
          steps = [
            {
              id = "init";
              command = { inherit program; args = [ "init" ]; };
            }
            {
              id = "inspect";
              command = { inherit program; args = [ "inspect" ]; };
              expect.stdout.json."/initialized" = true;
            }
          ];
          expect.files."state.json".exists = true;
        };
      } // (ciLib.mkTestCases {
        inherit pkgs;
        namePrefix = "case-";
        defaults.command = { inherit program; };
        cases = {
          matrix-status = {
            command.args = [ "status" ];
            expect.stdout.json."/status" = "ready";
          };
          matrix-invalid = {
            command.args = [ "invalid" ];
            expect = {
              exitCode = 7;
              stderr.contains = "invalid configuration";
            };
          };
        };
      });
      # Deliberately failing derivation used solely to prove that failed
      # assertions cause nix build to fail. Not part of the required checks.
      packages.${system} = {
        "test.rpc" = suite.packages."test.rpc";
        "test.rpc-repeat" = suite.packages."test.rpc-repeat";
        assertion-fails = ciLib.mkTest {
        inherit pkgs;
        name = "assertion-fails";
        command = { inherit program; args = [ "status" ]; };
        expect = {
          exitCode = 9;
          stdout.contains = "never-there";
        };
        };
      };
    };
}
