"""Tests for t3vault.

Every test works in a temporary home and vault directory, so none can read or change a real
vault. None reaches a provider: checks are faked, or pointed at servers on 127.0.0.1.

Run with: python3 -m unittest discover -s tests
"""
import contextlib
import fcntl
import http.server
import importlib.machinery
import importlib.util
import io
import os
import pathlib
import pty
import select
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

sys.dont_write_bytecode = True

SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "t3vault"
VALUE = "vault-test-value-4729"
LINE_SEPARATOR = "\u2028"
EMPTY_VAULT_HINT = "No keys yet. Add one with: t3vault set OPENAI_API_KEY"
UNSET = "<t3vault-test-unset>"


def closed_port():
    """A local port with nothing listening, so a request sent there fails at once."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def load_script():
    """Import the script as a module. Its vault path is set to a directory that is never made."""
    unused = os.path.join(tempfile.gettempdir(), "t3vault-tests-unused")
    with mock.patch.dict(os.environ, {"T3VAULT_DIR": unused}):
        loader = importlib.machinery.SourceFileLoader("t3vault_script", str(SCRIPT))
        module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(module)
    return module


script = load_script()


class VaultCase(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory(prefix="t3vault-test-")
        self.addCleanup(home.cleanup)
        self.home = home.name
        self.vault_dir = os.path.join(self.home, "vault")
        self.vault_file = os.path.join(self.vault_dir, ".env")
        dead_proxy = f"http://127.0.0.1:{closed_port()}"
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": self.home,
            "T3VAULT_DIR": self.vault_dir,
            # A request made by mistake dies here instead of reaching a provider.
            "HTTPS_PROXY": dead_proxy,
            "HTTP_PROXY": dead_proxy,
        }

    def vault(self, *arguments, stdin="", env=None):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *arguments],
            input=stdin,
            capture_output=True,
            text=True,
            env={**self.env, **(env or {})},
            timeout=120,
        )

    def start(self, *arguments, stdin=""):
        """Start a command without waiting for it. Its input is complete before this returns."""
        process = subprocess.Popen(
            [sys.executable, str(SCRIPT), *arguments],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            env=self.env,
        )
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        process.stdin.write(stdin)
        process.stdin.close()
        return process

    def store(self, name, value=VALUE):
        result = self.vault("set", name, "--no-check", stdin=value)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def names(self):
        result = self.vault("list")
        self.assertEqual(result.returncode, 0, result.stderr)
        path, *listed = result.stdout.splitlines()
        self.assertEqual(path, self.vault_file)
        return [] if listed == [EMPTY_VAULT_HINT] else listed

    def received(self, name, *run_options, env=None):
        """The value a command started by `t3vault run` gets for `name`, or None when it gets none."""
        report = f'printf %s "${{{name}-{UNSET}}}"'
        result = self.vault("run", *run_options, "--", "sh", "-c", report, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return None if result.stdout == UNSET else result.stdout

    def write_vault_file(self, text):
        os.makedirs(self.vault_dir, exist_ok=True)
        with open(self.vault_file, "w", encoding="utf-8") as handle:
            handle.write(text)


class StorageTests(VaultCase):
    def test_set_stores_a_piped_value(self):
        result = self.store("DEMO_TOKEN")
        self.assertEqual(result.stdout, "DEMO_TOKEN: added\n")
        self.assertEqual(self.names(), ["DEMO_TOKEN"])
        self.assertEqual(self.received("DEMO_TOKEN"), VALUE)

    def test_set_again_updates_the_value(self):
        self.store("DEMO_TOKEN")
        self.assertEqual(self.store("DEMO_TOKEN", "second-value").stdout, "DEMO_TOKEN: updated\n")
        self.assertEqual(self.names(), ["DEMO_TOKEN"])
        self.assertEqual(self.received("DEMO_TOKEN"), "second-value")

    def test_vault_is_readable_by_its_owner_only(self):
        self.store("DEMO_TOKEN")
        self.assertEqual(stat.S_IMODE(os.stat(self.vault_dir).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(self.vault_file).st_mode), 0o600)

    def test_loose_permissions_are_tightened_on_the_next_command(self):
        self.store("DEMO_TOKEN")
        os.chmod(self.vault_dir, 0o755)
        os.chmod(self.vault_file, 0o644)
        self.vault("list")
        self.assertEqual(stat.S_IMODE(os.stat(self.vault_dir).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(self.vault_file).st_mode), 0o600)

    def test_a_new_vault_directory_is_ignored_by_git(self):
        self.vault("path")
        with open(os.path.join(self.vault_dir, ".gitignore"), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "*\n")

    def test_an_existing_directory_gets_no_gitignore(self):
        os.mkdir(self.vault_dir)
        self.vault("path")
        self.assertEqual(os.listdir(self.vault_dir), [".env"])

    def test_default_vault_is_under_the_home_directory(self):
        result = self.vault("path", env={"T3VAULT_DIR": ""})
        self.assertEqual(result.stdout.strip(), os.path.join(self.home, ".config", "t3code-vault", ".env"))

    def test_rm_deletes_a_key(self):
        self.store("DEMO_TOKEN")
        self.store("OTHER_TOKEN")
        result = self.vault("rm", "DEMO_TOKEN", "MISSING_TOKEN")
        self.assertEqual(result.stdout, "DEMO_TOKEN: removed\nMISSING_TOKEN: not in the vault\n")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.names(), ["OTHER_TOKEN"])

    def test_pasted_shapes_are_undone(self):
        for pasted in (f"export DEMO_TOKEN={VALUE}", f"DEMO_TOKEN='{VALUE}'", f'"{VALUE}"', f"  {VALUE}\n"):
            with self.subTest(pasted=pasted):
                self.assertEqual(script.clean_value("DEMO_TOKEN", pasted), VALUE)
        self.store("DEMO_TOKEN", f"export DEMO_TOKEN='{VALUE}'\n")
        self.assertEqual(self.received("DEMO_TOKEN"), VALUE)

    def test_values_that_a_dotenv_file_cannot_hold_are_refused(self):
        refused = {
            "empty": "",
            "line break": "first\nsecond",
            "tab": "first\tsecond",
            "single quote": "it's",
            "unicode line separator": f"first{LINE_SEPARATOR}second",
            "zero width space": "first\u200bsecond",
        }
        for label, value in refused.items():
            with self.subTest(label):
                result = self.vault("set", "DEMO_TOKEN", "--no-check", stdin=value)
                self.assertEqual(result.returncode, 1)
                self.assertIn("DEMO_TOKEN: not stored", result.stdout)
        self.assertEqual(self.names(), [])

    def test_one_value_cannot_read_back_as_a_second_variable(self):
        separators = (LINE_SEPARATOR, "\u2029", "\x85", "\r", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e")
        values = {f"TOKEN_{number}": f"first{mark}INJECTED=second" for number, mark in enumerate(separators)}
        self.write_vault_file("".join(f"{name}='{value}'\n" for name, value in values.items()))
        self.assertEqual(self.names(), sorted(values))
        self.assertEqual(self.received("TOKEN_0"), values["TOKEN_0"])
        self.assertIsNone(self.received("INJECTED"))

    def test_a_file_with_windows_line_endings_is_read(self):
        self.write_vault_file(f"DEMO_TOKEN={VALUE}\r\nOTHER_TOKEN='two words'\r\n")
        self.assertEqual(self.names(), ["DEMO_TOKEN", "OTHER_TOKEN"])
        self.assertEqual(self.received("DEMO_TOKEN"), VALUE)
        self.assertEqual(self.received("OTHER_TOKEN"), "two words")

    def test_a_vault_file_that_is_not_text_is_reported_in_one_line(self):
        os.makedirs(self.vault_dir)
        with open(self.vault_file, "wb") as handle:
            handle.write(b"DEMO_TOKEN=\xff\xfe\n")
        result = self.vault("list")
        message = f"t3vault: {self.vault_file}: not UTF-8 text\n"
        self.assertEqual((result.returncode, result.stderr), (1, message))

    def test_value_from_a_file(self):
        source = os.path.join(self.home, "key.txt")
        with open(source, "w", encoding="utf-8") as handle:
            handle.write(VALUE + "\n")
        result = self.vault("set", "DEMO_TOKEN", "--no-check", "--from-file", source)
        self.assertEqual(result.stdout, "DEMO_TOKEN: added\n")
        self.assertEqual(self.received("DEMO_TOKEN"), VALUE)
        # Options are not guessed from a shorter spelling.
        self.assertEqual(self.vault("set", "DEMO_TOKEN", "--no-check", "--from", source).returncode, 2)

    def test_a_missing_or_binary_file_is_reported_in_one_line(self):
        absent = os.path.join(self.home, "absent")
        missing = self.vault("set", "DEMO_TOKEN", "--from-file", absent)
        message = f"t3vault: {absent}: No such file or directory\n"
        self.assertEqual((missing.returncode, missing.stderr), (1, message))
        binary = os.path.join(self.home, "key.bin")
        with open(binary, "wb") as handle:
            handle.write(b"\xff\xfe\x00")
        result = self.vault("set", "DEMO_TOKEN", "--from-file", binary)
        self.assertEqual(result.stdout, "DEMO_TOKEN: not stored, the value is not UTF-8 text\n")
        self.assertNotIn("Traceback", result.stderr)

    def test_closed_standard_input_is_reported_in_one_line(self):
        source = os.path.join(self.home, "key.txt")
        with open(source, "w", encoding="utf-8") as handle:
            handle.write(VALUE)

        def with_input_closed(*arguments):
            command = ["sh", "-c", 'exec "$0" "$@" <&-', sys.executable, str(SCRIPT), *arguments]
            return subprocess.run(command, capture_output=True, text=True, env=self.env, timeout=120)

        refused = with_input_closed("set", "DEMO_TOKEN", "--no-check")
        message = "No standard input. Give the value with --from-file, or run this at a terminal.\n"
        self.assertEqual((refused.returncode, refused.stderr), (1, message))
        stored = with_input_closed("set", "DEMO_TOKEN", "--no-check", "--from-file", source)
        self.assertEqual((stored.returncode, stored.stdout), (0, "DEMO_TOKEN: added\n"))
        self.assertEqual(self.received("DEMO_TOKEN"), VALUE)

    def test_a_piped_value_takes_exactly_one_name(self):
        result = self.vault("set", "DEMO_TOKEN", "OTHER_TOKEN", stdin=VALUE)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.names(), [])

    def test_writers_at_the_same_time_all_keep_their_key(self):
        count = 12
        for first_use in (True, False):
            with self.subTest(first_use=first_use):
                names = [f"TOKEN_{number}_{first_use}" for number in range(count)]
                writers = [self.start("set", name, "--no-check", stdin=f"value-of-{name}") for name in names]
                self.assertEqual([writer.wait(timeout=120) for writer in writers], [0] * count)
                self.assertEqual(sorted(set(self.names()) & set(names)), sorted(names))
                for name in (names[0], names[-1]):
                    self.assertEqual(self.received(name), f"value-of-{name}")

    def hold_vault_lock(self):
        os.makedirs(self.vault_dir, exist_ok=True)
        descriptor = os.open(self.vault_dir, os.O_RDONLY)
        self.addCleanup(os.close, descriptor)
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        return descriptor

    def test_a_write_waits_for_the_lock(self):
        self.store("DEMO_TOKEN")
        descriptor = self.hold_vault_lock()
        writer = self.start("set", "OTHER_TOKEN", "--no-check", stdin=VALUE)
        with self.assertRaises(subprocess.TimeoutExpired):
            writer.wait(timeout=1)
        self.assertEqual(self.names(), ["DEMO_TOKEN"])
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        self.assertEqual(writer.wait(timeout=120), 0)
        self.assertEqual(self.names(), ["DEMO_TOKEN", "OTHER_TOKEN"])

    def test_creating_the_vault_file_waits_for_the_lock(self):
        descriptor = self.hold_vault_lock()
        first_use = self.start("path")
        with self.assertRaises(subprocess.TimeoutExpired):
            first_use.wait(timeout=1)
        self.assertFalse(os.path.exists(self.vault_file))
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        self.assertEqual(first_use.wait(timeout=120), 0)
        self.assertTrue(os.path.exists(self.vault_file))

    def test_a_copy_left_by_a_killed_write_is_removed(self):
        self.store("DEMO_TOKEN")
        leftover = self.vault_file + ".tmp"
        with open(leftover, "w", encoding="utf-8") as handle:
            handle.write("STALE_TOKEN=stale\n")
        self.store("OTHER_TOKEN")
        self.assertFalse(os.path.exists(leftover))
        self.assertEqual(self.names(), ["DEMO_TOKEN", "OTHER_TOKEN"])


class NothingPrintedTests(VaultCase):
    def test_no_command_prints_a_value(self):
        commands = [
            (("set", "DEMO_TOKEN"), VALUE),
            (("set", "DEMO_TOKEN"), VALUE),
            (("list",), ""),
            (("check",), ""),
            (("check", "DEMO_TOKEN"), ""),
            (("path",), ""),
            (("run", "--only", "DEMO_TOKEN", "--", "true"), ""),
            (("rm", "DEMO_TOKEN"), ""),
        ]
        for arguments, stdin in commands:
            with self.subTest(arguments):
                result = self.vault(*arguments, stdin=stdin)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn(VALUE, result.stdout + result.stderr)

    def test_an_argument_that_is_not_a_name_is_refused_without_repeating_it(self):
        self.store("DEMO_TOKEN")
        attempts = [
            ("set", f"DEMO_TOKEN={VALUE}"),
            ("set", VALUE),
            ("check", VALUE),
            ("rm", VALUE),
            ("run", "--only", VALUE, "--", "true"),
            ("set", "DEMO_TOKEN\n"),
        ]
        for arguments in attempts:
            with self.subTest(arguments):
                result = self.vault(*arguments, stdin="unused")
                self.assertEqual(result.returncode, 1)
                self.assertIn("is not a valid environment variable name", result.stderr)
                self.assertNotIn(VALUE, result.stdout + result.stderr)
        self.assertEqual(self.names(), ["DEMO_TOKEN"])
        self.assertEqual(self.received("DEMO_TOKEN"), VALUE)


class PromptTests(VaultCase):
    def at_a_terminal(self, arguments, typed):
        """Run the script on a pseudo-terminal, type each value at its prompt, return (status, screen)."""
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        # A new session has no controlling terminal, so the prompt cannot reach the one running the tests.
        process = subprocess.Popen(
            [sys.executable, str(SCRIPT), *arguments],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env=self.env,
            start_new_session=True,
        )
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        os.close(slave)
        screen = ""

        def read_more():
            nonlocal screen
            if not select.select([master], [], [], 60)[0]:
                self.fail(f"the terminal went quiet after {screen!r}")
            try:
                chunk = os.read(master, 1024)
            except OSError:  # Linux reports the closed terminal as an error, macOS as end of file
                chunk = b""
            screen += chunk.decode()
            return chunk

        for prompts, value in enumerate(typed, start=1):
            while screen.count("(input hidden): ") < prompts:  # echo is off once the prompt is out
                if not read_more():
                    self.fail(f"no prompt {prompts} in {screen!r}")
            os.write(master, value.encode() + b"\n")
        while read_more():
            pass
        return process.wait(timeout=120), screen.replace("\r\n", "\n")

    def test_values_typed_at_the_hidden_prompt_are_stored_and_not_shown(self):
        typed = [VALUE, "second-value"]
        status, screen = self.at_a_terminal(["set", "DEMO_TOKEN", "OTHER_TOKEN", "--no-check"], typed)
        shown = (
            "DEMO_TOKEN (input hidden): \nDEMO_TOKEN: added\n"
            "OTHER_TOKEN (input hidden): \nOTHER_TOKEN: added\n"
        )
        self.assertEqual((status, screen), (0, shown))
        self.assertEqual(self.received("DEMO_TOKEN"), VALUE)
        self.assertEqual(self.received("OTHER_TOKEN"), "second-value")

    def test_an_empty_answer_stores_nothing_and_the_next_name_is_still_asked(self):
        status, screen = self.at_a_terminal(["set", "DEMO_TOKEN", "OTHER_TOKEN", "--no-check"], ["", VALUE])
        self.assertEqual(status, 1, screen)
        self.assertIn("DEMO_TOKEN: not stored, the value is empty\n", screen)
        self.assertEqual(self.names(), ["OTHER_TOKEN"])
        self.assertEqual(self.received("OTHER_TOKEN"), VALUE)


class RunTests(VaultCase):
    def test_values_reach_the_command_unchanged(self):
        values = ["two words", "$HOME and `date`", 'double "quotes"', "back\\slash", "a=b;c&d|e", "caf\u00e9"]
        for number, value in enumerate(values):
            with self.subTest(value):
                self.store(f"TOKEN_{number}", value)
                self.assertEqual(self.received(f"TOKEN_{number}"), value)
        # A shell that loads the file, the README's other way in, gets the same values and runs nothing.
        show = " ".join(f'"$TOKEN_{number}"' for number in range(len(values)))
        loaded = subprocess.run(
            ["sh", "-c", f'. "$0" && printf "%s\\n" {show}', self.vault_file],
            capture_output=True,
            text=True,
            env={"PATH": self.env["PATH"]},
            timeout=120,
        )
        self.assertEqual((loaded.stdout.splitlines(), loaded.stderr), (values, ""))

    def test_a_stored_value_replaces_the_one_in_the_environment(self):
        self.store("DEMO_TOKEN")
        self.assertEqual(self.received("DEMO_TOKEN", env={"DEMO_TOKEN": "from-the-shell"}), VALUE)

    def test_only_limits_the_keys_a_command_gets(self):
        for name in ("FIRST_TOKEN", "SECOND_TOKEN", "THIRD_TOKEN"):
            self.store(name)
        self.assertEqual(self.received("FIRST_TOKEN", "--only", "FIRST_TOKEN"), VALUE)
        self.assertIsNone(self.received("SECOND_TOKEN", "--only", "FIRST_TOKEN"))
        both = (("--only", "FIRST_TOKEN,SECOND_TOKEN"), ("--only", "FIRST_TOKEN", "--only", "SECOND_TOKEN"))
        for options in both:
            with self.subTest(options):
                self.assertEqual(self.received("SECOND_TOKEN", *options), VALUE)
                self.assertIsNone(self.received("THIRD_TOKEN", *options))

    def test_only_holds_back_a_stored_name_the_caller_already_has(self):
        self.store("FIRST_TOKEN")
        self.store("SECOND_TOKEN")
        shell = {"SECOND_TOKEN": "from-the-shell", "UNRELATED": "kept"}
        self.assertEqual(self.received("SECOND_TOKEN", env=shell), VALUE)
        self.assertIsNone(self.received("SECOND_TOKEN", "--only", "FIRST_TOKEN", env=shell))
        self.assertEqual(self.received("UNRELATED", "--only", "FIRST_TOKEN", env=shell), "kept")
        self.assertEqual(self.received("FIRST_TOKEN", "--only", "FIRST_TOKEN", env=shell), VALUE)

    def test_only_with_a_missing_key_runs_nothing(self):
        self.store("DEMO_TOKEN")
        marker = os.path.join(self.home, "ran")
        result = self.vault("run", "--only", "DEMO_TOKEN,MISSING_TOKEN", "--", "touch", marker)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr, "Not in the vault: MISSING_TOKEN. Nothing was run.\n")
        self.assertFalse(os.path.exists(marker))

    def test_the_command_line_after_the_command_is_left_alone(self):
        self.store("DEMO_TOKEN")
        result = self.vault("run", "--", "printf", "%s\n", "--only", "MISSING_TOKEN", "--", "tail")
        self.assertEqual(result.stdout.splitlines(), ["--only", "MISSING_TOKEN", "--", "tail"])
        without_dashes = self.vault("run", "printf", "%s\n", "--only", "MISSING_TOKEN")
        self.assertEqual(without_dashes.stdout.splitlines(), ["--only", "MISSING_TOKEN"])

    def test_exit_status_is_the_command_status(self):
        self.assertEqual(self.vault("run", "--", "sh", "-c", "exit 7").returncode, 7)
        self.assertEqual(self.vault("run", "--", "t3vault-test-no-such-command").returncode, 127)
        not_a_program = os.path.join(self.home, "data.txt")
        with open(not_a_program, "w", encoding="utf-8") as handle:
            handle.write("text\n")
        self.assertEqual(self.vault("run", "--", not_a_program).returncode, 126)
        for no_command in ((), ("--",), ("--", "")):
            with self.subTest(no_command):
                result = self.vault("run", *no_command)
                self.assertEqual((result.returncode, result.stderr[:6]), (1, "Usage:"))

    def test_names_that_change_how_programs_start_are_not_stored(self):
        for name in ("NODE_OPTIONS", "npm_config_node_options"):
            with self.subTest(name):
                result = self.vault("set", name, "--no-check", stdin=VALUE)
                self.assertEqual(result.returncode, 1)
                self.assertIn("not stored", result.stderr)
        self.assertEqual(self.names(), [])

    def test_which_names_count_as_changing_how_programs_start(self):
        refused = """
            PATH Path HOME SHELL ENV BASH_ENV PS1 PS4 PROMPT_COMMAND SHELLOPTS ZDOTDIR
            LD_PRELOAD ld_preload LD_LIBRARY_PATH DYLD_INSERT_LIBRARIES GCONV_PATH
            EDITOR VISUAL PAGER BROWSER LESSOPEN GIT_EDITOR GIT_SEQUENCE_EDITOR GIT_PAGER AWS_PAGER MANPAGER
            GIT_SSH GIT_SSH_COMMAND GIT_ASKPASS SSH_ASKPASS GIT_CONFIG_COUNT GIT_CONFIG_GLOBAL RSYNC_RSH
            PYTHONPATH PYTHONSTARTUP PYTHONWARNINGS PYTHONBREAKPOINT PYTEST_ADDOPTS
            NODE_OPTIONS NODE_PATH npm_config_node_options NPM_CONFIG_SCRIPT_SHELL BUN_OPTIONS
            PERL5OPT PERL5LIB RUBYOPT RUBYLIB JAVA_TOOL_OPTIONS _JAVA_OPTIONS JAVA_OPTS MAVEN_OPTS CLASSPATH
            MAKEFLAGS GOFLAGS RUSTFLAGS CFLAGS TAR_OPTIONS RUSTC_WRAPPER
        """.split()
        stored = """
            OPENAI_API_KEY ANTHROPIC_API_KEY GEMINI_API_KEY HF_TOKEN GITHUB_TOKEN GIT_TOKEN NPM_TOKEN
            AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN GOOGLE_APPLICATION_CREDENTIALS
            DATABASE_URL REDIS_URL SENTRY_DSN STRIPE_WEBHOOK_SECRET TWILIO_ACCOUNT_SID SLACK_BOT_TOKEN
            PAGERDUTY_API_KEY PYTHONANYWHERE_API_TOKEN OPENAI_BASE_URL OPENAI_ORG_ID SSH_PASSWORD
            PRIVATE_KEY_PATH DOCKER_PASSWORD PYPI_TOKEN CLOUDFLARE_API_TOKEN OPTIMIZELY_SDK_KEY
        """.split()
        self.assertEqual([name for name in refused if not script.refused(name)], [])
        self.assertEqual([name for name in stored if script.refused(name)], [])

    def test_such_names_written_into_the_file_by_hand_are_not_passed_on(self):
        self.write_vault_file(
            "PATH=/t3vault-test-nowhere\n"
            "NODE_OPTIONS=--require=/t3vault-test-nowhere.js\n"
            "LD_PRELOAD=/t3vault-test-nowhere.so\n"
            f"DEMO_TOKEN={VALUE}\n"
        )
        report = 'echo "$DEMO_TOKEN|${NODE_OPTIONS:-unset}|${LD_PRELOAD:-unset}"'
        result = self.vault("run", "--", "sh", "-c", report)
        self.assertEqual(result.stdout, f"{VALUE}|unset|unset\n")
        for name in ("PATH", "NODE_OPTIONS", "LD_PRELOAD"):
            self.assertIn(f"t3vault: {name} is in the vault file but is not passed on.", result.stderr)
        # The caller's own PATH is left in place, with and without --only.
        self.assertEqual(self.received("DEMO_TOKEN", "--only", "DEMO_TOKEN"), VALUE)
        self.assertEqual(self.received("PATH", "--only", "DEMO_TOKEN"), self.env["PATH"])


class CommandLineTests(VaultCase):
    def test_the_script_runs_from_its_first_line(self):
        self.assertTrue(os.access(SCRIPT, os.X_OK))
        with open(SCRIPT, encoding="utf-8") as handle:
            self.assertEqual(handle.readline(), "#!/usr/bin/python3\n")
        try:
            new_enough = subprocess.run(
                ["/usr/bin/python3", "-c", "import sys; sys.exit(sys.version_info < (3, 9))"], timeout=120
            )
        except OSError:
            self.skipTest("there is no /usr/bin/python3 here")
        if new_enough.returncode:
            self.skipTest("/usr/bin/python3 is older than 3.9")
        command = [str(SCRIPT), "--version"]
        result = subprocess.run(command, capture_output=True, text=True, env=self.env, timeout=120)
        self.assertEqual((result.stdout, result.stderr), (f"t3vault {script.__version__}\n", ""))

    def test_version_and_help_do_not_create_a_vault(self):
        self.assertEqual(self.vault("--version").stdout, f"t3vault {script.__version__}\n")
        usage = self.vault("--help").stdout
        for command in ("set", "list", "check", "rm", "run", "path"):
            self.assertIn(f"t3vault {command}", usage)
        self.assertFalse(os.path.exists(self.vault_dir))

    def test_set_checks_a_known_key_and_survives_a_dead_network(self):
        result = self.vault("set", "OPENAI_API_KEY", stdin=VALUE)
        self.assertEqual(result.stdout, "OPENAI_API_KEY: added\nOPENAI_API_KEY: could not verify: URLError\n")
        self.assertEqual(result.returncode, 0)

    def test_set_without_check_asks_no_provider(self):
        result = self.vault("set", "OPENAI_API_KEY", "--no-check", stdin=VALUE)
        self.assertEqual(result.stdout, "OPENAI_API_KEY: added\n")

    def test_check_of_a_missing_key_fails(self):
        result = self.vault("check", "MISSING_TOKEN")
        self.assertEqual(result.stdout, "MISSING_TOKEN: not in the vault\n")
        self.assertEqual(result.returncode, 1)


class FakeResponse:
    def __init__(self, status):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exception):
        return False


class ProviderCheckTests(unittest.TestCase):
    def answer(self, outcome):
        """Make the next check get `outcome`: a status code, or an exception to raise."""
        effect = outcome if isinstance(outcome, Exception) else None
        response = FakeResponse(outcome) if effect is None else None
        opener = urllib.request.OpenerDirector
        patcher = mock.patch.object(opener, "open", side_effect=effect, return_value=response)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def http_error(self, status):
        return urllib.error.HTTPError("https://provider.invalid", status, "status", {}, io.BytesIO())

    def test_status_decides_the_verdict(self):
        verdicts = {200: True, 400: False, 401: False, 403: False, 302: None, 429: None, 500: None}
        for status, works in verdicts.items():
            with self.subTest(status):
                self.answer(status if status == 200 else self.http_error(status))
                self.assertIs(script.check("OPENAI_API_KEY", VALUE)[0], works)

    def test_only_a_rejected_key_fails_the_check_command(self):
        stored = mock.patch.object(script, "entries", return_value={"OPENAI_API_KEY": VALUE})
        for outcome, status in ((200, 0), (self.http_error(401), 1), (self.http_error(500), 0)):
            with self.subTest(outcome), stored, contextlib.redirect_stdout(io.StringIO()):
                self.answer(outcome)
                self.assertEqual(script.command_check([]), status)

    def test_an_unreachable_provider_is_not_a_verdict(self):
        self.answer(urllib.error.URLError("unreachable"))
        self.assertEqual(script.check("OPENAI_API_KEY", VALUE), (None, "could not verify: URLError"))

    def test_a_name_without_an_endpoint_sends_nothing(self):
        opened = self.answer(200)
        works, detail = script.check("SOME_OTHER_TOKEN", VALUE)
        self.assertIsNone(works)
        self.assertIn("not checked", detail)
        opened.assert_not_called()

    def test_the_key_goes_to_its_own_provider_over_https(self):
        opened = self.answer(200)
        for name, (url, _) in script.CHECKS.items():
            with self.subTest(name):
                self.assertTrue(url.startswith("https://"))
                script.check(name, VALUE)
                request = opened.call_args[0][0]
                self.assertEqual(request.full_url, url)
                self.assertIn(VALUE, " ".join(request.headers.values()))
                self.assertNotIn(VALUE, request.full_url)

    def test_no_message_from_a_check_contains_the_key(self):
        for outcome in (200, self.http_error(401), self.http_error(302), ValueError(VALUE)):
            with self.subTest(outcome):
                self.answer(outcome)
                self.assertNotIn(VALUE, script.check("OPENAI_API_KEY", VALUE)[1])


class RedirectTests(unittest.TestCase):
    """A provider that answers with a redirect must not have the key sent on to the new address."""

    def serve(self, handler):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}/"

    def test_a_redirect_is_not_followed(self):
        seen_by_target = []

        class Target(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen_by_target.append(self.headers.get("Authorization"))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *arguments):
                pass

        target_url = self.serve(Target)

        class Redirecting(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", target_url)
                self.end_headers()

            def log_message(self, *arguments):
                pass

        first_url = self.serve(Redirecting)
        local_only = mock.patch.dict(os.environ, {"no_proxy": "*"})
        provider = mock.patch.dict(script.CHECKS, {"LOCAL_TEST_TOKEN": (first_url, script.bearer)})
        with local_only, provider:
            verdict = script.check("LOCAL_TEST_TOKEN", VALUE)
            self.assertEqual(seen_by_target, [])
            # The control: Python's default opener follows the same redirect, key included.
            request = urllib.request.Request(first_url, headers=script.bearer("control-request"))
            urllib.request.urlopen(request, timeout=15).close()
        self.assertEqual(verdict, (None, "could not verify: HTTP 302"))
        self.assertEqual(seen_by_target, ["Bearer control-request"])


if __name__ == "__main__":
    unittest.main()
