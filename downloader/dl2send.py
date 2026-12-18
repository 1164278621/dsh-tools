#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""dl2send.py -- tools\dl2.cmd 的默认入口：把下载交给 dl2d 队列，等它完成。

支持工具常用的 dl2 参数（连接数、段大小、校验、镜像、续传、Cookie、视频格式）。
助手没运行时退回直接调用 dl2.py；--probe / --list / 未适配的参数也走直连。
"""
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
DL2 = HERE / "dl2.py"
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import dl2d  # noqa: E402


def _request(port, method, path, token=None, body=None, timeout=5):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        headers = {}
        raw = None
        if token:
            headers["X-DL2-Token"] = token
        if body is not None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, raw, headers)
        resp = conn.getresponse()
        data = resp.read()
        try:
            obj = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            obj = {"ok": False, "error": data.decode("utf-8", "replace")[:300]}
        return resp.status, obj
    finally:
        conn.close()


def _direct(argv, why=""):
    if why:
        print(f"[dl2] {why}，本次直接调引擎（托盘看不到）", flush=True)
    return subprocess.call([sys.executable, str(DL2)] + list(argv))


def _collect_headers(flags):
    headers = {}
    header_args = []
    header_file = ""
    for token in flags:
        key, _, value = token[2:].partition("=")
        key = key.lower()
        if key == "header":
            header_args.append(value)
        elif key == "headers-file":
            header_file = value
    if header_file:
        with open(header_file, encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            raise ValueError("headers-file 要是 JSON 对象")
        headers.update({str(k): str(v) for k, v in raw.items()})
    for h in header_args:
        if ":" not in h:
            raise ValueError('--header 要写成 "Name: value"')
        k, v = h.split(":", 1)
        headers[k.strip()] = v.strip()
    return headers


def _progress(t):
    name = t.get("name") or t.get("id") or ""
    state = t.get("state") or ""
    done, total = int(t.get("done") or 0), int(t.get("total") or 0)
    parts = [f"[dl2d] {name}", state]
    if total:
        parts.append(f"{done / total * 100:.1f}% ({done / 1048576:.1f}/{total / 1048576:.1f}MB)")
    elif done:
        parts.append(f"{done / 1048576:.1f}MB")
    speed = float(t.get("speed") or 0)
    if speed > 0:
        parts.append(f"{speed:.2f}MB/s")
    return " ".join(parts)


def run(argv, port=None, token=None):
    argv = list(argv)
    if port is None:
        port = int(os.environ.get("DL2D_PORT") or dl2d.DEFAULT_PORT)
    if token is None:
        token = os.environ.get("DL2D_TOKEN") or dl2d.load_or_create_token()
    pos, flags, video, bypass = [], [], False, False
    for a in argv:
        if a.startswith("--"):
            key = a[2:].split("=", 1)[0].lower()
            if key == "video":
                video = True
            elif key in ("probe", "list", "help"):
                bypass = True
            else:
                flags.append(a)
        else:
            pos.append(a)
    if bypass or not pos:
        return _direct(argv)
    allowed = dl2d.VIDEO_ENGINE_ARGS if video else dl2d.FILE_ENGINE_ARGS
    header_keys = ("header", "headers-file")
    engine_args = [a for a in flags if a[2:].split("=", 1)[0].lower() not in header_keys]
    for a in engine_args:
        key = a[2:].split("=", 1)[0].lower()
        if key not in allowed:
            return _direct(argv, f"--{key} 还没接进队列")
    try:
        headers = _collect_headers(flags)
    except (OSError, ValueError) as e:
        print(f"[dl2d] 读取请求头失败：{type(e).__name__}: {e}", flush=True)
        return 1
    payload = {"url": pos[0], "engine_args": engine_args}
    if len(pos) > 1:
        payload["dir"] = os.path.abspath(pos[1])
    if len(pos) > 2:
        payload["title" if video else "filename"] = pos[2]
    if headers:
        payload["headers"] = headers
    try:
        code, obj = _request(port, "POST", "/api/video" if video else "/api/download", token, payload, timeout=10)
    except (OSError, http.client.HTTPException) as e:
        return _direct(argv, f"后台助手连不上（{type(e).__name__}）")
    if code == 401:
        return _direct(argv, "队列令牌不匹配")
    if code != 202 or not obj.get("ok"):
        print(f"[dl2d] 入队失败：{obj.get('error') or code}", flush=True)
        return 1
    task = obj["task"]
    tid = task["id"]
    print(f"[dl2d] 已入队 {task.get('name', '')}（{tid}），右下角托盘可见", flush=True)
    last_state, last_print, misses = None, 0.0, 0
    while True:
        try:
            code, status = _request(port, "GET", "/api/status", token, timeout=5)
        except (OSError, http.client.HTTPException):
            misses += 1
            if misses >= 20:
                print(f"[dl2d] 助手失联，任务 {tid} 可能仍在后台继续；稍后点托盘查看", flush=True)
                return 1
            time.sleep(0.5)
            continue
        misses = 0
        if code != 200 or not status.get("ok"):
            print(f"[dl2d] 查询状态失败：{status.get('error') or code}", flush=True)
            return 1
        t = next((x for x in status.get("items", []) if x.get("id") == tid), None)
        if t is None:
            print(f"[dl2d] 任务 {tid} 已不在队列（被取消或删除）", flush=True)
            return 1
        state = t.get("state")
        now = time.monotonic()
        if state != last_state or now - last_print >= 2:
            print(_progress(t), flush=True)
            last_state, last_print = state, now
        if state in ("done", "duplicate"):
            if state == "duplicate":
                print(f"[dl2d] 与已有文件重复：{t.get('warning') or ''}", flush=True)
            print(json.dumps({"ok": True, "via": "dl2d", "id": tid, "path": t.get("dest"),
                              "bytes": t.get("done"), "sha256": t.get("sha256", "")}, ensure_ascii=False), flush=True)
            return 0
        if state in ("failed", "canceled"):
            print(json.dumps({"ok": False, "via": "dl2d", "id": tid, "state": state,
                              "error": t.get("error") or state}, ensure_ascii=False), flush=True)
            return 1
        time.sleep(0.4)


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
