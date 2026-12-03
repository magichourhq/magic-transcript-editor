"""Explicit installer/browser selection with real harmless local executables.

No shared browser, display, server socket, model, installation or signal is used.
Dummy child processes write their argv and exit; each is waited to completion.
"""

import ast
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from magic_transcript_editor import server


ROOT = Path(__file__).resolve().parents[1]


def installer_functions():
    """Load the actual embedded installer functions without running its CLI."""
    source = (ROOT / "install.sh").read_text().split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
    tree = ast.parse(source, filename="install.sh:embedded-python")
    functions = [node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom, ast.FunctionDef))]
    namespace = {}
    exec(compile(ast.Module(body=functions, type_ignores=[]), "install.sh:embedded-python", "exec"), namespace)
    return namespace


class InstalledBrowserTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="mte-browser-selection-")
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.output = self.directory / "actual-browser-argv.json"
        self.children = []
        self.addCleanup(self.wait_children)
        self.installer = installer_functions()

    def wait_children(self):
        for child in self.children:
            self.assertEqual(child.wait(timeout=5), 0)

    def executable(self, name="browser's $(touch SHOULD_NOT_EXIST) ; local", output=None):
        path = self.directory / name
        path.write_text(
            "#!" + sys.executable + "\n"
            "import json, os, sys, time\n"
            "from pathlib import Path\n"
            "Path(" + repr(str(output or self.output)) + ").write_text("
            "json.dumps({'argv': sys.argv, 'cwd': os.getcwd()}))\n"
            "time.sleep(0.08)\n"
        )
        path.chmod(0o700)
        return path

    def actual_open(self, url, executable):
        real_popen = subprocess.Popen

        def launch(arguments, **kwargs):
            self.assertNotIn("shell", kwargs)
            child = real_popen(arguments, **kwargs)
            self.children.append(child)
            return child

        with patch.object(server.webbrowser.subprocess, "Popen", side_effect=launch):
            result = server.open_browser(url, executable)
        self.wait_children()
        self.children.clear()
        return result, json.loads(self.output.read_text())

    def main_stubs(self, stack):
        app = SimpleNamespace(root=self.directory / "unused-data", jobs=SimpleNamespace(stop=Mock()))
        local = SimpleNamespace(server_port=49123, serve_forever=Mock(), server_close=Mock())
        editor = stack.enter_context(patch.object(server, "EditorApp", return_value=app))
        stack.enter_context(patch.object(server, "LocalServer", return_value=local))
        stack.enter_context(patch.object(server, "atomic_json"))
        stack.enter_context(patch.object(server.signal, "signal"))
        stack.enter_context(redirect_stdout(io.StringIO()))
        return editor, app, local

    def test_explicit_path_and_url_are_literal_actual_process_arguments(self):
        path = self.executable()
        url = "http://127.0.0.1:8765/?caption=two words&name='A';$(touch SHOULD_NOT_EXIST)"
        selected = server.resolve_browser(str(path))
        result, observed = self.actual_open(url, selected)
        self.assertTrue(result)
        self.assertEqual(observed["argv"], [str(path), url])
        self.assertFalse((self.directory / "SHOULD_NOT_EXIST").exists())
        self.assertFalse((ROOT / "SHOULD_NOT_EXIST").exists())

    def test_symlink_dispatch_name_is_preserved_and_actually_invoked(self):
        target = self.executable("browser-dispatch-target")
        link = self.directory / "chromium via symlink"
        link.symlink_to(target)
        selected = server.resolve_browser(str(link))
        self.assertEqual(selected, str(link))
        self.assertNotEqual(selected, str(target))
        _, observed = self.actual_open("http://127.0.0.1:8765/", selected)
        self.assertEqual(observed["argv"][0], str(link))

    def test_command_lookup_and_relative_path_become_absolute(self):
        path = self.executable("local-browser")
        with patch.dict(os.environ, {"PATH": str(self.directory)}):
            self.assertEqual(server.resolve_browser("local-browser"), str(path))
        relative = os.path.relpath(path, ROOT)
        self.assertEqual(server.resolve_browser(relative), str(path))

    def test_missing_nonexecutable_or_argument_string_is_refused(self):
        path = self.executable("disabled-browser")
        path.chmod(0o600)
        for candidate in (str(path), str(self.directory / "missing"), sys.executable + " --unexpected"):
            with self.subTest(candidate=candidate), self.assertRaises(ValueError):
                server.resolve_browser(candidate)
        self.assertFalse(self.output.exists())

    def test_missing_browser_main_refuses_before_app_or_server_creation(self):
        with ExitStack() as stack:
            editor, _, _ = self.main_stubs(stack)
            stack.enter_context(redirect_stderr(io.StringIO()))
            with self.assertRaises(SystemExit) as error:
                server.main(["--browser", str(self.directory / "missing")])
            self.assertEqual(error.exception.code, 2)
            editor.assert_not_called()

    def test_no_browser_overrides_missing_explicit_selection(self):
        with ExitStack() as stack:
            _, app, local = self.main_stubs(stack)
            opener = stack.enter_context(patch.object(server, "open_browser", side_effect=AssertionError("must not launch")))
            resolver = stack.enter_context(patch.object(server, "resolve_browser", side_effect=AssertionError("must not validate")))
            server.main(["--browser", str(self.directory / "missing"), "--no-browser"])
            opener.assert_not_called()
            resolver.assert_not_called()
            local.serve_forever.assert_called_once()
            local.server_close.assert_called_once()
            app.jobs.stop.assert_called_once()

    def test_main_actually_invokes_selected_dummy_and_keeps_default_unused(self):
        path = self.executable("main browser's literal selection")
        real_popen = subprocess.Popen

        def launch(arguments, **kwargs):
            self.assertNotIn("shell", kwargs)
            child = real_popen(arguments, **kwargs)
            self.children.append(child)
            return child

        with ExitStack() as stack:
            _, _, local = self.main_stubs(stack)
            stack.enter_context(patch.object(server.webbrowser.subprocess, "Popen", side_effect=launch))
            stack.enter_context(patch.object(server.webbrowser, "open", side_effect=AssertionError("no default fallback")))
            server.main(["--browser", str(path)])
            local.serve_forever.assert_called_once()
        self.wait_children()
        self.children.clear()
        self.assertEqual(json.loads(self.output.read_text())["argv"], [str(path), "http://127.0.0.1:49123"])

    def test_main_failed_browser_launch_keeps_local_editor_usable(self):
        path = self.executable("selected-but-not-opened")
        with ExitStack() as stack:
            _, app, local = self.main_stubs(stack)
            opener = stack.enter_context(patch.object(server, "open_browser", return_value=False))
            server.main(["--browser", str(path)])
            opener.assert_called_once_with("http://127.0.0.1:49123", str(path))
            local.serve_forever.assert_called_once()
            local.server_close.assert_called_once()
            app.jobs.stop.assert_called_once()

    def test_explicit_launch_failure_does_not_fall_back_to_default(self):
        controller = SimpleNamespace(open=Mock(return_value=False))
        with patch.object(server.webbrowser, "BackgroundBrowser", return_value=controller) as explicit, \
             patch.object(server.webbrowser, "open", side_effect=AssertionError("no fallback")):
            self.assertFalse(server.open_browser("http://127.0.0.1:8765/", "/literal/browser"))
        explicit.assert_called_once_with(["/literal/browser", "%s"])
        controller.open.assert_called_once_with("http://127.0.0.1:8765/")

    def test_default_browser_behavior_is_preserved_without_explicit_selection(self):
        with patch.object(server.webbrowser, "open", return_value=True) as default, \
             patch.object(server.webbrowser, "BackgroundBrowser", side_effect=AssertionError("no explicit selection")):
            self.assertTrue(server.open_browser("http://127.0.0.1:8765/"))
        default.assert_called_once_with("http://127.0.0.1:8765/")

    def test_installer_prerequisite_retains_absolute_symlink_without_launching(self):
        target = self.executable("installer-browser-target")
        link = self.directory / "installer browser's symlink"
        link.symlink_to(target)
        versions = self.installer["prerequisites"](os.path.relpath(link, ROOT))
        self.assertEqual(versions["browser"]["path"], str(link))
        self.assertTrue(versions["browser"]["selected_for_startup"])
        self.assertFalse(versions["browser"]["launched_by_installer"])
        self.assertEqual(versions["browser"]["launcher_argument"], "--browser")
        self.assertFalse(self.output.exists())

    def test_installer_missing_browser_refuses_before_copy_or_launch(self):
        with self.assertRaisesRegex(ValueError, "browser must already be installed"):
            self.installer["prerequisites"](str(self.directory / "missing"))
        self.assertFalse(self.output.exists())

    def test_real_generated_launcher_preserves_quoted_paths_and_extra_arguments(self):
        prefix = self.directory / "install's $(touch SHOULD_NOT_EXIST) ; directory"
        (prefix / "app").mkdir(parents=True)
        python = self.executable("python's $(touch SHOULD_NOT_EXIST) ; recorder")
        browser = self.directory / "browser's $(touch SHOULD_NOT_EXIST) ; selected"
        launcher = prefix / "magic-transcript-editor"
        launcher.write_text(self.installer["launcher_script"](prefix, python, browser))
        launcher.chmod(0o700)
        extra = ["--no-browser", "--port", "8766", "literal quote's $(touch SHOULD_NOT_EXIST)"]
        completed = subprocess.run([str(launcher), *extra], capture_output=True, text=True, timeout=5)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        observed = json.loads(self.output.read_text())
        self.assertEqual(observed["argv"], [str(python), "-m", "magic_transcript_editor", "--model-pack",
                         str(prefix / "model-pack"), "--data-dir", str(prefix / "data"), "--browser", str(browser), *extra])
        self.assertEqual(observed["cwd"], str(prefix / "app"))
        self.assertFalse((prefix / "app" / "SHOULD_NOT_EXIST").exists())


if __name__ == "__main__":
    unittest.main()
