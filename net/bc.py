# -*- coding: utf-8 -*-
r"""bc.py -- 通过 BitComet 的“网页版远程访问”管任务。

前提：BitComet 选项→远程访问→勾“启用网页版远程访问”。
      地址/账号/密码用环境变量 BC_URL / BC_USER / BC_PASS 设置。

用法：
  python bc.py list
  python bc.py magnet "<磁力链接>" [保存目录]
  python bc.py torrent "<种子文件>" [保存目录]
  python bc.py delete <id>
"""
import base64
import os
import re
import ssl
import sys
import urllib.parse
import urllib.request

BASE = os.environ.get("BC_URL", "https://127.0.0.1:10156")
USER = os.environ.get("BC_USER", "admin")
PASS = os.environ.get("BC_PASS", "")
DEFAULT_DIR = os.environ.get("BC_DIR", os.getcwd())

CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE
AUTH = "Basic " + base64.b64encode(f"{USER}:{PASS}".encode()).decode()


def get(path, data=None, headers=None):
    h = {"User-Agent": "Mozilla/5.0", "Authorization": AUTH}
    if headers:
        h.update(headers)
    body = None
    if data is not None:
        if isinstance(data, dict):
            body = urllib.parse.urlencode(data).encode()
            h["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            body = data
    req = urllib.request.Request(BASE + path, data=body, headers=h)
    with urllib.request.urlopen(req, timeout=60, context=CTX) as r:
        return r.read().decode("utf-8", "replace")


def tasks():
    """返回 [(id, 名字, 状态文本)]"""
    h = get("/panel/task_list")
    out = []
    for m in re.finditer(r"task_detail\?id=(\d+)", h):
        tid = m.group(1)
        chunk = h[max(0, m.start() - 400):m.start() + 400]
        txt = re.sub(r"<[^>]+>", " ", chunk)
        txt = re.sub(r"\s+", " ", txt).strip()
        out.append((tid, txt[-120:]))
    return out


def add_magnet(magnet, save_path=DEFAULT_DIR):
    r = get("/panel/task_add_magnet_result", {"url": magnet, "save_path": save_path})
    return re.sub(r"<[^>]+>", " ", r).strip()[:200]


def add_torrent(path, save_path=DEFAULT_DIR):
    bnd = "----bcform"
    with open(path, "rb") as f:
        content = f.read()
    parts = []
    parts.append(f"--{bnd}\r\nContent-Disposition: form-data; name=\"torrent_file\"; "
                 f"filename=\"{os.path.basename(path)}\"\r\n"
                 f"Content-Type: application/x-bittorrent\r\n\r\n".encode())
    parts.append(content)
    parts.append(f"\r\n--{bnd}\r\nContent-Disposition: form-data; name=\"save_path\"\r\n\r\n"
                 f"{save_path}".encode("utf-8"))
    parts.append(f"\r\n--{bnd}--\r\n".encode())
    body = b"".join(parts)
    r = get("/panel/task_add_bt_result", body,
            {"Content-Type": f"multipart/form-data; boundary={bnd}"})
    return re.sub(r"<[^>]+>", " ", r).strip()[:200]


def delete(tid):
    return re.sub(r"<[^>]+>", " ",
                  get(f"/panel/task_delete?id={tid}&action=delete_all")).strip()[:120]


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    c = sys.argv[1]
    if c == "list":
        ts = tasks()
        print(f"共 {len(ts)} 个任务")
        for tid, txt in ts:
            print(f"  #{tid}  {txt}")
    elif c == "magnet" and len(sys.argv) > 2:
        d = sys.argv[3] if len(sys.argv) > 3 else DEFAULT_DIR
        print(add_magnet(sys.argv[2], d))
    elif c == "torrent" and len(sys.argv) > 2:
        d = sys.argv[3] if len(sys.argv) > 3 else DEFAULT_DIR
        print(add_torrent(sys.argv[2], d))
    elif c == "delete" and len(sys.argv) > 2:
        print(delete(sys.argv[2]))
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
