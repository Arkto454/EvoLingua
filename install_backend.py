"""Prepare an isolated backend environment and configure its Windows launcher."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parent
ENVIRONMENT = ROOT / ".venv"
PYTHON = ENVIRONMENT / "Scripts" / "python.exe"
REQUIREMENTS = ROOT / "backend" / "requirements.txt"


def dependencies_ready() -> bool:
    expected = {}
    for line in REQUIREMENTS.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            name, version = line.split("==", 1)
            expected[name] = version
    check = (
        "import importlib.metadata as m,json,sys; "
        "expected=json.loads(sys.argv[1]); "
        "sys.exit(0 if all(m.version(k)==v for k,v in expected.items()) else 1)"
    )
    return subprocess.run(
        [str(PYTHON), "-B", "-c", check, json.dumps(expected)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
    ).returncode == 0


def main() -> int:
    parser = argparse.ArgumentParser(description="安装并配置 EvoLingua 本机后端")
    parser.add_argument("--prepare-only", action="store_true", help="只准备环境，不注册启动入口")
    args = parser.parse_args()
    if os.name != "nt":
        print("此安装入口适用于 Windows。其他系统请参阅 README.md。")
        return 1
    if sys.version_info < (3, 10):
        print("需要 Python 3.10 或以上。安装新版 Python 后重新运行。")
        return 1
    try:
        if not PYTHON.is_file():
            print("正在创建项目专用环境；不会更改系统 Python 的依赖。", flush=True)
            subprocess.run([sys.executable, "-m", "venv", str(ENVIRONMENT)], check=True)
        if not dependencies_ready():
            print("正在安装后端依赖，首次安装需要联网，请等待。", flush=True)
            subprocess.run(
                [str(PYTHON), "-m", "pip", "install", "--disable-pip-version-check",
                 "-r", str(REQUIREMENTS)], check=True,
            )
        subprocess.run(
            [str(PYTHON), "-B", "-c", "import backend.service; print('后端依赖已准备完成。')"],
            cwd=ROOT, check=True,
        )
        if args.prepare_only:
            return 0
        print("请在阅读工作台的模型连接页复制扩展 ID，然后按下方提示粘贴。", flush=True)
        return subprocess.call(
            [str(PYTHON), "-B", "-X", "utf8", str(ROOT / "windows_launcher.py")], cwd=ROOT,
        )
    except subprocess.CalledProcessError:
        print("安装未完成。请查看上方错误，确认网络和 Python 安装后重新运行。")
        return 1
    except OSError as error:
        print(f"无法准备后端：{error}")
        return 1
    except KeyboardInterrupt:
        print("已取消设置；再次运行可继续。")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
