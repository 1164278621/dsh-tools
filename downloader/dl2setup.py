# -*- coding: utf-8 -*-
"""生成 dl2 浏览器扩展的本地配置/图标，并把托盘助手设为开机启动。"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
for _lib in (HERE / "pylibs2", HERE / "pylibs"):
    if _lib.is_dir():
        sys.path.insert(0, str(_lib))

from PIL import Image, ImageDraw
from dl2d import DEFAULT_PORT, load_or_create_token


def make_icons(ext):
    out = ext / "icons"
    out.mkdir(exist_ok=True)
    for size in (16, 32, 48, 128):
        s = size * 4
        img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse((s * 0.04, s * 0.04, s * 0.96, s * 0.96), fill="#0067c0")
        d.polygon([(s * 0.5, s * 0.8), (s * 0.78, s * 0.5), (s * 0.58, s * 0.5),
                   (s * 0.58, s * 0.2), (s * 0.42, s * 0.2), (s * 0.42, s * 0.5),
                   (s * 0.22, s * 0.5)], fill="white")
        img.resize((size, size), Image.Resampling.LANCZOS).save(out / f"{size}.png")


def install_startup():
    startup = Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Startup"
    lnk = startup / "dl2 下载助手.lnk"
    pyw = Path(sys.executable).with_name("pythonw.exe")
    if not pyw.exists():
        raise FileNotFoundError(f"没有 pythonw.exe：{pyw}")
    ps = (
        "$ws=New-Object -ComObject WScript.Shell;"
        f"$sc=$ws.CreateShortcut('{str(lnk)}');"
        f"$sc.TargetPath='{str(pyw)}';"
        f"$sc.Arguments='\"{str(HERE / 'dl2d.py')}\"';"
        f"$sc.WorkingDirectory='{str(HERE)}';"
        "$sc.Description='dl2 下载助手：浏览器接管与右下角进度';"
        "$sc.WindowStyle=7;$sc.Save()"
    )
    subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                    "-Command", ps], check=True)
    return str(lnk)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--startup", action="store_true", help="写开机启动快捷方式")
    a = ap.parse_args()
    ext = HERE / "dl2ext"
    token = load_or_create_token()
    cfg = {"api": f"http://127.0.0.1:{DEFAULT_PORT}", "token": token}
    (ext / "config.js").write_text("self.DL2_CONFIG = " + json.dumps(cfg) + ";\n", encoding="utf-8")
    make_icons(ext)
    print(f"扩展目录：{ext}")
    print(f"本地接口：{cfg['api']}")
    if a.startup:
        print("开机启动：" + install_startup())


if __name__ == "__main__":
    main()
