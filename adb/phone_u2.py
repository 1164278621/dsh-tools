# -*- coding: utf-8 -*-
r"""phone_u2.py -- Android UI front-end built on uiautomator2 (replaces phone.ps1/droid.ps1).

用法（需要 uiautomator2 + adbutils，已放在 tools\pylibs / pylibs2）：
  tools\py.cmd tools\脚本\phone_u2.py devices
  tools\py.cmd tools\脚本\phone_u2.py shot [out.png]
  tools\py.cmd tools\脚本\phone_u2.py dump [out.xml]
  tools\py.cmd tools\脚本\phone_u2.py tap "文字"
  tools\py.cmd tools\脚本\phone_u2.py scroll 2
  tools\py.cmd tools\脚本\phone_u2.py cleanup
多设备时用环境变量 ANDROID_SERIAL 或 --serial 指定。
"""
import os
import sys
import time


def out(*a):
    print(*a, flush=True)


def get_serial(argv):
    serial = os.environ.get("ANDROID_SERIAL", "")
    rest = []
    i = 0
    while i < len(argv):
        if argv[i] == "--serial" and i + 1 < len(argv):
            serial = argv[i + 1]
            i += 2
            continue
        rest.append(argv[i])
        i += 1
    return serial, rest


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    import adbutils
    import uiautomator2 as u2

    serial, args = get_serial(sys.argv[2:])
    cmd = sys.argv[1].lower()
    try:
        if cmd == "devices":
            ds = adbutils.adb.device_list()
            if not ds:
                out("(no devices)")
                return 0
            for d in ds:
                out(d.serial, getattr(d, "state", "device"))
            return 0
        if cmd == "cleanup":
            for d in adbutils.adb.device_list():
                d.shell("rm -rf /data/local/tmp/droid")
            out("cleaned")
            return 0
        d = u2.connect(serial) if serial else u2.connect()
        if cmd == "shot":
            path = args[0] if args else os.path.join("截图", "shot-%s.png" % time.strftime("%m%d-%H%M%S"))
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            d.screenshot(path)
            out("saved:", path)
            return 0
        if cmd == "dump":
            xml = d.dump_hierarchy()
            if args:
                os.makedirs(os.path.dirname(os.path.abspath(args[0])), exist_ok=True)
                with open(args[0], "w", encoding="utf-8") as f:
                    f.write(xml)
                out("xml:", args[0])
            # 列出可交互元素：有 text / content-desc 的节点 + bounds
            import xml.etree.ElementTree as ET
            root = ET.fromstring(xml)
            for n in root.iter("node"):
                t = n.attrib.get("text") or n.attrib.get("content-desc") or ""
                if t.strip():
                    out("%-30s %s" % (t.strip()[:30], n.attrib.get("bounds", "")))
            return 0
        if cmd == "tap":
            if not args:
                out("usage: phone_u2.py tap <text>")
                return 2
            text = args[0]
            el = d(text=text)
            if not el.exists:
                el = d(description=text)
            if not el.exists:
                out("not found:", text)
                return 1
            el.click()
            out("tapped:", text)
            return 0
        if cmd == "scroll":
            n = int(args[0]) if args else 1
            for _ in range(n):
                d.swipe_ext("up", scale=0.8)
                time.sleep(0.3)
            out("scrolled:", n)
            return 0
        print(__doc__)
        return 1
    except Exception as e:  # noqa: BLE001
        out("ERR:", type(e).__name__, str(e)[:200])
        return 1


if __name__ == "__main__":
    sys.exit(main())
