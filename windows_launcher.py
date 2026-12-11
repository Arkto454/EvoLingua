"""Register and handle EvoLingua's Windows backend launch link."""

from contextlib import redirect_stderr, redirect_stdout
import importlib
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import traceback


SCHEME = "evolingua-local"
START_URI = f"{SCHEME}://start"
PROTOCOL_KEY = rf"Software\Classes\{SCHEME}"
PROJECT_ROOT = Path(__file__).resolve().parent


def register_launcher(extension_id: str) -> None:
    import winreg

    if not re.fullmatch(r"[a-p]{32}", extension_id):
        raise ValueError("扩展 ID 必须是 Edge 扩展页面显示的 32 位 ID。")
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if not pythonw.is_file():
        raise FileNotFoundError(f"当前 Python 安装缺少 {pythonw.name}。")
    try:
        importlib.import_module("backend.service")
    except ImportError as error:
        install_command = subprocess.list2cmdline([
            sys.executable, "-m", "pip", "install", "-r",
            str(PROJECT_ROOT / "backend" / "requirements.txt"),
        ])
        raise RuntimeError(
            f"当前 Python 无法加载后端依赖（{error.name}）。\n"
            f"请运行以下命令后重新设置：\n{install_command}"
        ) from error
    origin = f"chrome-extension://{extension_id}"
    command = subprocess.list2cmdline(
        [str(pythonw), "-B", str(Path(__file__).resolve()), "--start", origin],
    ) + ' "%1"'

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, PROTOCOL_KEY) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "URL:EvoLingua Local Backend")
        winreg.SetValueEx(key, "URL Protocol", 0, winreg.REG_SZ, "")
        with winreg.CreateKey(key, r"shell\open\command") as command_key:
            winreg.SetValueEx(command_key, "", 0, winreg.REG_SZ, command)


def start_backend(origin: str, uri: str) -> int:
    if uri not in (START_URI, START_URI + "/") or not re.fullmatch(r"chrome-extension://[a-p]{32}", origin):
        return 2

    local_data = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
    data_dir = Path(local_data) / "EvoLingua"
    data_dir.mkdir(parents=True, exist_ok=True)
    logfile = data_dir / "backend-start.log"
    with logfile.open("a", encoding="utf-8", buffering=1) as log, redirect_stdout(log), redirect_stderr(log):
        os.chdir(PROJECT_ROOT)
        os.environ["EVOLINGUA_EXTENSION_ORIGIN"] = origin
        try:
            import uvicorn
            from backend.service import HOST, PORT, app

            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                try:
                    listener.bind((HOST, PORT))
                except OSError as error:
                    print(f"Unable to bind {HOST}:{PORT}: {error}")
                    return 1
                config = uvicorn.Config(app, host=HOST, port=PORT, access_log=False, use_colors=False)
                uvicorn.Server(config).run(sockets=[listener])
        except Exception:
            traceback.print_exc()
            return 1
    return 0


def main() -> int:
    if len(sys.argv) == 4 and sys.argv[1] == "--start":
        return start_backend(sys.argv[2], sys.argv[3])
    if len(sys.argv) != 1:
        return 2

    print("在 Dashboard → 模型连接 → 首次使用中点击“复制扩展 ID”。")
    print(f"本次使用的 Python：{sys.executable}")
    while True:
        try:
            extension_id = input("粘贴扩展 ID 并回车（留空取消）：").strip()
            if not extension_id:
                return 0
            register_launcher(extension_id)
            break
        except (EOFError, KeyboardInterrupt):
            return 1
        except ValueError as error:
            print(f"{error} 请重新输入，或留空取消。")
        except (RuntimeError, OSError) as error:
            print(f"设置未完成：{error}")
            return 1
    print("设置完成。现在可以在 Dashboard 的「模型连接」页启动本机后端。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
