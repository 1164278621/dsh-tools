#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""dl2d.py -- dl2 的后台下载助手：本地队列 + 浏览器桥 + 托盘进度。

只监听 127.0.0.1，默认端口 8765；下载还是交给 tools\dl2.py 子进程。
运行：tools\dl2助手.cmd（无黑框）；测试可加 --no-tray。
"""
import argparse
import ctypes
import hashlib
import hmac
import json
import os
from pathlib import Path
import queue
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = Path(__file__).resolve().parent
RUNTIME = HERE / "tmp" / "dl2d"
TOKEN_FILE = RUNTIME / "token.txt"
LOG_FILE = RUNTIME / "daemon.log"
STATUS_DIR = HERE / "tmp" / "dl2-status"
UI_DIR = HERE / "dl2ui"
DEFAULT_PORT = 8765
DEFAULT_DIR = r"F:\下载" if os.path.isdir(r"F:\下载") else str(Path.home() / "Downloads")
MAX_PARALLEL = 2
FAILED_TTL = 10 * 60  # 失败/取消的任务留 10 分钟可重试，过期自动清掉
# CLI 入队时能透传给 dl2 引擎的参数；头信息走 headers 字段，不写进任务账本
FILE_ENGINE_ARGS = frozenset({"conns", "seg", "stall", "retries", "read", "sha256",
                              "cleanup-days", "no-resume", "no-checksum", "direct", "mirror", "source"})
VIDEO_ENGINE_ARGS = frozenset({"fmt", "audio", "playlist"})

sys.path.insert(0, str(HERE))
for _lib in (HERE / "pylibs2", HERE / "pylibs"):
    if _lib.is_dir():
        sys.path.insert(0, str(_lib))

import dl2


def log(msg):
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    try:
        RUNTIME.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def load_or_create_token():
    RUNTIME.mkdir(parents=True, exist_ok=True)
    if TOKEN_FILE.exists():
        token = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if token:
            return token
    token = secrets.token_urlsafe(24)
    TOKEN_FILE.write_text(token, encoding="utf-8")
    return token


def unique_path(folder, name, reserved=()):
    name = dl2.safe_name(name)
    stem, ext = os.path.splitext(name)
    for n in range(10000):
        candidate = os.path.join(folder, name if n == 0 else f"{stem} ({n}){ext}")
        if (os.path.normcase(candidate) not in reserved
                and not os.path.exists(candidate) and not os.path.exists(candidate + ".part")):
            return candidate
    raise OSError("同名文件太多")


def _valid_headers(raw):
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("headers 要是 JSON 对象")
    out = {}
    for k, v in raw.items():
        k, v = str(k), str(v)
        if not k or any(c in k for c in "\r\n:") or any(c in v for c in "\r\n"):
            raise ValueError("请求头非法")
        if v:
            out[k] = v
    return out


def _valid_engine_args(raw, allowed):
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
        raise ValueError("engine_args 要是字符串列表")
    out = []
    for token in raw:
        if not token.startswith("--") or len(token) <= 2 or any(c in token for c in "\r\n\x00"):
            raise ValueError("engine_args 参数非法")
        key = token[2:].split("=", 1)[0].lower()
        if key not in allowed:
            raise ValueError(f"队列不支持参数 --{key}")
        out.append(token)
    return out


class DuplicateTask(ValueError):
    def __init__(self, task):
        super().__init__("这个链接已经在下载队列里")
        self.task = task


class Manager:
    def __init__(self, port=8765, max_parallel=MAX_PARALLEL, state_path=None, auto_start=True):
        self.port = port
        self.max_parallel = max_parallel
        self.state_path = Path(state_path) if state_path else None
        self.lock = threading.RLock()
        self.wake = threading.Condition(self.lock)
        self.tasks = {}
        self.order = []
        self.queue = []
        self.procs = {}
        self.exit_event = threading.Event()
        self.show_requested = False
        self.last_browser_ping = 0.0
        self._scheduler_thread = None
        if self.state_path:
            self._load()
        if auto_start:
            self.start()

    def start(self):
        if self._scheduler_thread is not None and self._scheduler_thread.is_alive():
            return
        self._scheduler_thread = threading.Thread(target=self._scheduler, daemon=True)
        self._scheduler_thread.start()

    def _load(self):
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except Exception as e:
            log(f"读取任务队列失败，忽略旧队列：{type(e).__name__}: {e}")
            return
        for t in raw if isinstance(raw, list) else []:
            if not isinstance(t, dict) or not t.get("id") or not t.get("dest"):
                continue
            t.pop("pid", None)
            t.pop("_pause_requested", None)
            t.pop("_cancel_requested", None)
            t.setdefault("kind", "file")
            if t.get("state") == "running":
                t["state"] = "queued"   # 上次助手崩溃/关机时丢下的进程：自动重新排队续传
                t.update({"speed": 0, "exit_code": None, "error": ""})
            if t.get("state") == "queued":
                self.queue.append(t["id"])
            if t.get("header_file") and not os.path.isfile(t["header_file"]):
                t["header_file"] = ""
            self.tasks[t["id"]] = t
            self.order.append(t["id"])
        if self._expire_locked():
            self._save_locked()
        if self.order:
            log(f"恢复队列 {len(self.order)} 条（待续 {len(self.queue)} 条）")

    def _save_locked(self):
        if not self.state_path:
            return
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            rows = []
            for tid in self.order[-60:]:
                t = self.tasks[tid]
                rows.append({k: v for k, v in t.items() if not k.startswith("_") and k != "pid"})
            tmp = str(self.state_path) + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(rows, f, ensure_ascii=False)
            os.replace(tmp, self.state_path)
        except OSError as e:
            log(f"保存任务队列失败：{type(e).__name__}: {e}")

    def _expire_locked(self, now=None):
        now = time.time() if now is None else now
        gone = []
        for tid in list(self.order):
            t = self.tasks.get(tid)
            if t is None:
                self.order.remove(tid)
                continue
            if t.get("state") not in ("failed", "canceled"):
                continue
            if now - (t.get("ended") or t.get("created") or 0) < FAILED_TTL:
                continue
            self.tasks.pop(tid, None)
            self.order.remove(tid)
            key = os.path.normcase(t.get("dest") or "")
            reused = key and any(
                other is not t and os.path.normcase(other.get("dest") or "") == key
                and other.get("state") != "canceled" for other in self.tasks.values())
            if not reused:
                self._cleanup_files(t)
            self._drop_header(t)
            gone.append(tid)
        if gone:
            log(f"清理过期任务 {len(gone)} 条")
        return gone

    @staticmethod
    def _cleanup_files(t):
        if t.get("kind") == "video":
            shutil.rmtree(RUNTIME / "video" / t["id"], ignore_errors=True)
            try:
                (RUNTIME / f"{t['id']}.video.json").unlink()
            except OSError:
                pass
            return
        for p in (t["dest"], t["dest"] + ".part", t["dest"] + ".part.dl2state",
                  t["dest"] + ".dl2state"):
            try:
                os.remove(p)
            except OSError:
                pass

    @staticmethod
    def _drop_header(t):
        hp = t.get("header_file")
        if hp:
            try:
                os.remove(hp)
            except OSError:
                pass
        t["header_file"] = ""

    @staticmethod
    def _terminate_process(proc):
        if proc is None:
            return
        if os.name == "nt":
            try:
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                return
            except Exception:
                pass
        try:
            proc.terminate()
        except OSError:
            pass

    def add(self, payload, kind="file"):
        url = str(payload.get("url") or "").strip()
        u = urllib.parse.urlsplit(url)
        if u.scheme.lower() not in ("http", "https") or not u.hostname:
            raise ValueError("只支持 http/https 下载链接")
        folder = os.path.abspath(str(payload.get("dir") or DEFAULT_DIR))
        os.makedirs(folder, exist_ok=True)
        if kind == "video":
            name = dl2.safe_name(str(payload.get("title") or payload.get("filename") or "视频下载"))
        else:
            kind = "file"
            name = dl2.safe_name(str(payload.get("filename") or dl2.guess_name(url)))
        headers = _valid_headers(payload.get("headers"))
        engine_args = _valid_engine_args(payload.get("engine_args"),
                                         VIDEO_ENGINE_ARGS if kind == "video" else FILE_ENGINE_ARGS)
        tid = secrets.token_hex(5)
        with self.wake:
            for existing in self.tasks.values():
                if existing.get("url") == url and existing.get("state") in ("queued", "running", "paused"):
                    raise DuplicateTask(existing)
            reserved = {os.path.normcase(t["dest"]) for t in self.tasks.values()
                        if t.get("kind", "file") == "file" and t["dest"]
                        and t["state"] in ("queued", "running", "paused")}
            dest = "" if kind == "video" else unique_path(folder, name, reserved)
            task = {"id": tid, "kind": kind, "url": url, "name": name if kind == "video" else os.path.basename(dest), "dir": folder,
                    "dest": dest, "state": "queued", "created": time.time(), "started": 0,
                    "ended": 0, "total": 0, "done": 0, "speed": 0, "conns": 0,
                    "conns_total": 0, "sources": [], "ranges": [], "done_ranges": [], "exit_code": None, "error": "",
                    "header_file": "", "engine_args": engine_args}
            if headers:
                hdir = RUNTIME / "headers"
                hdir.mkdir(parents=True, exist_ok=True)
                hp = hdir / f"{tid}.json"
                hp.write_text(json.dumps(headers, ensure_ascii=False), encoding="utf-8")
                task["header_file"] = str(hp)
            self.tasks[tid] = task
            self.order.append(tid)
            self.queue.append(tid)
            self._save_locked()
            self.wake.notify()
        log(f"排队 {tid} {task['name']} <- {url[:160]}")
        return self.public(task)

    def public(self, t):
        total, done = int(t.get("total") or 0), int(t.get("done") or 0)
        speed = float(t.get("speed") or 0)
        pct = (done / total * 100.0) if total else (100.0 if t.get("state") == "done" else 0.0)
        return {k: t.get(k, "file" if k == "kind" else None) for k in ("id", "kind", "url", "name", "dir", "dest", "state", "created",
                                      "started", "ended", "total", "done", "speed", "conns",
                                      "conns_total", "sources", "ranges", "done_ranges", "exit_code", "error", "files", "sha256", "duplicate_of", "warning")} | {
            "pct": round(min(100.0, pct), 2),
            "exists": bool(t.get("dest") and os.path.isfile(t["dest"])),
            "eta": round((total - done) / 1048576.0 / speed) if speed > 0.05 and total > done else None,
        }

    def snapshot(self):
        with self.lock:
            items = [self.public(self.tasks[tid]) for tid in self.order]
        active = [x for x in items if x["state"] == "running"]
        waiting = [x for x in items if x["state"] == "queued"]
        paused = [x for x in items if x["state"] == "paused"]
        failed = [x for x in items if x["state"] == "failed"]
        done = sum(int(x["done"] or 0) for x in active)
        total = sum(int(x["total"] or 0) for x in active)
        return {"ok": True, "service": "dl2d", "pid": os.getpid(), "port": self.port,
                "now": time.time(), "items": items[-60:], "active": len(active),
                "queued": len(waiting), "paused": len(paused), "failed": len(failed),
                "max_parallel": self.max_parallel, "default_dir": DEFAULT_DIR,
                "total_speed": round(sum(x["speed"] or 0 for x in active), 2),
                "browser_connected": time.time() - self.last_browser_ping < 90,
                "overall": {"done": done, "total": total,
                            "pct": round(done / total * 100.0, 1) if total else 0.0}}

    def active_count(self):
        with self.lock:
            return sum(1 for x in self.tasks.values() if x["state"] in ("running", "queued"))

    def request_exit(self):
        if self.active_count():
            return False
        self.exit_event.set()
        with self.wake:
            self.wake.notify_all()
        return True

    def action(self, tid, action):
        with self.lock:
            t = self.tasks.get(tid)
            if t is None:
                raise KeyError("任务不存在")
            state = t["state"]
            if action == "pause":
                if state == "queued":
                    try:
                        self.queue.remove(tid)
                    except ValueError:
                        pass
                    t.update({"state": "paused", "speed": 0})
                elif state == "running":
                    if not t.get("_pause_requested") and not t.get("_cancel_requested"):
                        t["_pause_requested"] = True
                        proc = self.procs.get(tid)
                        if proc is not None:
                            self._terminate_process(proc)
                elif state != "paused":
                    raise ValueError("当前状态不能暂停")
            elif action == "resume":
                if state not in ("paused", "failed"):
                    raise ValueError("只有已暂停或失败的任务能继续")
                t.pop("_pause_requested", None)
                t.pop("_cancel_requested", None)
                t.update({"state": "queued", "error": "", "exit_code": None,
                          "ended": 0, "speed": 0, "started": 0})
                self.queue.append(tid)
                log(f"继续 {tid} {t['name']}")
                self.wake.notify_all()
            elif action == "keep":
                if state != "duplicate":
                    raise ValueError("只有待确认的重复文件可以保留")
                t.update({"state": "done", "duplicate_of": "", "warning": "", "error": ""})
            elif action == "cancel":
                if state == "queued":
                    try:
                        self.queue.remove(tid)
                    except ValueError:
                        pass
                    t.update({"state": "canceled", "ended": time.time(), "speed": 0})
                    self._cleanup_files(t)
                    self._drop_header(t)
                elif state == "running":
                    if not t.get("_cancel_requested"):
                        t["_cancel_requested"] = True
                        proc = self.procs.get(tid)
                        if proc is not None:
                            self._terminate_process(proc)
                elif state in ("paused", "failed", "duplicate"):
                    t.update({"state": "canceled", "ended": time.time(), "speed": 0})
                    self._cleanup_files(t)
                    self._drop_header(t)
                elif state != "canceled":
                    raise ValueError("当前状态不能取消")
            elif action == "delete":
                if state not in ("done", "failed", "canceled", "duplicate"):
                    raise ValueError("下载中的任务先取消再删除")
                for fp in (t.get("files") or [t.get("dest")]):
                    if fp:
                        try:
                            os.remove(fp)
                        except OSError:
                            pass
                self._cleanup_files(t)
                self._drop_header(t)
                self.tasks.pop(tid, None)
                if tid in self.order:
                    self.order.remove(tid)
                self._save_locked()
                return self.public(t)
            else:
                raise ValueError("未知操作")
            self._save_locked()
            return self.public(t)

    def _scheduler(self):
        while not self.exit_event.is_set():
            starts = []
            with self.wake:
                if self._expire_locked():
                    self._save_locked()
                while self.queue and len(self.procs) < self.max_parallel and not self.exit_event.is_set():
                    tid = self.queue.pop(0)
                    t = self.tasks.get(tid)
                    if t is None or t["state"] != "queued":
                        continue
                    t["state"] = "running"
                    t["started"] = time.time()
                    self.procs[tid] = None
                    starts.append(t)
                if not starts:
                    self.wake.wait(1.0)
                    continue
                self._save_locked()
            for t in starts:
                threading.Thread(target=self._run, args=(t,), daemon=True).start()

    def _child_status(self, pid):
        try:
            return json.loads((STATUS_DIR / f"{pid}.json").read_text(encoding="utf-8"))
        except Exception:
            return None

    def _run(self, t):
        tid = t["id"]
        log_path = RUNTIME / f"{tid}.log"
        is_video = t.get("kind") == "video"
        result_path = RUNTIME / f"{tid}.video.json"
        if is_video:
            video_stage = RUNTIME / "video" / tid
            video_stage.mkdir(parents=True, exist_ok=True)
            try:
                result_path.unlink()
            except OSError:
                pass
            cmd = [sys.executable, "-u", str(HERE / "dl2.py"), t["url"], t["dir"], "--video",
                   f"--video-stage={video_stage}", f"--result-file={result_path}"]
        else:
            cmd = [sys.executable, "-u", str(HERE / "dl2.py"), t["url"], t["dir"], t["name"]]
        extra = list(t.get("engine_args") or [])
        cmd += extra
        if not is_video:
            if not any(x == "--conns" or x.startswith("--conns=") for x in extra):
                cmd.append("--conns=8")
            if "--no-checksum" not in extra:
                cmd.append("--no-checksum")
        if t.get("header_file"):
            cmd.append("--headers-file=" + t["header_file"])
        proc = None
        try:
            with self.lock:
                if t.get("_pause_requested") or t.get("_cancel_requested"):
                    t["speed"] = 0
                    t["ended"] = time.time()
                    if t.get("_cancel_requested"):
                        t["state"] = "canceled"
                        self._cleanup_files(t)
                        self._drop_header(t)
                    else:
                        t["state"] = "paused"
                    self.procs.pop(tid, None)
                    self.wake.notify_all()
                    self._save_locked()
                    return
            with open(log_path, "wb") as lf:
                proc = subprocess.Popen(cmd, stdout=lf, stderr=subprocess.STDOUT,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                with self.lock:
                    t["pid"] = proc.pid
                    self.procs[tid] = proc
                log(f"开始 {tid} pid={proc.pid} {t['name']}")
                while proc.poll() is None:
                    st = self._child_status(proc.pid)
                    if st:
                        with self.lock:
                            for k in ("total", "done", "speed", "conns", "conns_total", "sources", "ranges", "done_ranges"):
                                if k in st:
                                    t[k] = st[k]
                    time.sleep(0.35)
                st = self._child_status(proc.pid)
                if st:
                    with self.lock:
                        for k in ("total", "done", "speed", "conns", "conns_total", "sources", "ranges", "done_ranges"):
                            if k in st:
                                t[k] = st[k]
                rc = proc.returncode
                produced = None
                if is_video:
                    try:
                        res = json.loads(result_path.read_text(encoding="utf-8"))
                        produced = res.get("files") or []
                    except Exception:
                        produced = []
                    ok = (rc == 0 and bool(produced)
                          and all(os.path.isfile(x.get("path", "")) for x in produced))
                else:
                    ok = rc == 0 and os.path.isfile(t["dest"])
                digest = ""
                if ok:
                    try:
                        h = hashlib.sha256()
                        with open(produced[0]["path"] if is_video else t["dest"], "rb") as hf:
                            for chunk in iter(lambda: hf.read(1024 * 1024), b""):
                                h.update(chunk)
                        digest = h.hexdigest()
                    except OSError:
                        digest = ""
                error = ""
                if not ok:
                    try:
                        tail = log_path.read_text(encoding="utf-8", errors="replace").strip().splitlines()
                        error = (tail[-1] if tail else f"dl2 退出码 {rc}")[:300]
                    except OSError:
                        error = f"dl2 退出码 {rc}"
                with self.lock:
                    t["exit_code"] = rc
                    t["ended"] = time.time()
                    t["speed"] = 0
                    if ok:
                        t["state"] = "done"
                        if is_video:
                            t["files"] = [x["path"] for x in produced]
                            t["dest"] = produced[0]["path"]
                            t["name"] = os.path.basename(t["dest"])
                            t["done"] = t["total"] = sum(int(x.get("size") or 0) for x in produced)
                            shutil.rmtree(RUNTIME / "video" / tid, ignore_errors=True)
                            try:
                                result_path.unlink()
                            except OSError:
                                pass
                        else:
                            t["done"] = t["total"] = os.path.getsize(t["dest"])
                        t["sha256"] = digest
                        if digest:
                            for other in self.tasks.values():
                                if other is t or other.get("state") != "done" or not other.get("dest"):
                                    continue
                                if not os.path.isfile(other["dest"]) or os.path.getsize(other["dest"]) != t["done"]:
                                    continue
                                other_hash = other.get("sha256") or ""
                                if not other_hash:
                                    try:
                                        oh = hashlib.sha256()
                                        with open(other["dest"], "rb") as of:
                                            for chunk in iter(lambda: of.read(1024 * 1024), b""):
                                                oh.update(chunk)
                                        other_hash = oh.hexdigest()
                                        other["sha256"] = other_hash
                                    except OSError:
                                        continue
                                if other_hash == digest:
                                    t["state"] = "duplicate"
                                    t["duplicate_of"] = other["name"]
                                    t["warning"] = f"发现重复文件：与「{other['name']}」SHA-256 校验一致"
                                    break
                    elif t.get("_cancel_requested"):
                        t["state"] = "canceled"
                        self._cleanup_files(t)
                        self._drop_header(t)
                    elif t.get("_pause_requested"):
                        t["state"] = "paused"
                        t["exit_code"] = None
                        t["error"] = ""
                    else:
                        t["state"] = "failed"
                        t["error"] = error
                    if t["state"] != "running":
                        self.procs.pop(tid, None)
                        self.wake.notify_all()
                    self._save_locked()
                log(f"结束 {tid} rc={rc} state={t['state']} {t['name']}")
        except Exception as e:
            with self.lock:
                t["state"] = "failed"
                t["ended"] = time.time()
                t["speed"] = 0
                t["error"] = f"{type(e).__name__}: {e}"[:300]
                self._save_locked()
            log(f"异常 {tid}: {type(e).__name__}: {e}")
        finally:
            with self.wake:
                self.procs.pop(tid, None)
                self.wake.notify_all()
            with self.lock:
                if t.get("state") in ("done", "canceled", "duplicate"):
                    self._drop_header(t)
                    self._save_locked()


def make_handler(manager, token):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "dl2d/1.0"

        def log_message(self, *args):
            pass

        def _send(self, code, obj):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-DL2-Token, X-DL2-Client")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.end_headers()
            self.wfile.write(body)

        def _authed(self):
            if not hmac.compare_digest(self.headers.get("X-DL2-Token", ""), token):
                self._send(401, {"ok": False, "error": "bad token"})
                return False
            return True

        def _send_raw(self, code, data, ctype):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def do_OPTIONS(self):
            self._send(204, {})

        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path
            if path in ("/", "/ui", "/ui/"):
                try:
                    data = (UI_DIR / "index.html").read_bytes()
                except OSError:
                    self._send(404, {"ok": False, "error": "dashboard not built"})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Frame-Options", "SAMEORIGIN")
                self.send_header("Content-Security-Policy",
                                 "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                                 "font-src 'self' data:; script-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'self'")
                self.end_headers()
                self.wfile.write(data)
                return
            if path == "/ui/config.js":
                data = ("window.DL2_TOKEN = " + json.dumps(token) + ";\n").encode("utf-8")
                self._send_raw(200, data, "text/javascript; charset=utf-8")
                return
            if path == "/favicon.svg":
                try:
                    self._send_raw(200, (UI_DIR / "favicon.svg").read_bytes(), "image/svg+xml")
                except OSError:
                    self._send(404, {"ok": False, "error": "not found"})
                return
            if path.startswith("/assets/"):
                asset_root = (UI_DIR / "assets").resolve()
                candidate = (asset_root / urllib.parse.unquote(path[len("/assets/"):])).resolve()
                try:
                    candidate.relative_to(asset_root)
                except ValueError:
                    self._send(404, {"ok": False, "error": "not found"})
                    return
                ctype = {".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
                         ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg",
                         ".jpeg": "image/jpeg", ".woff2": "font/woff2", ".woff": "font/woff",
                         ".json": "application/json"}.get(candidate.suffix.lower(), "application/octet-stream")
                try:
                    self._send_raw(200, candidate.read_bytes(), ctype)
                except OSError:
                    self._send(404, {"ok": False, "error": "not found"})
                return
            if path == "/api/health":
                self._send(200, {"ok": True, "service": "dl2d", "version": 1,
                                 "pid": os.getpid(), "port": manager.port})
                return
            if path == "/api/status":
                if self._authed():
                    if self.headers.get("X-DL2-Client") == "dl2-extension":
                        manager.last_browser_ping = time.time()
                    self._send(200, manager.snapshot())
                return
            self._send(404, {"ok": False, "error": "not found"})

        def do_POST(self):
            path = urllib.parse.urlsplit(self.path).path
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            if n < 0 or n > 512 * 1024:
                self._send(413, {"ok": False, "error": "request too large"})
                return
            raw = self.rfile.read(n) if n else b"{}"
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
            except Exception:
                body = {}
            if not self._authed():
                return
            if path == "/api/download":
                try:
                    t = manager.add(body if isinstance(body, dict) else {})
                    self._send(202, {"ok": True, "task": t})
                except DuplicateTask as e:
                    old = manager.public(e.task)
                    self._send(409, {"ok": False, "code": "duplicate", "task": old,
                                     "error": f"已经在下载队列里：{old['name']}，没有重复添加"})
                except (ValueError, OSError) as e:
                    self._send(400, {"ok": False, "error": str(e)})
                return
            if path == "/api/video":
                try:
                    t = manager.add(body if isinstance(body, dict) else {}, kind="video")
                    self._send(202, {"ok": True, "task": t})
                except DuplicateTask as e:
                    old = manager.public(e.task)
                    self._send(409, {"ok": False, "code": "duplicate", "task": old,
                                     "error": f"已经在下载队列里：{old['name']}，没有重复添加"})
                except (ValueError, OSError) as e:
                    self._send(400, {"ok": False, "error": str(e)})
                return
            if path == "/api/action":
                try:
                    if not isinstance(body, dict):
                        raise ValueError("body 要是 JSON 对象")
                    task = manager.action(str(body.get("id") or ""), str(body.get("action") or ""))
                    self._send(200, {"ok": True, "task": task})
                except KeyError as e:
                    self._send(404, {"ok": False, "error": str(e)})
                except ValueError as e:
                    self._send(409, {"ok": False, "error": str(e)})
                return
            if path == "/api/show":
                manager.show_requested = True
                self._send(200, {"ok": True})
                return
            if path == "/api/open-folder":
                try:
                    os.makedirs(DEFAULT_DIR, exist_ok=True)
                    os.startfile(DEFAULT_DIR)
                    self._send(200, {"ok": True})
                except OSError as e:
                    self._send(500, {"ok": False, "error": str(e)})
                return
            if path == "/api/reveal":
                tid = str((body or {}).get("id") or "") if isinstance(body, dict) else ""
                with manager.lock:
                    t = manager.tasks.get(tid)
                if t is None:
                    self._send(404, {"ok": False, "error": "任务不存在"})
                    return
                target = t.get("dest") or t.get("dir") or DEFAULT_DIR
                try:
                    if os.path.isfile(target):
                        subprocess.Popen(["explorer.exe", "/select," + os.path.normpath(target)])
                    elif os.path.isdir(target):
                        os.startfile(target)
                    else:
                        os.makedirs(DEFAULT_DIR, exist_ok=True)
                        os.startfile(DEFAULT_DIR)
                    self._send(200, {"ok": True})
                except OSError as e:
                    self._send(500, {"ok": False, "error": str(e)})
                return
            if path == "/api/open-file":
                tid = str((body or {}).get("id") or "") if isinstance(body, dict) else ""
                with manager.lock:
                    t = manager.tasks.get(tid)
                if t is None:
                    self._send(404, {"ok": False, "error": "任务不存在"})
                    return
                target = t.get("dest") or next(((f.get("path") or "") for f in (t.get("files") or []) if isinstance(f, dict)), "")
                if not target or not os.path.isfile(target):
                    self._send(404, {"ok": False, "error": "文件不存在或已被删除"})
                    return
                try:
                    os.startfile(target)
                    self._send(200, {"ok": True})
                except OSError as e:
                    self._send(500, {"ok": False, "error": str(e)})
                return
            if path == "/api/shutdown":
                if manager.request_exit():
                    self._send(200, {"ok": True})
                else:
                    self._send(409, {"ok": False, "error": "还有下载任务，先等它完成"})
                return
            self._send(404, {"ok": False, "error": "not found"})

    return Handler


def local_get(port, path, token="", timeout=3):
    import http.client
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        c.request("GET", path, headers={"X-DL2-Token": token})
        r = c.getresponse()
        data = r.read()
        return r.status, json.loads(data.decode("utf-8"))
    finally:
        c.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description="dl2 后台下载助手")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--no-tray", action="store_true", help="只跑本地接口（测试/无桌面环境）")
    ap.add_argument("--max-parallel", type=int, default=MAX_PARALLEL)
    ap.add_argument("--show", action="store_true", help="让已运行的助手弹出右下角面板")
    ap.add_argument("--quit", action="store_true", help="没有活动任务时退出助手")
    ap.add_argument("--status", action="store_true", help="打印当前任务 JSON")
    a = ap.parse_args(argv)
    token = load_or_create_token()
    if a.show or a.quit or a.status:
        try:
            if a.status:
                code, obj = local_get(a.port, "/api/status", token)
                print(json.dumps(obj, ensure_ascii=False))
                return 0 if code == 200 else 1
            import http.client
            c = http.client.HTTPConnection("127.0.0.1", a.port, timeout=3)
            c.request("POST", "/api/show" if a.show else "/api/shutdown", "{}",
                      {"X-DL2-Token": token, "Content-Type": "application/json"})
            r = c.getresponse()
            print(r.read().decode("utf-8"))
            c.close()
            return 0 if r.status == 200 else 1
        except Exception as e:
            print(f"dl2 助手未运行：{type(e).__name__}: {e}")
            return 1

    manager = Manager(port=a.port, max_parallel=a.max_parallel,
                      state_path=RUNTIME / "tasks.json", auto_start=False)
    try:
        server = ThreadingHTTPServer(("127.0.0.1", a.port), make_handler(manager, token))
        server.daemon_threads = True
    except OSError as e:
        print(f"端口 {a.port} 已被占用：{e}")
        return 0
    threading.Thread(target=server.serve_forever, daemon=True).start()
    manager.start()
    try:
        from dl2round import start_popup_rounder
        start_popup_rounder()
    except Exception:
        pass
    log(f"启动 pid={os.getpid()} port={a.port}")
    try:
        if a.no_tray:
            while not manager.exit_event.wait(0.5):
                pass
        else:
            from dl2tray import run_tray
            run_tray(manager, token, a.port)
    except KeyboardInterrupt:
        pass
    finally:
        manager.exit_event.set()
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
