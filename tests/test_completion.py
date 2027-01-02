"""Tests for fast shell completion for commands and app names."""

from __future__ import annotations

import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from macrunner import cli, complete
from macrunner.util import default_data_dir


class CompletionHelperTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self._env = mock.patch.dict(os.environ, {"MACRUNNER_HOME": str(self.home)})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def _write_library(self, apps: dict) -> None:
        (self.home / "library.json").write_text(
            json.dumps({"version": 1, "apps": apps}),
            encoding="utf-8",
        )

    def _write_json(self, name: str, payload: dict) -> None:
        (self.home / name).write_text(json.dumps(payload), encoding="utf-8")

    def _write_saved_state(self) -> None:
        self._write_json(
            "install_jobs.json",
            {
                "jobs": [
                    {"id": "1111111111111111", "kind": "install", "name": "Done.dmg", "status": "done"},
                    {
                        "id": "2222222222222222",
                        "kind": "install",
                        "name": "Failed.dmg",
                        "status": "error",
                        "error": {"code": "install_failed"},
                        "session_id": "aaaaaaaaaaaaaaaaaaaaaaaa",
                    },
                    {
                        "id": "3333333333333333",
                        "kind": "install",
                        "name": "Pkg.dmg",
                        "status": "error",
                        "error": {"code": "pkg_only_dmg"},
                    },
                    {"id": "4444444444444444", "kind": "install", "name": "Running.dmg", "status": "running"},
                    {
                        "id": "7777777777777777",
                        "kind": "install",
                        "name": "No Upload.dmg",
                        "status": "error",
                        "error": {"code": "install_failed"},
                        "session_id": "",
                    },
                ]
            },
        )
        self._write_json(
            "launch_jobs.json",
            {
                "jobs": [
                    {"id": "5555555555555555", "kind": "launch", "app_id": "aaaaaaaaaaaa", "status": "running"},
                    {"id": "6666666666666666", "kind": "launch", "app_id": "bbbbbbbbbbbb", "status": "done"},
                    {"id": "8888888888888888", "kind": "launch", "app_id": "bbbbbbbbbbbb", "status": "canceled"},
                ]
            },
        )
        self._write_json(
            "install_queue.json",
            {
                "version": 1,
                "items": [
                    {"id": "aaaaaaaaaaaaaaaa", "app_name": "App One", "status": "waiting", "position": 1},
                    {"id": "bbbbbbbbbbbbbbbb", "app_name": "App Two", "status": "failed", "position": 2},
                    {"id": "cccccccccccccccc", "app_name": "App Three", "status": "running", "position": 3},
                    {"id": "dddddddddddddddd", "app_name": "App Four", "status": "done", "position": 4},
                    {"id": "eeeeeeeeeeeeeeee", "app_name": "App Five", "status": "canceled", "position": 5},
                ],
            },
        )

    def test_data_dir_matches_util(self):
        self.assertEqual(complete._data_dir(), str(default_data_dir()))

    def test_commands_subcommands_and_app_names(self):
        self._write_library(
            {
                "aaaaaaaaaaaa": {"id": "aaaaaaaaaaaa", "name": "App One"},
                "bbbbbbbbbbbb": {"id": "bbbbbbbbbbbb", "name": "Zed"},
            }
        )
        self.assertEqual(set(complete.COMMANDS), set(cli.COMMANDS))
        self.assertEqual(complete.complete(["macrunner", "jo"], 1), ["jobs"])
        self.assertIn("completion", complete.complete(["macrunner", "c"], 1))
        self.assertEqual(
            complete.complete(["macrunner", "jobs", ""], 2),
            ["list", "show", "wait", "clear", "retry", "cancel"],
        )
        self.assertEqual(complete.complete(["macrunner", "jobs", "cl"], 2), ["clear"])
        self.assertIn("remove", complete.complete(["macrunner", "queue", ""], 2))
        self.assertIn("prune", complete.complete(["macrunner", "queue", ""], 2))
        self.assertIn("wait", complete.complete(["macrunner", "queue", ""], 2))
        self.assertIn("backup", complete.complete(["macrunner", "vm", ""], 2))
        self.assertEqual(
            complete.complete(["macrunner", "vm", "backup", ""], 3),
            ["list", "create", "restore", "remove"],
        )
        self.assertEqual(
            complete.complete(["macrunner", "completion", ""], 2),
            ["bash", "zsh", "powershell"],
        )
        self.assertEqual(
            complete.complete(["macrunner", "runtime", "st"], 2),
            ["status"],
        )
        for words, cword in (
            (["macrunner", "launch", "ap"], 2),
            (["macrunner", "quit", "ap"], 2),
            (["macrunner", "remove", "Ap"], 2),
            (["macrunner", "preflight", "ap"], 2),
            (["macrunner", "queue", "add", "ap"], 3),
        ):
            self.assertEqual(complete.complete(words, cword), ["App One"], words)
        self.assertEqual(
            complete.complete(["macrunner", "launch", ""], 2), ["App One", "Zed"]
        )
        self.assertEqual(complete.complete(["macrunner", "launch", "z"], 2), ["Zed"])
        self.assertEqual(complete.complete(["macrunner", "launch", "missing"], 2), [])
        self.assertEqual(complete.complete(["macrunner", "--"], 1), ["--help", "--version"])
        self.assertEqual(complete.complete(["macrunner", "jobs", "list", ""], 3), [])

    def test_completion_flags_choices_and_saved_ids(self):
        self._write_saved_state()
        self.assertEqual(
            complete.complete(["macrunner", "jobs", "clear", "--"], 3),
            ["--kind", "--yes", "--json", "--help"],
        )
        self.assertEqual(complete.complete(["macrunner", "jobs", "clear", "-y"], 3), ["-y"])
        self.assertEqual(complete.complete(["macrunner", "jobs", "clear", "--j"], 3), ["--json"])
        self.assertEqual(
            complete.complete(["macrunner", "jobs", "clear", "--kind=i"], 3),
            ["--kind=install"],
        )
        self.assertEqual(complete.complete(["macrunner", "jobs", "list", "--k"], 3), ["--kind"])
        self.assertEqual(complete.complete(["macrunner", "jobs", "retry", "--"], 3), ["--json", "--help"])
        self.assertEqual(
            complete.complete(["macrunner", "jobs", "cancel", "--y"], 3),
            ["--yes"],
        )
        self.assertEqual(complete.complete(["macrunner", "queue", "remove", "--y"], 3), ["--yes"])
        self.assertEqual(complete.complete(["macrunner", "queue", "remove", "--j"], 3), ["--json"])
        self.assertEqual(
            complete.complete(["macrunner", "queue", "prune", "--"], 3),
            ["--finished", "--yes", "--json", "--help"],
        )
        self.assertEqual(complete.complete(["macrunner", "queue", "prune", "--f"], 3), ["--finished"])
        self.assertEqual(
            complete.complete(["macrunner", "jobs", "clear", "--kind", ""], 4),
            ["all", "install", "launch"],
        )
        self.assertEqual(complete.complete(["macrunner", "jobs", "clear", "--kind", "i"], 4), ["install"])
        self.assertEqual(complete.complete(["macrunner", "jobs", "list", "--kind", "l"], 4), ["launch"])
        self.assertEqual(
            complete.complete(["macrunner", "jobs", "list", "--kind", "install", "--"], 5),
            ["--kind", "--json", "--help"],
        )

        self.assertEqual(complete.complete(["macrunner", "jobs", "retry", ""], 3), ["2222222222222222", "8888888888888888"])
        self.assertEqual(
            complete.complete(["macrunner", "jobs", "show", ""], 3),
            [
                "1111111111111111",
                "2222222222222222",
                "3333333333333333",
                "4444444444444444",
                "5555555555555555",
                "6666666666666666",
                "7777777777777777",
                "8888888888888888",
            ],
        )
        self.assertEqual(complete.complete(["macrunner", "jobs", "show", "3"], 3), ["3333333333333333"])
        self.assertEqual(complete.complete(["macrunner", "jobs", "show", "--"], 3), ["--json", "--help"])
        self.assertEqual(
            complete.complete(["macrunner", "jobs", "wait", "--"], 3),
            ["--all", "--timeout", "--json", "--help"],
        )
        self.assertEqual(complete.complete(["macrunner", "jobs", "wait", "3"], 3), ["3333333333333333"])
        self.assertEqual(
            complete.complete(["macrunner", "jobs", "wait", ""], 3),
            [
                "1111111111111111",
                "2222222222222222",
                "3333333333333333",
                "4444444444444444",
                "5555555555555555",
                "6666666666666666",
                "7777777777777777",
                "8888888888888888",
            ],
        )
        self.assertEqual(
            complete.complete(["macrunner", "jobs", "wait", "1111111111111111", "3"], 4),
            ["3333333333333333"],
        )
        self.assertEqual(
            complete.complete(["macrunner", "jobs", "wait", "1111111111111111", "--"], 4),
            ["--all", "--timeout", "--json", "--help"],
        )
        self.assertEqual(
            complete.complete(["macrunner", "queue", "wait", "--"], 3),
            ["--timeout", "--json", "--help"],
        )
        self.assertEqual(
            complete.complete(["macrunner", "queue", "wait", ""], 3),
            [
                "aaaaaaaaaaaaaaaa",
                "bbbbbbbbbbbbbbbb",
                "cccccccccccccccc",
                "dddddddddddddddd",
                "eeeeeeeeeeeeeeee",
            ],
        )
        self.assertEqual(complete.complete(["macrunner", "queue", "wait", "e"], 3), ["eeeeeeeeeeeeeeee"])
        self.assertEqual(
            complete.complete(["macrunner", "jobs", "cancel", ""], 3),
            ["4444444444444444", "5555555555555555"],
        )
        self.assertEqual(complete.complete(["macrunner", "jobs", "cancel", "55"], 3), ["5555555555555555"])
        self.assertEqual(
            complete.complete(["macrunner", "jobs", "cancel", "--yes", ""], 4),
            ["4444444444444444", "5555555555555555"],
        )
        self.assertEqual(complete.complete(["macrunner", "queue", "remove", ""], 3), ["aaaaaaaaaaaaaaaa"])
        self.assertEqual(
            complete.complete(["macrunner", "queue", "cancel", ""], 3),
            ["aaaaaaaaaaaaaaaa", "cccccccccccccccc"],
        )
        self.assertEqual(
            complete.complete(["macrunner", "queue", "retry", ""], 3),
            ["bbbbbbbbbbbbbbbb", "eeeeeeeeeeeeeeee"],
        )
        self.assertEqual(complete.complete(["macrunner", "queue", "move", ""], 3), ["aaaaaaaaaaaaaaaa"])
        self.assertEqual(
            complete.complete(["macrunner", "queue", "move", "aaaaaaaaaaaaaaaa", ""], 4),
            ["up", "down"],
        )
        self.assertEqual(complete.complete(["macrunner", "queue", "move", "aaaaaaaaaaaaaaaa", "u"], 4), ["up"])
        self.assertEqual(complete.complete(["macrunner", "completion", ""], 3), ["bash", "zsh", "powershell"])
        self.assertEqual(
            complete.complete(["macrunner", "jobs", "retry", ""], 4),
            ["2222222222222222", "8888888888888888"],
        )
        self.assertEqual(complete.complete(["macrunner", "remove", "--y"], 2), ["--yes"])
        self.assertEqual(complete.complete(["macrunner", "logs", "--j"], 2), ["--json"])
        self.assertEqual(complete.complete(["macrunner", "vm", "setup", "--macos", "s"], 4), ["sonoma", "sequoia"])
        self.assertEqual(complete.complete(["macrunner", "vm", "backup", "list", "--j"], 4), ["--json"])

    def test_completion_does_not_use_network_and_handles_bad_library(self):
        self._write_library({"aaaaaaaaaaaa": {"id": "aaaaaaaaaaaa", "name": "App One"}})
        with mock.patch("socket.socket", side_effect=AssertionError("network must not be used")):
            self.assertEqual(complete.complete(["macrunner", "launch", ""], 2), ["App One"])
        (self.home / "library.json").write_text("{not json", encoding="utf-8")
        self.assertEqual(complete.complete(["macrunner", "launch", ""], 2), [])
        (self.home / "library.json").unlink()
        self.assertEqual(complete.complete(["macrunner", "launch", ""], 2), [])
        self._write_saved_state()
        self.assertEqual(
            complete.complete(["macrunner", "jobs", "retry", ""], 3),
            ["2222222222222222", "8888888888888888"],
        )
        self.assertEqual(
            complete.complete(["macrunner", "jobs", "show", ""], 3),
            ["1111111111111111", "2222222222222222", "3333333333333333", "4444444444444444", "5555555555555555", "6666666666666666", "7777777777777777", "8888888888888888"],
        )
        self.assertEqual(complete.complete(["macrunner", "jobs", "cancel", "--y"], 3), ["--yes"])
        self.assertEqual(complete.complete(["macrunner", "jobs", "clear", "--kind", "i"], 4), ["install"])

    def test_completion_helper_subprocess_is_fast_and_offline(self):
        self._write_library({"aaaaaaaaaaaa": {"id": "aaaaaaaaaaaa", "name": "App One"}})
        env = dict(os.environ, MACRUNNER_HOME=str(self.home))
        started = time.perf_counter()
        result = subprocess.run(
            [sys.executable, "-m", "macrunner.complete", "2", "macrunner", "launch", "Ap"],
            capture_output=True,
            text=True,
            env=env,
            timeout=10,
        )
        elapsed = time.perf_counter() - started
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["App One"])
        self.assertLess(elapsed, 1.0)

    def test_completion_scripts_for_bash_and_zsh(self):
        bash = complete.completion_script("bash", sys.executable)
        self.assertIn("complete -o default -F _macrunner_complete macrunner", bash)
        self.assertIn("-m macrunner.complete", bash)
        self.assertIn("MACRUNNER_PYTHON", bash)
        self.assertIn("compopt -o filenames", bash)
        zsh = complete.completion_script("zsh", sys.executable)
        self.assertIn("#compdef macrunner", zsh)
        self.assertIn("compdef _macrunner_complete macrunner", zsh)
        self.assertIn("autoload -Uz compinit && compinit", zsh)
        self.assertIn("-m macrunner.complete", zsh)
        self.assertIn("compadd --", zsh)
        powershell = complete.completion_script("powershell", sys.executable)
        self.assertIn("Register-ArgumentCompleter -Native -CommandName macrunner", powershell)
        self.assertIn("-m macrunner.complete", powershell)
        self.assertIn("MACRUNNER_PYTHON", powershell)
        self.assertIn("CompletionResult", powershell)
        with self.assertRaises(ValueError):
            complete.completion_script("fish", sys.executable)

    def test_cli_completion_prints_scripts(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(["completion", "bash"])
        self.assertEqual(code, 0)
        self.assertIn("_macrunner_complete", out.getvalue())
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(["completion", "zsh"])
        self.assertEqual(code, 0)
        self.assertIn("#compdef macrunner", out.getvalue())
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(["completion", "powershell"])
        self.assertEqual(code, 0)
        self.assertIn("Register-ArgumentCompleter -Native", out.getvalue())

    def test_bash_completion_script_runs_without_server(self):
        self._write_library(
            {
                "aaaaaaaaaaaa": {"id": "aaaaaaaaaaaa", "name": "App One"},
                "bbbbbbbbbbbb": {"id": "bbbbbbbbbbbb", "name": "App Two"},
            }
        )
        self._write_saved_state()
        script = self.home / "macrunner.bash"
        script.write_text(complete.completion_script("bash", sys.executable), encoding="utf-8")
        env = dict(os.environ, MACRUNNER_HOME=str(self.home), MACRUNNER_PYTHON=sys.executable)
        snippet = f"""source {shlex.quote(str(script))}
COMP_WORDS=(macrunner jo)
COMP_CWORD=1
_macrunner_complete
printf 'cmd:%s\\n' "${{COMPREPLY[@]}}"
COMP_WORDS=(macrunner launch "")
COMP_CWORD=2
_macrunner_complete
printf 'app:%s\\n' "${{COMPREPLY[@]}}"
COMP_WORDS=(macrunner jobs clear --)
COMP_CWORD=3
_macrunner_complete
printf 'flag:%s\\n' "${{COMPREPLY[@]}}"
COMP_WORDS=(macrunner jobs retry "")
COMP_CWORD=3
_macrunner_complete
printf 'job:%s\\n' "${{COMPREPLY[@]}}"
COMP_WORDS=(macrunner completion "")
COMP_CWORD=2
_macrunner_complete
printf 'shell:%s\\n' "${{COMPREPLY[@]}}"
"""
        result = subprocess.run(["bash", "-c", snippet], capture_output=True, text=True, env=env, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertIn("cmd:jobs", lines)
        self.assertIn("app:App One", lines)
        self.assertIn("app:App Two", lines)
        self.assertIn("flag:--yes", lines)
        self.assertIn("flag:--json", lines)
        self.assertIn("job:2222222222222222", lines)
        self.assertIn("shell:powershell", lines)

    def test_zsh_completion_script_runs_when_zsh_is_available(self):
        self._write_library({"aaaaaaaaaaaa": {"id": "aaaaaaaaaaaa", "name": "App One"}})
        script = self.home / "_macrunner"
        script.write_text(complete.completion_script("zsh", sys.executable), encoding="utf-8")
        zsh = shutil.which("zsh")
        if not zsh:
            self.skipTest("zsh is not installed")
        env = dict(os.environ, MACRUNNER_HOME=str(self.home), MACRUNNER_PYTHON=sys.executable)
        snippet = f"""compdef() {{ :; }}
compadd() {{ printf 'cand:%s\\n' "$@"; }}
source {shlex.quote(str(script))}
words=(macrunner launch "")
CURRENT=3
_macrunner_complete
"""
        result = subprocess.run([zsh, "-f", "-c", snippet], capture_output=True, text=True, env=env, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("cand:App One", result.stdout)

        missing = subprocess.run(
            [zsh, "-f", "-c", f"source {shlex.quote(str(script))}"],
            capture_output=True,
            text=True,
            env=env,
            timeout=10,
        )
        self.assertEqual(missing.returncode, 0, missing.stderr)
        self.assertIn("autoload -Uz compinit && compinit", missing.stderr)

    def test_powershell_completion_runs_when_pwsh_is_available(self):
        self._write_library({"aaaaaaaaaaaa": {"id": "aaaaaaaaaaaa", "name": "App One"}})
        self._write_saved_state()
        pwsh = shutil.which("pwsh")
        if not pwsh:
            self.skipTest("pwsh is not installed")
        script = self.home / "macrunner.ps1"
        script.write_text(complete.completion_script("powershell", sys.executable), encoding="utf-8")
        env = dict(os.environ, MACRUNNER_HOME=str(self.home), MACRUNNER_PYTHON=sys.executable)
        script_path = str(script).replace("'", "''")
        command = f""". '{script_path}'
$lines = @('macrunner jo', 'macrunner jobs clear --', 'macrunner jobs cancel ', 'macrunner completion ', 'macrunner launch Ap')
foreach ($line in $lines) {{
    $result = TabExpansion2 $line $line.Length
    $items = @($result.CompletionMatches | ForEach-Object {{ $_.CompletionText }})
    Write-Output ('TARGET:' + $line + '=' + ($items -join ','))
}}
"""
        result = subprocess.run(
            [pwsh, "-NoLogo", "-NoProfile", "-Command", command],
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertIn("TARGET:macrunner jo=jobs", lines)
        clear_line = next(line for line in lines if line.startswith("TARGET:macrunner jobs clear --="))
        self.assertIn("--yes", clear_line)
        self.assertIn("--json", clear_line)
        cancel_line = next(line for line in lines if line.startswith("TARGET:macrunner jobs cancel ="))
        self.assertIn("4444444444444444", cancel_line)
        self.assertIn("5555555555555555", cancel_line)
        completion_line = next(line for line in lines if line.startswith("TARGET:macrunner completion ="))
        self.assertIn("bash", completion_line)
        self.assertIn("zsh", completion_line)
        self.assertIn("powershell", completion_line)
        launch_line = next(line for line in lines if line.startswith("TARGET:macrunner launch Ap="))
        self.assertIn("App One", launch_line)

    def test_zsh_completion_registers_with_real_compinit(self):
        zsh = shutil.which("zsh")
        if not zsh:
            self.skipTest("zsh is not installed")
        script = self.home / "_macrunner"
        script.write_text(complete.completion_script("zsh", sys.executable), encoding="utf-8")
        dump = self.home / "zcompdump"
        snippet = f"""autoload -Uz compinit
compinit -u -d {shlex.quote(str(dump))}
source {shlex.quote(str(script))}
print -r -- "registered=${{_comps[macrunner]}}"
"""
        result = subprocess.run([zsh, "-f", "-c", snippet], capture_output=True, text=True, timeout=15)
        if "function definition file not found" in result.stderr or "command not found: compinit" in result.stderr:
            self.skipTest("zsh completion functions are not installed")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("registered=_macrunner_complete", result.stdout)


if __name__ == "__main__":
    unittest.main()
