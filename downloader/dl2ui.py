# -*- coding: utf-8 -*-
"""打开 dl2 下载管理中心（本机 dl2d 提供的 SoybeanAdmin 界面）。"""
from pathlib import Path
import subprocess
import sys
import time
import urllib.request
import webbrowser

HERE = Path(__file__).resolve().parent


def _healthy(port=8765):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=0.6) as r:
            return r.status == 200
    except Exception:
        return False


def open_dashboard(port=8765):
    url = f"http://127.0.0.1:{port}/"
    for env in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        import os
        base = os.environ.get(env)
        if base:
            exe = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if exe.is_file():
                subprocess.Popen([str(exe), f"--app={url}", "--window-size=1440,980"])
                return
    webbrowser.open(url)


if __name__ == "__main__":
    if not _healthy():
        pyw = Path(sys.executable).with_name("pythonw.exe")
        exe = str(pyw if pyw.exists() else sys.executable)
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen([exe, str(HERE / "dl2d.py")], cwd=str(HERE), creationflags=flags)
        for _ in range(30):
            time.sleep(0.2)
            if _healthy():
                break
    open_dashboard()
