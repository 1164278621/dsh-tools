# -*- coding: utf-8 -*-
r"""qb.py -- qBittorrent 任务管理，用成熟库 qbittorrent-api（不再手搓 HTTP）。

前提：qBittorrent 已开 WebUI。环境变量：QB_URL（默认 http://127.0.0.1:18080）、QB_USER、QB_PASS

用法：
  python qb.py list
  python qb.py add <磁力/种子URL/种子文件> [保存目录]
  python qb.py pause <hash|all>
  python qb.py resume <hash|all>
  python qb.py remove <hash> [--keep]
"""
import os
import re
import sys

try:
    import qbittorrentapi
except ImportError:
    sys.exit("需要 qbittorrent-api：python -m pip install qbittorrent-api")


def _cred(name="QB_PASS"):
    """~/.dsh/.credentials.yaml 里的 NAME: value 行（没有就空串）。"""
    p = os.path.join(os.path.expanduser("~"), ".dsh", ".credentials.yaml")
    try:
        t = open(p, encoding="utf-8").read()
    except OSError:
        return ""
    m = re.search(r"^\s*%s\s*:\s*(\S+)\s*$" % re.escape(name), t, re.M)
    return m.group(1) if m else ""


BASE = os.environ.get("QB_URL", "http://127.0.0.1:18080")
USER = os.environ.get("QB_USER", "admin")
PASS = os.environ.get("QB_PASS", "")


def client():
    return qbittorrentapi.Client(host=BASE, username=USER, password=PASS, REQUESTS_ARGS={"timeout": 10})


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    cmd = sys.argv[1].lower()
    args = sys.argv[2:]
    try:
        qb = client()
        qb.auth_log_in()
    except Exception as e:  # noqa: BLE001
        print(f"连不上 qB ({BASE}): {type(e).__name__}: {e}")
        print("检查：qB 开了吗？QB_URL/QB_USER/QB_PASS 对了吗？")
        return 1

    try:
        if cmd == "list":
            ts = qb.torrents_info()
            if not ts:
                print("(没有任务)")
                return 0
            for t in ts:
                print(f"{t.hash[:12]}  {t.progress * 100:5.1f}%  {t.state:12s}  {t.name}")
            return 0
        if cmd == "add":
            if not args:
                print("用法: qb.py add <磁力/种子URL/种子文件> [保存目录]")
                return 1
            src = args[0]
            savepath = args[1] if len(args) > 1 else None
            if os.path.isfile(src):
                r = qb.torrents_add(torrent_files=src, savepath=savepath)
            else:
                r = qb.torrents_add(urls=src, savepath=savepath)
            print("add:", r)
            return 0 if str(r).lower().startswith(("ok", "ok.")) else 1
        if cmd in ("pause", "resume", "remove"):
            if not args:
                print(f"用法: qb.py {cmd} <hash|all>")
                return 1
            h = "all" if args[0].lower() == "all" else args[0]
            if cmd == "pause":
                qb.torrents_pause(torrent_hashes=h)
            elif cmd == "resume":
                qb.torrents_resume(torrent_hashes=h)
            else:
                qb.torrents_delete(torrent_hashes=h, delete_files=("--keep" not in args))
            print(f"{cmd} ok: {h}")
            return 0
        print(f"未知命令: {cmd}")
        print(__doc__)
        return 1
    except Exception as e:  # noqa: BLE001
        print(f"操作失败: {type(e).__name__}: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
