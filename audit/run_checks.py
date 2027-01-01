"""Run reviewed Kernel Code tests with a temporary profile. Python 3.11+, Windows.
Default: no child processes, no sockets. --fixtures also runs reviewed tests
with local temporary servers and synthetic subprocesses. No package installation.
This is a test harness for trusted source code, not OS-level containment.
"""
import argparse
import os
from pathlib import Path
import shlex
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
FIELDS = ("APPDATA", "LOCALAPPDATA", "HOME", "USERPROFILE", "TEMP", "TMP", "TMPDIR")
BASE = [
    "test_code_privacy", "test_code_archives", "test_code_confidential", "test_local_model",
    "test_code_agent", "test_code_changes", "test_code_store", "test_project_fs",
    "test_code_terminal", "test_workspaces", "test_contract.ContractTests.test_local_bundle",
    "test_shared.SharedTests.test_only_local_entry", "test_shared.SharedTests.test_logs_and_settings",
    "test_shared.SharedTests.test_ollama_boundary", "test_shared.SharedTests.test_attachment_limits",
]
LOCAL = ["test_stream_stop.TransportStopTests", "test_stream_stop.UnfinishedLineTests",
         "test_stream_stop.KernelCodeTransportTests", "test_contract.ContractTests.test_bridge_methods_and_payloads"]
PLAN_ONLY = {"test_launch_rechecks_target_after_consent", "test_frozen_interpreter_and_project_environment",
             "test_microsoft_store_stub_is_not_python"}


def flatten(group):
    for case in group:
        if isinstance(case, unittest.TestSuite):
            yield from flatten(case)
        else:
            yield case


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--fixtures", action="store_true", help="include local socket and child process tests")
    group.add_argument("--links", action="store_true", help="only run the four filesystem link tests")
    group.add_argument("--integration", action="store_true", help="only local HTTP fixtures and the Node bridge")
    group.add_argument("--recovery", action="store_true", help="run the additional lifecycle, rollback and window tests")
    group.add_argument("--terminal", action="store_true", help="test only Windows AppContainer using synthetic projects")
    args = parser.parse_args()
    sys.dont_write_bytecode = True
    sys.path[:0] = [str(ROOT), str(ROOT / "tests"), str(ROOT / "audit")]
    node = shutil.which("node")
    allow_local = args.fixtures or args.integration
    active = ""
    denied = []
    listeners = []
    connections = children = 0

    class Result(unittest.TextTestResult):
        def startTest(self, test):
            nonlocal active
            active = test.id()
            super().startTest(test)

    with tempfile.TemporaryDirectory(dir=ROOT / "audit", prefix="tmp-") as work:
        scratch = Path(work).resolve()
        os.environ.update({k: str(scratch) for k in FIELDS})
        os.environ.update(NODE_OPTIONS="", npm_config_offline="true", NO_UPDATE_NOTIFIER="1")
        tempfile.tempdir = str(scratch)

        def guard(event, data):
            nonlocal connections, children
            allow_stream = allow_local and active.startswith("test_stream_stop.")
            if event == "kernel_code.appcontainer":
                if (args.fixtures or args.terminal) and active.startswith("test_code_terminal."):
                    children += 1
                    return
            elif event == "socket.bind":
                if allow_stream and data[1] == ("127.0.0.1", 0):
                    listeners.append(data[0])
                    return
            elif event in ("socket.connect", "socket.getaddrinfo"):
                addr = data[1] if event == "socket.connect" else data[:2]
                if allow_stream and addr[0] == "127.0.0.1" and addr[1] != 11434:
                    for sock in reversed(listeners):
                        try:
                            if sock.getsockname() == addr:
                                connections += int(event == "socket.connect")
                                return
                        except OSError:
                            pass
            elif event == "subprocess.Popen":
                exe, command, cwd, _ = data
                # Windows can send executable=None and an already quoted command line.
                lexer = shlex.shlex(command, posix=False)
                lexer.whitespace_split = True
                path = Path(exe or next(lexer).strip('"'))
                if (args.fixtures or args.links) and active.endswith((".test_directory_link", ".test_project_directory_redirect")):
                    words = [s.strip('"') for s in shlex.split(command, posix=False)]
                    if (path == Path("cmd.exe") and words[1:5] == ["/d", "/c", "mklink", "/J"]
                            and len(words) == 7 and all(Path(p).resolve().is_relative_to(scratch) for p in words[5:])):
                        children += 1
                        return
                if (allow_local and active.endswith(".test_bridge_methods_and_payloads") and node and
                        path == Path(node) and command.endswith("tests/bridge.mjs")):
                    children += 1
                    return
            elif event not in {"os.system", "os.startfile", "socket.sendto", "socket.gethostbyname", "webbrowser.open"}:
                return
            denied.append((active, event))
            raise PermissionError(f"Blocked in audit: {event}")

        sys.addaudithook(guard)
        from backend import core
        from backend.api.bridge import KernelAPI
        import test_contract
        modules = BASE + (LOCAL if args.fixtures else [])
        if args.terminal:
            modules = ["test_code_terminal"]
        elif args.integration:
            modules = LOCAL
        elif args.recovery:
            modules = ["recovery_checks", "window_checks"]
        elif args.links:
            modules = ["test_code_archives.CodeArchiveTests.test_hardlinked_backup_is_rejected",
                       "test_project_fs.TestProjectFS.test_linked_files",
                       "test_project_fs.TestProjectFS.test_directory_link",
                       "test_code_store.TestCodeStore.test_project_directory_redirect"]
        elif (ROOT / "audit" / "checks.py").is_file():
            modules.append("checks")
        cases = list(flatten(unittest.defaultTestLoader.loadTestsFromNames(modules)))
        if not (args.fixtures or args.links or args.terminal):
            cases = [case for case in cases if case._testMethodName not in
                     {"test_directory_link", "test_project_directory_redirect", "test_linked_files",
                      "test_hardlinked_backup_is_rejected"} and
                     (not case.id().startswith("test_code_terminal.") or case._testMethodName in PLAN_ONLY)]

        mode = next((name for name, on in vars(args).items() if on), "base")
        print(f"Python {sys.version.split()[0]}, Kernel AI {core.APP_VERSION}, mode={mode}", flush=True)
        with patch.multiple(core, find_ollama=lambda: None, start_ollama=lambda: False,
                            model_thinking_options=lambda *a, **k: None, unload_all=lambda: None), \
             patch.object(KernelAPI, "_schedule_ollama_update_check", return_value=None), \
             patch.object(test_contract, "node_command", return_value=node):
            result = unittest.TextTestRunner(verbosity=2, stream=sys.stdout, resultclass=Result).run(
                unittest.TestSuite(cases))
        print(f"Python audit events: fixture connections={connections}, child processes={children}, blocked={len(denied)}")
        for item in denied:
            print(*item)
        return int(not result.wasSuccessful() or bool(denied))


if __name__ == "__main__":
    sys.exit(main())
