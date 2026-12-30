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
        self.assertEqual(complete.complete(["macrunner", "jobs", ""], 2), ["list", "clear"])
        self.assertEqual(complete.complete(["macrunner", "jobs", "cl"], 2), ["clear"])
        self.assertIn("remove", complete.complete(["macrunner", "queue", ""], 2))
        self.assertIn("backup", complete.complete(["macrunner", "vm", ""], 2))
        self.assertEqual(
            complete.complete(["macrunner", "vm", "backup", ""], 3),
            ["list", "create", "restore", "remove"],
        )
        self.assertEqual(complete.complete(["macrunner", "completion", ""], 2), ["bash", "zsh"])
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

    def test_completion_does_not_use_network_and_handles_bad_library(self):
        self._write_library({"aaaaaaaaaaaa": {"id": "aaaaaaaaaaaa", "name": "App One"}})
        with mock.patch("socket.socket", side_effect=AssertionError("network must not be used")):
            self.assertEqual(complete.complete(["macrunner", "launch", ""], 2), ["App One"])
        (self.home / "library.json").write_text("{not json", encoding="utf-8")
        self.assertEqual(complete.complete(["macrunner", "launch", ""], 2), [])
        (self.home / "library.json").unlink()
        self.assertEqual(complete.complete(["macrunner", "launch", ""], 2), [])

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

    def test_bash_completion_script_runs_without_server(self):
        self._write_library(
            {
                "aaaaaaaaaaaa": {"id": "aaaaaaaaaaaa", "name": "App One"},
                "bbbbbbbbbbbb": {"id": "bbbbbbbbbbbb", "name": "App Two"},
            }
        )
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
"""
        result = subprocess.run(["bash", "-c", snippet], capture_output=True, text=True, env=env, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertIn("cmd:jobs", lines)
        self.assertIn("app:App One", lines)
        self.assertIn("app:App Two", lines)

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
