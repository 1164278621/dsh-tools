# -*- coding: utf-8 -*-
r"""qb.py -- 通过 qBittorrent 的 Web API 管种子（给自动化用）。

前提：qBittorrent 的 WebUI 已开启。地址/账号/密码用环境变量 QB_URL / QB_USER / QB_PASS 设置。

用法：
  python qb.py list                 看所有任务
  python qb.py add <磁力/种子URL/种子文件>
  python qb.py pause <hash|all>
  python qb.py resume <hash|all>
  python qb.py remove <hash> [--keep]
"""
import http.cookiejar
import json
import os
import sys
import urllib.parse
import urllib.request

BASE = os.environ.get("QB_URL", "http://127.0.0.1:18080")
USER = os.environ.get("QB_USER", "admin")
PASS = os.environ.get("QB_PASS", "")

_jar = http.cookiejar.CookieJar()
_opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(_jar))
_logged = False


def call(path, data=None, raw=False):
    global _logged
    if not _logged:
        body = urllib.parse.urlencode({"username": USER, "password": PASS}).encode()
        _opener.open(BASE + "/api/v2/auth/login", body, timeout=10).read()
        _logged = True
    url = BASE + path
    if data is None:
        with _opener.open(url, timeout=15) as r:
            return r.read() if raw else r.read().decode("utf-8", "replace")
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=body)
    with _opener.open(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def human(n):
    n = float(n or 0)
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} TB"


def cmd_list():
    ts = json.loads(call("/api/v2/torrents/info"))
    if not ts:
        print("没有任务")
        return
    print(f"{'名字':<40}{'进度':>7}{'速度':>10}{'做种/用户':>12}  状态")
    for t in ts:
        name = (t.get("name") or "")[:38]
        print(f"{name:<40}{t.get('progress',0)*100:6.1f}%"
              f"{human(t.get('dlspeed',0))+'/s':>10}"
              f"{str(t.get('num_seeds',0))+'/'+str(t.get('num_leechs',0)):>12}"
              f"  {t.get('state','')}")


def cmd_add(src):
    if os.path.exists(src):
        bnd = "----dl2qb"
        body = b""
        with open(src, "rb") as f:
            fileb = f.read()
        body += f"--{bnd}\r\nContent-Disposition: form-data; name=\"torrents\"; " \
                f"filename=\"{os.path.basename(src)}\"\r\n" \
                f"Content-Type: application/x-bittorrent\r\n\r\n".encode()
        body += fileb + f"\r\n--{bnd}--\r\n".encode()
        req = urllib.request.Request(BASE + "/api/v2/torrents/add", data=body)
        req.add_header("Content-Type", f"multipart/form-data; boundary={bnd}")
        call("/api/v2/auth/login", {"username": USER, "password": PASS})
        with _opener.open(req, timeout=60) as r:
            print("添加:", r.read().decode("utf-8", "replace") or "OK")
    else:
        print("添加:", call("/api/v2/torrents/add", {"urls": src}) or "OK")


def cmd_hash(action, h):
    if action == "remove":
        keep = "--keep" in sys.argv
        print("删除:", call("/api/v2/torrents/" + ("delete" if keep else "delete"),
                           {"hashes": h, "deleteFiles": "false"}) or "OK")
    else:
        print(action + ":", call(f"/api/v2/torrents/{action}", {"hashes": h}) or "OK")


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    c = sys.argv[1]
    if c == "list":
        cmd_list()
    elif c == "add" and len(sys.argv) > 2:
        cmd_add(sys.argv[2])
    elif c in ("pause", "resume") and len(sys.argv) > 2:
        cmd_hash(c, sys.argv[2])
    elif c == "remove" and len(sys.argv) > 2:
        cmd_hash("remove", sys.argv[2])
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
