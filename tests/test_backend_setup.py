"""首次设置回归；真实 Windows 联调通过 EVOLINGUA_RUN_SETUP_E2E=1 启用。"""

from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

import windows_launcher


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name == "nt", "Windows launcher")
class BackendSetupTests(unittest.TestCase):
    def test_missing_dependencies_does_not_register_a_launcher(self):
        with patch("windows_launcher.importlib.import_module",
                   side_effect=ModuleNotFoundError(name="fastapi")), \
                patch("winreg.CreateKey") as register:
            with self.assertRaisesRegex(RuntimeError, "pip install"):
                windows_launcher.register_launcher("a" * 32)
            register.assert_not_called()

    def test_invalid_id_can_be_corrected_in_the_same_setup_session(self):
        with patch("builtins.input", side_effect=["invalid", "a" * 32]), \
                patch("windows_launcher.register_launcher", side_effect=[ValueError("无效 ID"), None]) as register, \
                patch.object(sys, "argv", ["windows_launcher.py"]), \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(windows_launcher.main(), 0)
        self.assertEqual(register.call_count, 2)
        self.assertIn("重新输入", output.getvalue())
        self.assertIn("设置完成", output.getvalue())

    @unittest.skipUnless(os.environ.get("EVOLINGUA_RUN_SETUP_E2E") == "1",
                         "Set EVOLINGUA_RUN_SETUP_E2E=1 for isolated Edge and Windows registration")
    def test_first_setup_script_then_windows_launch_and_authorized_dashboard(self):
        import winreg
        from playwright.sync_api import sync_playwright, expect

        scheme = "evolingua-setup-test-" + uuid.uuid4().hex
        uri = scheme + "://start"
        registry = rf"Software\Classes\{scheme}"
        with tempfile.TemporaryDirectory(prefix="evolingua first setup ") as directory:
            base = Path(directory)
            project = base / "extension with spaces"
            project.mkdir()
            backend = project / "backend"
            backend.mkdir()
            for name in ("manifest.json", "background.js", "core.js", "content.js", "dashboard.html", "dashboard.js",
                         "popup.html", "popup.js", "ui.css", "README.md", "setup_backend_launcher.cmd",
                         "install_backend.py", "windows_launcher.py"):
                shutil.copy2(ROOT / name, project / name)
            for path in (ROOT / "backend").glob("*.py"):
                shutil.copy2(path, backend / path.name)
            shutil.copy2(ROOT / "backend" / "requirements.txt", backend / "requirements.txt")

            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                port = listener.getsockname()[1]
            for name in ("background.js", "dashboard.js"):
                path = project / name
                text = path.read_text(encoding="utf-8")
                path.write_text(text.replace("http://127.0.0.1:8765", f"http://127.0.0.1:{port}"),
                                encoding="utf-8")
            path = backend / "service.py"
            text = path.read_text(encoding="utf-8")
            self.assertEqual(text.count("PORT = 8765"), 1)
            path.write_text(text.replace("PORT = 8765", f"PORT = {port}"), encoding="utf-8")
            path = project / "dashboard.html"
            path.write_text(path.read_text(encoding="utf-8").replace(windows_launcher.START_URI, uri),
                            encoding="utf-8")
            stop = base / "stop"
            path = project / "windows_launcher.py"
            text = path.read_text(encoding="utf-8")
            text = text.replace('SCHEME = "evolingua-local"',
                                f'os.environ["LOCALAPPDATA"] = {str(base)!r}\nSCHEME = "{scheme}"')
            # Limit the lifetime of the copied test backend, including failed test runs.
            watchdog = f'''
if __name__ == "__main__" and "--start" in sys.argv:
    import threading
    import time
    def stop_test_backend():
        deadline = time.monotonic() + 35
        while not Path({str(stop)!r}).exists() and time.monotonic() < deadline:
            time.sleep(.05)
        os._exit(0)
    threading.Thread(target=stop_test_backend, daemon=True).start()

'''
            text = text.replace('if __name__ == "__main__":', watchdog + 'if __name__ == "__main__":')
            path.write_text(text, encoding="utf-8")
            with self.assertRaises(FileNotFoundError):
                winreg.OpenKey(winreg.HKEY_CURRENT_USER, registry)

            try:
                with sync_playwright() as p:
                    edge = Path(os.environ.get("BROWSER_EXECUTABLE", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"))
                    options = {"executable_path": str(edge)} if edge.is_file() else {"channel": "msedge"}
                    browser = p.chromium.launch_persistent_context(
                        str(base / "edge-profile"), **options, headless=True,
                        args=[f"--disable-extensions-except={project}", f"--load-extension={project}"],
                    )
                    try:
                        worker = browser.service_workers[0] if browser.service_workers else browser.wait_for_event("serviceworker")
                        origin = "chrome-extension://" + worker.url.split("/")[2]
                        page = browser.new_page()
                        errors = []
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        page.goto(origin + "/dashboard.html#connection")
                        expect(page.locator("#backendSetup")).to_have_attribute("open", "")
                        expect(page.locator("#backendStatus")).to_contain_text("未连接")
                        copied_id = page.locator("#backendExtensionId").input_value()
                        self.assertEqual(copied_id, origin.split("://")[1])
                        page.locator("#copyExtensionId").click()
                        expect(page.locator("#backendSetupFeedback")).to_contain_text("已复制")

                        environment = os.environ | {
                            "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"],
                            "PYTHONDONTWRITEBYTECODE": "1",
                        }
                        setup = subprocess.run(
                            [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c",
                             str(project / "setup_backend_launcher.cmd")],
                            input="invalid\n" + copied_id + "\n\n", capture_output=True,
                            text=True, encoding="utf-8", errors="replace", cwd=project,
                            env=environment, timeout=120, creationflags=subprocess.CREATE_NO_WINDOW,
                        )
                        self.assertEqual(setup.returncode, 0, setup.stdout + setup.stderr)
                        self.assertIn("重新输入", setup.stdout)
                        self.assertIn("设置完成", setup.stdout)
                        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, registry + r"\shell\open\command") as key:
                            command = winreg.QueryValueEx(key, "")[0]
                        self.assertIn(str(project / "windows_launcher.py"), command)
                        self.assertIn(origin, command)

                        page.locator("#startBackend").click()
                        expect(page.locator("#startBackend")).to_have_attribute("aria-disabled", "true")
                        # Headless Edge cannot confirm the Windows open-application dialog.
                        os.startfile(uri)
                        expect(page.locator("#backendStatus")).to_have_text("本机后端已连接。", timeout=12000)
                        page.goto(origin + "/dashboard.html#preferences")
                        expect(page.locator("#preferenceStatus")).to_have_text("暂无术语。")
                        self.assertTrue((base / "EvoLingua" / "cache.sqlite3").is_file())
                        self.assertEqual(errors, [])
                    finally:
                        browser.close()
            finally:
                stop.touch()
                for suffix in (r"\shell\open\command", r"\shell\open", r"\shell", ""):
                    try:
                        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, registry + suffix)
                    except FileNotFoundError:
                        pass
                # Await release of the copied test files before TemporaryDirectory cleanup.
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    with socket.socket() as check:
                        if check.connect_ex(("127.0.0.1", port)) != 0:
                            break
                    time.sleep(.1)
                time.sleep(.1)


if __name__ == "__main__":
    unittest.main()
