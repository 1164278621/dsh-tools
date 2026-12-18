#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""dl2.py -- 多连接分段高速下载器（IDM 思路，纯 Python，只用标准库）。

用法：
  tools\dl2.cmd <url> [输出目录] [文件名]   ← 默认进 dl2d 队列，右下角托盘可见
  python dl2.py <url> [--conns=8] [--seg=2] [--stall=20] [--retries=3] [--sha256=...]   ← 直接跑引擎，不进队列
  [--header="Cookie: ..." --headers-file=path]   浏览器接管时由 dl2d 传登录态

和 dl.py 的区别（dl.py 单连接，一条 TCP 吃到底）：
  * 文件切成小段（默认 2MB），N 条连接并行抢段 —— 单连接被限速的源也能跑满
  * 每条连接 keep-alive 复用，不在每段上重新做 TLS 握手（这套环境里握手最贵）
  * 段级重试 + 断点续传（.dl2state 记录已完成段，断了重跑接着下）
  * 每 2 秒报速度/进度/ETA；连接数掉了能看出来
  * 失败快停：连接超时 6 秒、重试 3 次，全哑就报错退出，不干等
  * 连续 --stall 秒一个字节不进账 → 判假死，主动停
  * 服务器顶不住并发（503/418）自动降档：N → 2 → 1 连接，只补没下完的段
  * GitHub 链接默认先走镜像（gh-proxy / ghfast），不用手动开 Clash

退出码：0 完成，1 失败，2 大小/哈希不对（此时重跑同一条命令可续传）。
"""
import hashlib
import http.client
import json
import os
import socket
import ssl
import sys
import threading
import time
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
CUSTOM_HEADERS = {}
CTX = ssl.create_default_context()
CHUNK = 256 * 1024
CONNECT_TIMEOUT = 6.0
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
READ_TIMEOUT = 15.0
READ_BUF = 512 * 1024   # 每次 socket 读多大，--read 可调
MIN_SRC_RATE = 100 * 1024   # 多源时，单源低于这个速度（B/s）就判它没用，踢掉

# 给可视化面板用的实时状态（每个进程一个文件，面板扫这个目录）
STATUS = {"file": None, "url": "", "dest": "", "sources": [], "t0": time.time()}


def request_headers(extra=None):
    """浏览器接管带的 Cookie/Referer 等；强制 identity，避免压缩后按字节续传出错。"""
    headers = {"User-Agent": UA}
    for k, v in CUSTOM_HEADERS.items():
        for old in [h for h in headers if h.lower() == k.lower()]:
            del headers[old]
        headers[k] = v
    headers["Accept-Encoding"] = "identity"
    if extra:
        headers.update(extra)
    return headers


def write_status(total, done, speed, conns, conns_total, state="running", ranges=None, done_ranges=None):
    f = STATUS.get("file")
    if not f:
        return
    try:
        os.makedirs(os.path.dirname(f), exist_ok=True)
        tmp = f + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"pid": os.getpid(), "url": STATUS["url"], "dest": STATUS["dest"],
                       "total": total, "done": done, "speed": round(speed, 2),
                       "conns": conns, "conns_total": conns_total,
                       "sources": STATUS["sources"], "state": state, "ranges": ranges or [],
                       "done_ranges": done_ranges or [],
                       "t0": STATUS["t0"], "ts": time.time()}, fh)
        os.replace(tmp, f)
    except Exception:
        pass


class SlowSource(Exception):
    pass


class SegYield(Exception):
    """这一段被更快的空闲连接接走：先停、把已写的字节刷盘，再由别人续。"""
    pass
GITHUB_HOSTS = ("github.com", "raw.githubusercontent.com", "codeload.github.com",
                "objects.githubusercontent.com", "gist.githubusercontent.com")
GH_MIRRORS = ("https://gh-proxy.com/", "https://ghfast.top/")
MIRROR_ROOTS = ("gh-proxy.com", "ghfast.top")


def log(msg=""):
    print(msg, flush=True)


def human(n):
    x = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if x < 1024 or unit == "GB":
            return f"{x:.1f}{unit}"
        x /= 1024
    return f"{x:.1f}GB"


def guess_name(url):
    path = url.split("?")[0].rstrip("/")
    name = urllib.parse.unquote(path.split("/")[-1])
    return name or "download.bin"


def safe_name(name):
    """Windows 上不许的名字/字符一律换掉，避免下到一半才报错。"""
    bad = '<>:"/\\|?*'
    out = "".join("_" if (c in bad or ord(c) < 32) else c for c in name).strip(" .")
    if not out:
        out = "download.bin"
    if len(out) > 180:
        stem, dot, ext = out.rpartition(".")
        if dot and len(ext) <= 8:
            out = stem[:180 - len(ext) - 1] + "." + ext
        else:
            out = out[:180]
    return out


def free_space(path):
    """目标盘剩余空间（字节）。"""
    p = os.path.abspath(path)
    while not os.path.exists(p):
        p = os.path.dirname(p) or "."
    try:
        import shutil
        return shutil.disk_usage(p).free
    except Exception:
        return 0


def log_download(entry):
    """每个文件落一行账，方便以后看哪条源靠谱。"""
    try:
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "下载记录.jsonl")
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


def cleanup_stale(outdir, days):
    """把放了 N 天还没下完的残渣清掉（.dl2state + 半截文件）。days<=0 关掉。"""
    if days <= 0:
        return
    cut = time.time() - days * 86400
    try:
        names = [n for n in os.listdir(outdir) if n.endswith(".dl2state")]
    except OSError:
        return
    for st in names:
        p = os.path.join(outdir, st)
        try:
            if os.path.getmtime(p) > cut:
                continue
            data = p[:-len(".dl2state")]
            freed = 0
            if os.path.exists(data):
                freed = os.path.getsize(data)
                os.remove(data)
            os.remove(p)
            log(f"[清理] 超 {days} 天没下完：{data}（释放 {human(freed)}）")
        except OSError as e:
            log(f"[清理] {st} 删不掉：{e}")


HEX64 = set("0123456789abcdefABCDEF")


def _parse_checksum(txt, name):
    """从校验文件里找出这个文件的 sha256。两种写法都认：
    `hash  filename` 和 只写一行 hash。"""
    lines = [ln.strip() for ln in txt.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    short = name.split("/")[-1]
    for ln in lines:                       # 只按文件名精确匹配，后缀相同不能乱认
        parts = ln.replace("*", " ").split()
        if len(parts) >= 2 and len(parts[0]) == 64 and all(c in HEX64 for c in parts[0]):
            f = parts[-1].split("/")[-1]
            if f == short:
                return parts[0].lower()
    if len(lines) == 1:                    # 整文件只有一个孤零零的 hash，没有文件名
        parts = lines[0].replace("*", " ").split()
        if len(parts) == 1 and len(parts[0]) == 64 and all(c in HEX64 for c in parts[0]):
            return parts[0].lower()
    return None


def find_checksum(url, name):
    """自动去同目录找官方校验文件。找到返回 (sha256, 来源地址)。"""
    t0 = time.time()
    base = url.split("?")[0]
    d, _, _ = base.rpartition("/")
    cands = [d + "/SHA256SUMS", d + "/SHA256SUMS.txt", d + "/SHASUMS256.txt",
             d + "/sha256sums.txt", d + "/sha256sum.txt", d + "/SHA256.txt",
             d + "/sha256.txt", d + "/checksums.txt", d + "/checksums.sha256",
             base + ".sha256", base + ".sha256sum", d + "/" + name + ".sha256"]
    for c in cands:
        if time.time() - t0 > 6:      # 找校验文件最多花 6 秒，别让几条慢链把收尾拖住
            return None, None
        try:
            req = urllib.request.Request(c, headers=request_headers())
            with urllib.request.urlopen(req, timeout=3) as r:
                txt = r.read(512 * 1024).decode("utf-8", "replace")
        except Exception:
            continue
        h = _parse_checksum(txt, name)
        if h:
            return h, c
    return None, None


def _proxy_for(tls, host=""):
    # localhost 永远不走代理；其他主机尊重系统/环境的 no_proxy（以前只有 getproxies，没有 bypass）
    if host and host.lower() in ("localhost", "127.0.0.1", "::1"):
        return None
    try:
        if host and urllib.request.proxy_bypass(host):
            return None
        return urllib.request.getproxies().get("https" if tls else "http")
    except Exception:
        return None


def split_target(url):
    u = urllib.parse.urlsplit(url)
    port = u.port or (443 if u.scheme == "https" else 80)
    path = u.path + ("?" + u.query if u.query else "") or "/"
    return u.scheme, u.hostname, port, path


def connect(scheme, host, port, timeout=CONNECT_TIMEOUT):
    """建一条连接（系统开着代理时走代理隧道）。"""
    proxy = _proxy_for(scheme == "https", host)
    if proxy:
        p = urllib.parse.urlsplit(proxy if "://" in proxy else "http://" + proxy)
        if scheme == "https":
            c = http.client.HTTPSConnection(p.hostname, p.port or 8080, timeout=timeout, context=CTX)
        else:
            # 明文目标走 CONNECT 隧道：以前这里一律用 HTTPSConnection，连 http 目标会直接 TLS 握手失败
            c = http.client.HTTPConnection(p.hostname, p.port or 8080, timeout=timeout)
        c.set_tunnel(host, port)
        return c
    if scheme == "https":
        return http.client.HTTPSConnection(host, port, timeout=timeout, context=CTX)
    return http.client.HTTPConnection(host, port, timeout=timeout)


def open_conn(scheme, host, port, timeout=CONNECT_TIMEOUT, read_timeout=None):
    """连上之后把读超时放宽到 READ_TIMEOUT。"""
    c = connect(scheme, host, port, timeout)
    c.connect()
    if c.sock is not None:
        c.sock.settimeout(read_timeout or READ_TIMEOUT)
    return c


def probe(url, timeout=8, retries=3):
    """探大小 + 是否支持 Range。返回 dict，失败抛异常。"""
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers=request_headers({"Range": "bytes=0-0"}))
            with urllib.request.urlopen(req, timeout=timeout) as r:
                cr = r.headers.get("Content-Range") or ""
                size, ranges = 0, False
                if r.status == 206 and "/" in cr:
                    ranges = True
                    try:
                        size = int(cr.split("/")[-1])
                    except ValueError:
                        size = 0
                elif r.status == 200:
                    size = int(r.headers.get("Content-Length") or 0)
                return {"status": r.status, "size": size, "ranges": ranges,
                        "final": r.geturl(), "etag": r.headers.get("ETag") or ""}
        except Exception as e:
            last = e
            if i < retries - 1:
                time.sleep(1 + i)
    raise last


class Progress:
    """全局计数 + 每 2 秒一行报表；顺带做假死检测。"""

    def __init__(self, total):
        self.total = total
        self.done = 0
        self.conns_total = 1
        self.alive = 0
        self.start = time.time()
        self.last_byte = time.time()
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.fake_stall = False
        self.window = []
        self.ranges_provider = None
        self.done_ranges_provider = None
        self.done_ranges_initial = []

    def add(self, n):
        with self.lock:
            self.done += n
            self.last_byte = time.time()

    def worker_in(self, n=1):
        with self.lock:
            self.alive += n

    def speed(self):
        now = time.time()
        with self.lock:
            self.window.append((now, self.done))
            while len(self.window) > 2 and self.window[0][0] < now - 3.0:
                self.window.pop(0)
            if len(self.window) < 2:
                return 0.0
            (t0, d0), (t1, d1) = self.window[0], self.window[-1]
            return (d1 - d0) / 1048576 / max(0.2, t1 - t0)

    def reporter(self, stall):
        while not self.stop.wait(2.0):
            with self.lock:
                done, last, alive = self.done, self.last_byte, self.alive
            sp = self.speed()
            ranges = []
            if self.ranges_provider is not None:
                try:
                    ranges = self.ranges_provider()
                except Exception:
                    ranges = []
            done_ranges = []
            if self.done_ranges_provider is not None:
                try:
                    done_ranges = self.done_ranges_provider()
                except Exception:
                    done_ranges = []
            el = time.time() - self.start
            pct = (done / self.total * 100) if self.total else 0.0
            eta = ""
            if sp > 0.05 and self.total > done:
                eta = f"  ETA {(self.total - done) / 1048576 / sp:5.0f}s"
            log(f"[{el:6.1f}s] {done/1048576:7.1f}/{self.total/1048576:.1f}MB "
                f"{pct:5.1f}%  {sp:6.2f} MB/s  conn {alive}/{self.conns_total}{eta}")
            write_status(self.total, done, sp, alive, self.conns_total, ranges=ranges, done_ranges=done_ranges)
            if time.time() - last > stall and done < self.total:
                log(f"[!] {time.time()-last:.0f}s 一个字节都没进来，判假死，主动停")
                self.fake_stall = True
                self.stop.set()
                return

    def finish(self):
        self.stop.set()


def _ranged_round(blocks, total_size, dest, endpoints, plan, retries, pf, stall,
                  etag="", deadline=None):
    """跑一轮并发。endpoints=源列表，plan=每个线程用第几个源。返回没下完的段。"""
    queue = blocks[:]
    qlock = threading.Condition()
    finished = []
    fail_streak = [0] * len(endpoints)
    ep_dead = [False] * len(endpoints)
    refresh = threading.Event()
    abort = threading.Event()
    state_lock = threading.Lock()
    state_path = dest + ".dl2state"
    total_workers = min(len(plan), max(1, len(blocks)))
    # IDM 式分区并发：把待下块按连续区间分成 N 组、逐层轮转出队，
    # 让每个连接各管文件的一段，而不是扎堆抢文件尾部的相邻小块。
    if total_workers > 1 and len(blocks) > total_workers:
        n = len(blocks)
        groups = [blocks[(i * n) // total_workers:((i + 1) * n) // total_workers]
                  for i in range(total_workers)]
        order = []
        for layer in range(max(len(g) for g in groups)):
            for g in groups:
                if layer < len(g):
                    order.append(g[layer])
        queue = order[::-1]
        log(f"[dl2] 分区并发：{total_workers} 个连接分别从 {len(groups)} 个不相邻区段开始")
    use_ramp = total_workers > 2          # 学 Gopeed 的 slow start：1→2→4… 每批连上再放开下一批
    ramp = {"pending": 0, "ready": 0}
    ramp_cond = threading.Condition()
    active = {}          # idx -> {pos, end, t0, yield}：正在下的段，供慢连接窃取用
    block_bounds = {b[0]: (b[1], b[2]) for b in blocks}
    def ranges_snapshot():
        with qlock:
            return [[int(a["pos"]), int(a["end"])] for a in active.values()]
    pf.ranges_provider = ranges_snapshot
    def done_ranges_snapshot():
        with qlock:
            out = [list(x) for x in pf.done_ranges_initial]
            for idx in finished:
                b = block_bounds.get(idx)
                if b:
                    out.append([b[0], b[1]])
            for idx, resume in partials.items():
                b = block_bounds.get(idx)
                if b and resume > b[0]:
                    hi = min(b[1], resume - 1)
                    if hi >= b[0]:
                        out.append([b[0], hi])
            for idx, a in active.items():
                b = block_bounds.get(idx)
                if b:
                    hi = min(b[1], a["pos"] - 1)
                    if hi >= b[0]:
                        out.append([b[0], hi])
            out.sort()
            merged = []
            for lo, hi in out:
                if merged and lo <= merged[-1][1] + 1:
                    if hi > merged[-1][1]:
                        merged[-1][1] = hi
                else:
                    merged.append([lo, hi])
            return merged
    pf.done_ranges_provider = done_ranges_snapshot
    errors = []

    partials = {}
    if os.path.exists(state_path):
        try:
            st0 = json.load(open(state_path, encoding="utf-8"))
            for k, v in (st0.get("partial") or {}).items():
                partials[int(k)] = int(v)
        except Exception:
            pass

    def save(ids):
        with state_lock:
            try:
                json.dump({"size": total_size, "done": sorted(ids),
                           "partial": {str(k): v for k, v in partials.items()},
                           "etag": etag},
                          open(state_path, "w", encoding="utf-8"))
            except Exception:
                pass

    def flush_partial(idx, seg_start, buf, used):
        """段没下完就断了：把已经拿到的字节先写盘，记下偏移，下次从这儿接着要。"""
        if not used or buf is None:
            return
        try:
            f = open(dest, "r+b", buffering=0)
            v = memoryview(buf)[:used]
            f.seek(seg_start)
            while v:
                n = f.write(v)
                if not n:
                    break
                v = v[n:]
            f.close()
            with qlock:
                partials[idx] = seg_start + used
            save(finished)
        except Exception:
            pass

    def take():
        while True:
            victim = None
            with qlock:
                if queue:
                    return queue.pop()
                now = time.time()
                for k, a in active.items():
                    rem = a["end"] - a["pos"] + 1
                    if rem > 512 * 1024 and now - a["t0"] > 3 and not a["yield"]:
                        if victim is None or rem > victim[1]:
                            victim = (k, rem)
                if victim is not None:
                    active[victim[0]]["yield"] = True
                has_active = bool(active)
                if has_active and victim is None:
                    qlock.wait(timeout=0.5)
            if victim is not None:
                log(f"[dl2] 空闲连接接走慢段 {victim[0]}（剩 {victim[1] / 1024:.0f}KB）")
            if not has_active:
                return None

    def worker(ep_idx):
        ep = endpoints[ep_idx]
        multi = len(endpoints) > 1
        pf.worker_in(1)
        fh = open(dest, "r+b", buffering=0)   # 无缓冲：整段一次 write，不再走 8KB 缓冲
        conn = None
        last_save = [0.0]
        signaled = [not use_ramp]

        def ramp_signal():
            if signaled[0]:
                return
            signaled[0] = True
            with ramp_cond:
                ramp["ready"] += 1
                if ramp["ready"] >= ramp["pending"]:
                    ramp_cond.notify_all()

        try:
            while (not abort.is_set() and not pf.stop.is_set() and not ep_dead[ep_idx]
                   and (deadline is None or time.time() < deadline)):
                blk = take()
                if blk is None:
                    return
                idx, start, end = blk
                with qlock:
                    resume_at = partials.get(idx)
                if resume_at and start < resume_at <= end:
                    start = resume_at
                seg_start = start
                used = 0
                buf = None
                want = end - start + 1
                ok = False
                requeued = False
                for attempt in range(1, retries + 1):
                    try:
                        if conn is None:
                            # 多源时读超时缩短到 5 秒：一个源憋着不发数据就赶紧踢掉
                            conn = open_conn(ep["scheme"], ep["host"], ep["port"],
                                             read_timeout=5.0 if multi else None)
                            ramp_signal()
                        conn.request("GET", ep["path"], headers=request_headers({
                            "Range": f"bytes={start}-{end}"}))
                        r = conn.getresponse()
                        if r.status == 200:
                            raise RuntimeError("ServerIgnoredRange")
                        if r.status in (401, 403, 410):
                            # 签名地址过期/没权限：这一轮作废，让上层重新取地址
                            with qlock:
                                queue.append(blk)
                            refresh.set()
                            log(f"[!] 源返回 HTTP {r.status}，可能是签名过期")
                            return
                        if r.status not in (206, 416):
                            raise IOError(f"HTTP {r.status}")
                        with qlock:
                            active[idx] = {"pos": start, "end": end,
                                           "t0": time.time(), "yield": False}
                        left = want
                        buf = bytearray(min(want, 4 * 1024 * 1024))
                        used = 0
                        seg_t0 = time.time()
                        # read1: 有多少先读多少，不再死等凑满 512KB——慢连接也能及时记账/被接走
                        read_chunk = getattr(r, "read1", r.read)
                        while left > 0:
                            b = read_chunk(min(READ_BUF, left))
                            if not b:
                                raise IOError("连接被断（断流）")
                            left -= len(b)
                            pf.add(len(b))
                            if len(endpoints) > 1:
                                el = time.time() - seg_t0
                                if el > 3.0 and len(b) + used > 0 and (used + len(b)) / el < MIN_SRC_RATE:
                                    raise SlowSource(f"{ep['label']} 只有 "
                                                     f"{(used+len(b))/el/1024:.0f}KB/s")
                            if used + len(b) > len(buf):
                                buf.extend(len(b))
                            buf[used:used + len(b)] = b
                            used += len(b)
                            with qlock:
                                a = active.get(idx)
                                if a is not None:
                                    a["pos"] = start + used
                                    gy = a.get("yield", False)
                                else:
                                    gy = False
                            if gy:
                                raise SegYield()
                        view = memoryview(buf)[:used]
                        fh.seek(start)
                        while view:
                            n = fh.write(view)
                            if not n:
                                raise IOError("写盘失败")
                            view = view[n:]
                        if r.will_close:
                            conn.close()
                            conn = None
                        ok = True
                        break
                    except SegYield:
                        flush_partial(idx, seg_start, buf, used)
                        with qlock:
                            active.pop(idx, None)
                            queue.append(blk)
                            qlock.notify_all()
                        requeued = True
                        break
                    except SlowSource as e:
                        ramp_signal()
                        flush_partial(idx, seg_start, buf, used)
                        with qlock:
                            active.pop(idx, None)
                            queue.append(blk)
                            qlock.notify_all()
                        ep_dead[ep_idx] = True
                        log(f"[!] 踢掉慢源：{e}")
                        return
                    except (TimeoutError, socket.timeout):
                        ramp_signal()
                        flush_partial(idx, seg_start, buf, used)
                        with qlock:
                            active.pop(idx, None)
                        if multi:
                            with qlock:
                                queue.append(blk)
                                qlock.notify_all()
                            ep_dead[ep_idx] = True
                            log(f"[!] 源 {ep['label']} 读超时，踢掉")
                            return
                        # 单源：当普通失败处理，重试这个段（不能把线程弄死）
                        with qlock:
                            ra = partials.get(idx)
                        if ra and start < ra <= end:
                            start = ra
                            want = end - start + 1
                            seg_start = start
                        try:
                            if conn:
                                conn.close()
                        except Exception:
                            pass
                        conn = None
                        # 这一段只要拿到过字节，就不算"连续失败"——否则断流服务器会被误判成死源
                        if used:
                            fail_streak[ep_idx] = 0
                        else:
                            fail_streak[ep_idx] += 1
                        if attempt == retries:
                            break
                        time.sleep(min(3.0, 0.5 * attempt))
                    except RuntimeError as e:
                        ramp_signal()
                        # 服务器不认 Range，整轮作废
                        abort.set()
                        with qlock:
                            active.pop(idx, None)
                        errors.append(e)
                        return
                    except Exception as e:
                        ramp_signal()
                        flush_partial(idx, seg_start, buf, used)
                        with qlock:
                            active.pop(idx, None)
                        with qlock:
                            ra = partials.get(idx)
                        if ra and start < ra <= end:
                            start = ra
                            want = end - start + 1
                            seg_start = start
                        try:
                            if conn:
                                conn.close()
                        except Exception:
                            pass
                        conn = None
                        if used:
                            fail_streak[ep_idx] = 0
                        else:
                            fail_streak[ep_idx] += 1
                        if attempt == retries:
                            break
                        time.sleep(min(3.0, 0.5 * attempt))
                if ok:
                    fail_streak[ep_idx] = 0
                    with qlock:
                        active.pop(idx, None)
                        finished.append(idx)
                        partials.pop(idx, None)
                        qlock.notify_all()
                    now = time.time()
                    if now - last_save[0] > 2.0:
                        last_save[0] = now
                        save(finished)
                elif requeued:
                    time.sleep(0.05)   # 让等着的空闲连接先拿到让出的段
                    continue
                else:
                    with qlock:
                        active.pop(idx, None)
                        queue.append(blk)  # 放回去，下一轮/换连接再试
                        qlock.notify_all()
                    if fail_streak[ep_idx] >= 3 and len(endpoints) > 1:
                        log(f"[!] 源 {ep['label']} 连续失败 {fail_streak[ep_idx]} 次，停掉这个源")
                        return
                    if fail_streak[ep_idx] >= max(6, len(plan) * 2):
                        log("[!] 连续失败太多次，这轮提前收工")
                        abort.set()
        finally:
            pf.worker_in(-1)
            try:
                fh.close()
            except Exception:
                pass
            try:
                if conn:
                    conn.close()
            except Exception:
                pass

    pf.conns_total = total_workers
    th = threading.Thread(target=pf.reporter, args=(stall,), daemon=True)
    th.start()
    ws = []

    def spawn_worker(i):
        w = threading.Thread(target=worker, args=(plan[i],), daemon=True)
        w.start()
        ws.append(w)

    if use_ramp:
        launched, batch = 0, 1
        while launched < total_workers:
            k = min(batch, total_workers - launched)
            with ramp_cond:
                ramp["pending"] = k
                ramp["ready"] = 0
            for j in range(k):
                spawn_worker(launched + j)
            with ramp_cond:
                end_t = time.time() + 3
                while ramp["ready"] < k:
                    left = end_t - time.time()
                    if left <= 0:
                        break
                    ramp_cond.wait(timeout=left)
            launched += k
            batch = min(total_workers, batch * 2)
    else:
        for i in range(total_workers):
            spawn_worker(i)
    for w in ws:
        w.join()
    pf.stop.set()
    time.sleep(0.1)
    if errors:
        raise errors[0]
    with qlock:
        return [b for b in blocks if b[0] not in finished], finished, refresh.is_set()


def download_ranged(url, info, dest, conns, seg_mb, retries, stall, etag=""):
    size = info["size"]
    scheme, host, port, path = split_target(info["final"])
    seg = max(256 * 1024, int(seg_mb * 1024 * 1024))
    blocks = [(i, i * seg, min((i + 1) * seg, size) - 1) for i in range((size + seg - 1) // seg)]

    state_path = dest + ".dl2state"
    done_ids = set()
    if os.path.exists(state_path) and os.path.exists(dest):
        try:
            st = json.load(open(state_path, encoding="utf-8"))
            if st.get("size") == size:
                done_ids = set(st.get("done", []))
        except Exception:
            done_ids = set()

    todo = [b for b in blocks if b[0] not in done_ids]
    already = sum(b[2] - b[1] + 1 for b in blocks if b[0] in done_ids)
    log(f"[dl2] {human(size)}  {len(blocks)} 段（{seg_mb:g}MB/段）  已有 {human(already)}  "
        f"待下 {len(todo)} 段  并发 {conns}")

    if os.path.exists(dest):
        with open(dest, "r+b") as f:
            f.truncate(size)
    else:
        with open(dest, "wb") as f:
            f.truncate(size)
    # 一开工就把状态文件立起来：这样中途被杀，下次一定走续传而不是「文件已存在，跳过」
    if not os.path.exists(state_path):
        try:
            json.dump({"size": size, "done": []}, open(state_path, "w", encoding="utf-8"))
        except OSError:
            pass

    pf = Progress(size)
    pf.done = already
    pf.done_ranges_initial = [[b[1], b[2]] for b in blocks if b[0] in done_ids]
    missing = todo
    eps = [{"scheme": scheme, "host": host, "port": port, "path": path, "label": host}]
    refreshes = 0
    for n in (conns, 2, 1):
        if not missing:
            break
        pf.stop.clear()
        pf.fake_stall = False
        if n != conns:
            log(f"[dl2] 降档到 {n} 连接，补剩下的 {len(missing)} 段")
        while True:
            try:
                plan = [0] * min(n, max(1, len(missing)))
                missing, _f, need_refresh = _ranged_round(
                    missing, size, dest, eps, plan, retries, pf, stall, etag=etag)
            except RuntimeError as e:
                if "ServerIgnoredRange" in str(e):
                    log("[dl2] 服务器不认 Range，改用单连接")
                    for p in (state_path, dest):
                        try:
                            os.remove(p)
                        except OSError:
                            pass
                    return False
                raise
            if not need_refresh:
                break
            refreshes += 1
            if refreshes > 3:
                log("[!] 地址反复失效（403），不再重取")
                return False
            log("[dl2] 重新解析原始链接，取新地址…")
            try:
                info2 = probe(url, timeout=10, retries=2)
            except Exception as e:
                log(f"[!] 重新解析失败：{type(e).__name__}: {e}")
                return False
            scheme, host, port, path = split_target(info2["final"])
            eps = [{"scheme": scheme, "host": host, "port": port, "path": path, "label": host}]
            if info2.get("etag") and etag and info2["etag"] != etag:
                log("[!] 文件在服务器上变了（ETag 不同），不能接着下")
                return False
            etag = info2.get("etag") or etag
        if pf.fake_stall:
            log("[dl2] 假死退出")
            break
    done = size - sum(b[2] - b[1] + 1 for b in missing)
    el = time.time() - pf.start
    log(f"[dl2] 收工：{human(done)}/{human(size)}  {el:.1f}s  "
        f"{done/1048576/max(0.1, el):.2f} MB/s 平均")
    if not missing:
        try:
            os.remove(state_path)
        except OSError:
            pass
        return True
    log(f"[!] 还差 {len(missing)} 段（约 {human(sum(b[2]-b[1]+1 for b in missing))}）；"
        f"原命令再跑一次可续传")
    return False


def download_multi(sources, dest, conns, seg_mb, retries, stall, etag="", extra_urls=None):
    """多源拼接：段共享队列，谁快谁多拿；速度不理想时边跑边补源。"""
    if not sources:
        return False
    size = sources[0]["size"]
    eps = []
    tried = set()
    for s in sources:
        scheme, host, port, path = split_target(s["final"])
        eps.append({"scheme": scheme, "host": host, "port": port, "path": path,
                    "label": s["label"]})
        tried.add(s["url"])
    seg = max(256 * 1024, int(seg_mb * 1024 * 1024))
    blocks = [(i, i * seg, min((i + 1) * seg, size) - 1) for i in range((size + seg - 1) // seg)]

    state_path = dest + ".dl2state"
    done_ids = set()
    if os.path.exists(state_path) and os.path.exists(dest):
        try:
            st = json.load(open(state_path, encoding="utf-8"))
            if st.get("size") == size:
                done_ids = set(st.get("done", []))
        except Exception:
            done_ids = set()
    todo = [b for b in blocks if b[0] not in done_ids]
    already = sum(b[2] - b[1] + 1 for b in blocks if b[0] in done_ids)
    log(f"[dl2] 多源 {len(eps)} 个 · {human(size)} · {len(blocks)} 段（{seg_mb:g}MB/段）"
        f" · 已有 {human(already)} · 待下 {len(todo)} 段 · 总并发 {conns}")
    for e in eps:
        log(f"       - {e['label']}")

    if os.path.exists(dest):
        with open(dest, "r+b") as f:
            f.truncate(size)
    else:
        with open(dest, "wb") as f:
            f.truncate(size)
    if not os.path.exists(state_path):
        try:
            json.dump({"size": size, "done": []}, open(state_path, "w", encoding="utf-8"))
        except OSError:
            pass

    pf = Progress(size)
    pf.done = already
    pf.done_ranges_initial = [[b[1], b[2]] for b in blocks if b[0] in done_ids]
    missing = todo
    pool = list(extra_urls or [])
    budget, peak, refreshes = 12.0, 0.0, 0
    round_no = 0
    no_prog = 0
    while missing:
        round_no += 1
        pf.stop.clear()
        pf.fake_stall = False
        before = pf.done
        plan = [i for i in range(len(eps)) for _ in range(max(1, conns // len(eps)))]
        t0 = time.time()
        try:
            missing, _f, need_refresh = _ranged_round(
                missing, size, dest, eps, plan, retries, pf, stall, etag=etag,
                deadline=t0 + budget)
        except RuntimeError as e:
            if "ServerIgnoredRange" in str(e):
                log("[dl2] 有源不认 Range，多源作废")
                for p in (state_path, dest):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
                return False
            raise
        dt = max(0.1, time.time() - t0)
        sp = (pf.done - before) / 1048576 / dt
        peak = max(peak, sp)
        log(f"[dl2] 第 {round_no} 轮：{sp:.2f} MB/s，还剩 {len(missing)} 段")
        if pf.done - before < 1024:
            no_prog += 1
            if no_prog >= 3:
                log("[!] 连续三轮一个字节都没进来，停（源可能都挂了）")
                break
        else:
            no_prog = 0
        if not missing or pf.fake_stall:
            break

        if need_refresh:
            refreshes += 1
            if refreshes > 3:
                log("[!] 地址反复失效（403），不再重取")
                return False
            log("[dl2] 有源地址失效，逐个重新解析…")
            neweps = []
            for i in range(len(eps)):
                s = sources[i] if i < len(sources) else None
                if not s:
                    continue
                try:
                    ni = probe(s["url"], timeout=10, retries=2)
                    if ni["size"] != size:
                        raise IOError("大小变了")
                    sch, h, p, pa = split_target(ni["final"])
                    neweps.append({"scheme": sch, "host": h, "port": p, "path": pa,
                                   "label": s["label"]})
                except Exception as ex:
                    log(f"       - {s['label']} 重取失败（{type(ex).__name__}），丢弃")
            if not neweps:
                return False
            eps = neweps
            continue

        # 速度不理想 → 边跑边补源（开头探失败的地址，现在可能连得上）
        if pool and (sp < 1.0 or sp < 0.7 * peak):
            added = []
            for u in list(pool):
                pool.remove(u)
                if u in tried:
                    continue
                try:
                    ni = probe(u, timeout=6, retries=1)
                    if ni["size"] != size or not ni["ranges"]:
                        continue
                    sch, h, p, pa = split_target(ni["final"])
                    if any(e["host"] == h and e["port"] == p and e["path"] == pa
                           for e in eps):
                        continue
                    lab = urllib.parse.urlsplit(u).hostname + "（后补）"
                    eps.append({"scheme": sch, "host": h, "port": p, "path": pa, "label": lab})
                    sources.append({"url": u, "final": ni["final"], "size": size, "label": lab})
                    tried.add(u)
                    added.append(urllib.parse.urlsplit(u).hostname)
                except Exception:
                    pass
            if added:
                log(f"[dl2] 补进 {len(added)} 个源：{'、'.join(added)}")
                budget = 20.0
                continue
            budget = min(budget * 1.5, 60)
        else:
            budget = min(budget * 2, 60)

    done = size - sum(b[2] - b[1] + 1 for b in missing)
    el = time.time() - pf.start
    log(f"[dl2] 收工：{human(done)}/{human(size)}  {el:.1f}s  "
        f"{done/1048576/max(0.1, el):.2f} MB/s 平均")
    if not missing:
        try:
            os.remove(state_path)
        except OSError:
            pass
        return True
    log(f"[!] 还差 {len(missing)} 段；原命令再跑一次可续传")
    return False


def download_blind(url, dest, stall=30):
    """兜底：服务器不给 Content-Length、或探测超时的时候，直接一股脑读到底。
    没有大小就做不了续传，只能老老实实流式写。"""
    t0 = time.time()
    wrote = 0
    try:
        req = urllib.request.Request(url, headers=request_headers())
        with urllib.request.urlopen(req, timeout=30) as r:
            total = int(r.headers.get("Content-Length") or 0)
            with open(dest, "wb") as f:
                last_report = t0
                last_byte = t0
                while True:
                    b = r.read(256 * 1024)
                    if not b:
                        break
                    f.write(b)
                    wrote += len(b)
                    now = time.time()
                    if now - last_byte > stall:
                        raise TimeoutError("假死")
                    last_byte = now
                    if now - last_report >= 2:
                        last_report = now
                        sp = wrote / 1048576 / max(0.2, now - t0)
                        log(f"[{now-t0:6.1f}s] <流式> {human(wrote)}  {sp:5.2f} MB/s")
            if total and wrote != total:
                raise IOError(f"大小不符 {wrote}/{total}")
        log(f"[dl2] 流式下完 {human(wrote)}，用时 {time.time()-t0:.1f}s")
        return True
    except Exception as e:
        log(f"[dl2] 流式下载失败：{type(e).__name__}: {e}")
        return False


def download_single(url, info, dest, retries, stall):
    """单连接兜底：服务器不支持 Range 时用。直接写 dest（调用方负责改名）。"""
    scheme, host, port, path = split_target(info["final"])
    size = info["size"]
    for attempt in range(1, retries + 1):
        try:
            offset = os.path.getsize(dest) if os.path.exists(dest) else 0
            conn = open_conn(scheme, host, port)
            # 没有 Content-Length 的响应靠连接关闭判断结束，所以强制 Connection: close
            headers = request_headers({"Connection": "close"})
            if offset:
                headers["Range"] = f"bytes={offset}-"
            conn.request("GET", path, headers=headers)
            r = conn.getresponse()
            if offset and r.status != 206:
                offset = 0
            got = offset
            t0 = time.time()
            last_report = t0
            last_byte = t0
            pf = Progress(size or 1)
            pf.done = offset
            with open(dest, "ab" if offset else "wb") as f:
                while True:
                    b = r.read(CHUNK)
                    if not b:
                        break
                    f.write(b)
                    got += len(b)
                    pf.add(len(b))
                    now = time.time()
                    if now - last_report >= 2:
                        last_report = now
                        sp = pf.speed()
                        log(f"[{now-t0:6.1f}s] {got/1048576:7.1f}/{(size or 0)/1048576:.1f}MB  "
                            f"{sp:6.2f} MB/s  （单连接）")
                    if now - last_byte > stall:
                        raise TimeoutError("假死")
                    last_byte = now
            conn.close()
            if size and got != size:
                raise IOError(f"大小不符 {got}/{size}")
            return True
        except Exception as e:
            log(f"[dl2] 单连接第 {attempt} 次失败：{type(e).__name__}: {e}")
            if attempt < retries:
                time.sleep(2)
    return False


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def check_download(path, expected_size, want_sha, url, name, auto_checksum=True):
    """校验已下好的 part；返回 (want_sha, code)，code 0=通过，2=大小/哈希不对。"""
    size = os.path.getsize(path)
    if expected_size and size != expected_size:
        log(f"[!] 大小不对：{size} / {expected_size}")
        return want_sha, 2
    if not want_sha and auto_checksum:
        try:
            found, src = find_checksum(url, name)
        except Exception:
            found, src = None, None
        if found:
            log(f"[dl2] 自动找到官方校验文件（{src.split('/')[-1]}），开始比对")
            want_sha = found
    if want_sha:
        got = sha256_of(path)
        if got != want_sha:
            log(f"[!] 哈希不对：\n  期望 {want_sha}\n  实得 {got}")
            return want_sha, 2
        log(f"[dl2] sha256 校验通过：{got}")
    return want_sha, 0


def candidates(url, use_mirror=True):
    host = urllib.parse.urlsplit(url).hostname or ""
    if not use_mirror:
        return [url]
    if host in GITHUB_HOSTS:
        return [m + url for m in GH_MIRRORS] + [url]
    if host == "huggingface.co":
        # HF 国内镜像：换个域名就能跑，不用走代理
        return ["https://hf-mirror.com" + url.split("huggingface.co", 1)[1], url]
    if host == "hf-mirror.com":
        # 反过来也认：走镜像时顺便把官方源当备选，能连上就是第二个源
        return [url, "https://huggingface.co" + url.split("hf-mirror.com", 1)[1]]
    return [url]


def run_video(url, outdir, opts):
    """视频模式：交给 yt-dlp（HLS/m3u8、DASH、加密流、自动合并都由它处理）。
    dl2 自己只下"一个文件"，视频站是成百上千个分片，不是它的活。"""
    import subprocess
    here = os.path.dirname(os.path.abspath(__file__))
    exe = os.path.join(here, "bin", "yt-dlp.exe")
    if not os.path.exists(exe):
        log(f"[video] 没装 yt-dlp：{exe}")
        return 1
    tmp = os.path.join(here, "tmp")
    os.makedirs(tmp, exist_ok=True)
    env = dict(os.environ, TEMP=tmp, TMP=tmp, PYTHONIOENCODING="utf-8")
    # yt-dlp 是外部 exe，在这个沙箱里只能写工作区；先落到 C 盘暂存再挪走
    # 每次运行独立暂存目录；dl2d 会传入固定目录，暂停/重试时 yt-dlp 仍能续传自己的分片
    stage = opts.get("video-stage") or os.path.join(tmp, "video", f"run-{os.getpid()}")
    os.makedirs(stage, exist_ok=True)
    ffbin = None
    for root, _dirs, files in os.walk(os.path.join(here, "ffmpeg")):
        if "ffmpeg.exe" in files:
            ffbin = root
            break
    cmd = [exe, "-P", stage, "-o", "%(title).100s [%(id)s].%(ext)s",
           "-N", "8", "--newline", "--no-mtime", "--no-warnings",
           "--progress-template",
           "download:DL2VID %(progress.downloaded_bytes)s %(progress.total_bytes)s %(progress.total_bytes_estimate)s %(progress.speed)s"]
    if ffbin:
        cmd += ["--ffmpeg-location", ffbin, "--merge-output-format", "mp4"]
    else:
        log("[video] 没找到 ffmpeg，分片视频可能合并不了")
    if "playlist" not in opts:
        cmd += ["--no-playlist"]
    if opts.get("fmt"):
        cmd += ["-f", opts["fmt"]]
    if "audio" in opts:
        cmd += ["-x", "--audio-format", "m4a"]
    if "list" in opts:
        cmd += ["-F"]
    for hk, hv in CUSTOM_HEADERS.items():
        cmd += ["--add-header", f"{hk}: {hv}"]
    cmd.append(url)
    log("[video] " + url)
    before = set(os.listdir(stage))
    write_status(0, 0, 0, 0, 8, "running")
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace", bufsize=1, env=env)
    def _num(tok):
        try:
            return max(0.0, float(tok))
        except (TypeError, ValueError):
            return 0.0
    for line in proc.stdout:
        print(line, end="", flush=True)
        if line.startswith("DL2VID "):
            p = line.split()
            if len(p) >= 5:
                done, total, est, speed = _num(p[1]), _num(p[2]), _num(p[3]), _num(p[4])
                write_status(int(total or est), int(done), speed / 1048576.0, 0, 8, "running")
    rc = proc.wait()
    if rc != 0:
        return rc
    if "list" in opts:      # 只是列清晰度，不会有文件产出
        return 0
    produced = []
    for fn in os.listdir(stage):
        if fn in before or fn.endswith((".part", ".ytdl", ".temp")):
            continue
        src = os.path.join(stage, fn)
        dst = os.path.join(outdir, fn)
        stem, ext = os.path.splitext(fn)
        n = 1
        while os.path.exists(dst):
            dst = os.path.join(outdir, f"{stem} ({n}){ext}")
            n += 1
        try:
            import shutil
            shutil.move(src, dst)
            log(f"[video] 已保存：{dst}（{human(os.path.getsize(dst))}）")
            produced.append({"path": dst, "size": os.path.getsize(dst)})
        except Exception as e:
            log(f"[video] 移动失败 {fn}：{type(e).__name__}: {e}（文件留在 {stage}）")
    if not produced:
        log(f"[video] 没有新文件产出，去 {stage} 看看")
    else:
        final_total = sum(x["size"] for x in produced)
        write_status(final_total, final_total, 0, 0, 8, "done")
    if opts.get("result-file"):
        try:
            res_tmp = opts["result-file"] + ".tmp"
            with open(res_tmp, "w", encoding="utf-8") as f:
                json.dump({"ok": bool(produced), "rc": rc, "files": produced}, f, ensure_ascii=False)
            os.replace(res_tmp, opts["result-file"])
        except OSError as e:
            log(f"[video] 写结果清单失败：{type(e).__name__}: {e}")
    return 0


def main():
    argv = sys.argv[1:]
    pos, opts, mirrors, header_args = [], {}, [], []
    for a in argv:
        if a.startswith("--"):
            k, _, v = a[2:].partition("=")
            if k in ("mirror", "source"):
                if v:
                    mirrors.append(v)
            elif k == "header":
                header_args.append(v)
            else:
                opts[k] = v if v else "1"
        else:
            pos.append(a)
    global CUSTOM_HEADERS
    CUSTOM_HEADERS = {}
    if opts.get("headers-file"):
        try:
            with open(opts["headers-file"], encoding="utf-8") as f:
                raw_headers = json.load(f)
            if not isinstance(raw_headers, dict):
                raise ValueError("not a JSON object")
            CUSTOM_HEADERS.update({str(k): str(v) for k, v in raw_headers.items()})
        except (OSError, ValueError) as e:
            log(f"[dl2] 读取请求头文件失败：{type(e).__name__}: {e}")
            return 1
    for h in header_args:
        if ":" not in h:
            log("[dl2] --header 要写成 \"Name: value\"")
            return 1
        k, v = h.split(":", 1)
        CUSTOM_HEADERS[k.strip()] = v.strip()
    for k, v in CUSTOM_HEADERS.items():
        if not k or any(c in k for c in "\r\n:") or any(c in v for c in "\r\n"):
            log("[dl2] 请求头里有非法换行或空名称")
            return 1
    if not pos:
        print(__doc__)
        return 1
    url = pos[0]
    outdir = pos[1] if len(pos) > 1 else (r"F:\下载" if os.path.isdir(r"F:\下载") else os.getcwd())
    name = safe_name(pos[2] if len(pos) > 2 else guess_name(url))
    conns = max(1, min(32, int(opts.get("conns", 8))))
    seg_mb = float(opts.get("seg", 2))
    retries = max(1, int(opts.get("retries", 3)))
    stall = float(opts.get("stall", 20))
    global READ_BUF
    READ_BUF = max(64, int(opts.get("read", 512))) * 1024
    want_sha = opts.get("sha256", "").lower()
    os.makedirs(outdir, exist_ok=True)
    dest = os.path.join(outdir, name)
    part = dest + ".part"
    STATUS["file"] = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                  "tmp", "dl2-status", f"{os.getpid()}.json")
    STATUS["url"] = url
    STATUS["dest"] = dest
    STATUS["t0"] = time.time()
    cleanup_stale(outdir, int(opts.get("cleanup-days", 7)))

    if "video" in opts:
        return run_video(url, outdir, opts)

    if "probe" in opts:
        try:
            info = probe(url, retries=retries)
            info["size_mb"] = round(info["size"] / 1048576, 1)
            log(json.dumps(info, ensure_ascii=False))
            return 0
        except Exception as e:
            log(json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"}, ensure_ascii=False))
            return 1

    state_path = part + ".dl2state"
    # 兼容老版本：老状态叫 dest.dl2state、半成品直接叫 dest
    legacy_state = dest + ".dl2state"
    if os.path.exists(legacy_state) and not os.path.exists(state_path):
        try:
            os.replace(legacy_state, state_path)
            if os.path.exists(dest) and not os.path.exists(part):
                os.replace(dest, part)
        except OSError:
            pass
    if (os.path.exists(dest) and os.path.getsize(dest) > 0
            and not os.path.exists(state_path) and "overwrite" not in opts):
        log(f"[dl2] 文件已存在且没有未完成的记录，跳过：{dest}  {human(os.path.getsize(dest))}")
        return 0
    if "no-resume" in opts:
        for p in (state_path, part):
            if os.path.exists(p):
                os.remove(p)
    elif os.path.exists(part) and not os.path.exists(state_path):
        # 有半成品但没有状态记录：没法判断下到哪了，删掉重下，别拼出坏文件
        log(f"[dl2] 发现无记录的半成品 {os.path.basename(part)}，删掉重下")
        try:
            os.remove(part)
        except OSError:
            pass

    t_all = time.time()
    is_gh = (urllib.parse.urlsplit(url).hostname or "") in GITHUB_HOSTS
    cands = candidates(url, use_mirror=("direct" not in opts))
    probed, used_url = [], None
    # 几个候选并行探，别让一个死链把总时间拖成 N 倍
    # 候选多于一个时用短超时（死链多半直接超时，等 8 秒太浪费）
    probe_to = 3 if len(cands) > 1 else 8
    probe_retry = 1 if len(cands) > 1 else 2
    slots = [None] * len(cands)

    def _probe_slot(i, u):
        try:
            t0 = time.time()
            inf = probe(u, timeout=probe_to, retries=probe_retry)
            inf["url"] = u
            inf["label"] = (urllib.parse.urlsplit(u).hostname if u != url else
                            urllib.parse.urlsplit(inf["final"]).hostname + "（主）")
            inf["probe_s"] = round(time.time() - t0, 1)
            slots[i] = inf
        except Exception as e:
            slots[i] = e

    ths = [threading.Thread(target=_probe_slot, args=(i, u), daemon=True)
           for i, u in enumerate(cands)]
    for t in ths:
        t.start()
    # 探测最多等 6 秒，超时的不等了（慢的那条走流式兜底）
    deadline = time.time() + 6
    for t in ths:
        t.join(timeout=max(0.0, deadline - time.time()))
    for i, u in enumerate(cands):
        got = slots[i]
        if got is None:
            log(f"[dl2] {urllib.parse.urlsplit(u).hostname} 探测超时，先不管它")
            continue
        if isinstance(got, dict):
            probed.append(got)
            if used_url is None:
                used_url = u
        elif got is not None:
            log(f"[dl2] {urllib.parse.urlsplit(u).hostname} 不通：{type(got).__name__}: {str(got)[:60]}")
    if not probed:
        log("[dl2] 探测都没成，改走流式兜底（没有大小就做不了续传）")
        for p in (part, state_path):
            try:
                os.remove(p)       # 盲下不能续传，旧状态不能留着和它混用
            except OSError:
                pass
        if download_blind(url, part) and os.path.exists(part):
            want_sha, rc = check_download(part, 0, want_sha, url, name, "no-checksum" not in opts)
            if rc:
                try:
                    os.remove(part)
                except OSError:
                    pass
                return rc
            os.replace(part, dest)
            size = os.path.getsize(dest)
            el = time.time() - t_all
            write_status(size, size, size / 1048576 / max(0.1, el), 0, conns, "done")
            log_download({"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "ok": True, "url": url,
                          "path": dest, "bytes": size, "seconds": round(el, 1),
                          "mbps": round(size / 1048576 / max(0.1, el), 2),
                          "sources": [], "sha256": want_sha or ""})
            log(json.dumps({"ok": True, "engine": "dl2-blind", "path": dest, "bytes": size,
                            "seconds": round(el, 1),
                            "mbps": round(size / 1048576 / max(0.1, el), 2)},
                           ensure_ascii=False))
            return 0
        log("[dl2] 所有地址都连不上，放弃。")
        return 1
    info = probed[0]

    log(f"[dl2] 大小 {human(info['size'])}  Range {'支持' if info['ranges'] else '不支持'}  "
        f"host {urllib.parse.urlsplit(info['final']).hostname}")

    # 状态里记的 ETag 跟这次探测不一致 → 服务器上的文件换了，旧进度作废
    if os.path.exists(state_path):
        try:
            st_old = json.load(open(state_path, encoding="utf-8"))
            if (st_old.get("etag") and info.get("etag")
                    and st_old["etag"] != info["etag"]):
                log("[!] 服务器上这个文件变了（ETag 不一致），旧进度作废，从头下")
                os.remove(state_path)
                if os.path.exists(part):
                    os.remove(part)
        except Exception:
            pass
    etag = info.get("etag", "")

    # 多源：GitHub 自动带镜像；--mirror 给的地址也探一遍。大小必须一致才拼
    sources, seen_final = [], set()
    for p in probed:
        if p["final"] in seen_final or p["size"] != info["size"] or not p["ranges"]:
            continue
        seen_final.add(p["final"])
        sources.append({"url": p["url"], "final": p["final"], "size": p["size"],
                        "label": p["label"]})
    for m in mirrors:
        if m in (s["url"] for s in sources):
            continue
        try:
            t0 = time.time()
            mi = probe(m, timeout=8, retries=2)
            if not mi["ranges"]:
                log(f"[dl2] 源 {urllib.parse.urlsplit(m).hostname} 不支持 Range，跳过")
                continue
            if mi["size"] != info["size"]:
                log(f"[dl2] 源 {urllib.parse.urlsplit(m).hostname} 大小不一致"
                    f"（{human(mi['size'])} vs {human(info['size'])}），跳过")
                continue
            if mi["final"] in seen_final:
                continue
            seen_final.add(mi["final"])
            sources.append({"url": m, "final": mi["final"], "size": mi["size"],
                            "label": urllib.parse.urlsplit(mi["final"]).hostname
                                     + f"（{time.time()-t0:.1f}s）"})
        except Exception as e:
            log(f"[dl2] 源 {urllib.parse.urlsplit(m).hostname} 不通（{type(e).__name__}），跳过")

    if len(sources) > 1:
        log(f"[dl2] 可用源 {len(sources)} 个：" +
            "、".join(s["label"] for s in sources))
    STATUS["sources"] = [s["label"] for s in sources]

    free = free_space(outdir)
    resuming = os.path.exists(state_path) or os.path.exists(part)
    if not resuming and info["size"] and free and free < info["size"] * 1.02 + 64 * 1024 * 1024:
        log(f"[!] 空间不够：要 {human(info['size'])}，{outdir} 只剩 {human(free)}，不下了")
        return 1

    ok = False
    used_urls = {s["url"] for s in sources}
    extra = [u for u in cands + mirrors if u not in used_urls]
    if "seg" not in opts and info["size"] and extra == [] and len(sources) == 1:
        # 每条连接至少分到 4 段：默认 2MB 段在 24MB/8 连接时只有 12 段（先 8 后 4），
        # 尾巴空转；实测 400KB/s 限速下从 10.6s 降到 8.1s（对标 aria2 3.16MB/s）
        seg_mb = max(0.25, min(2.0, info["size"] / 1048576 / (conns * 4)))
        log(f"[dl2] 段自动 {seg_mb:g}MB（{conns} 连接，避免尾巴空转）")
    # 就算只探到一个源，只要还有备选地址，也走多源那套——它能在半路把后补源拉进来
    if info["ranges"] and info["size"] > 1024 * 1024 and (len(sources) >= 2 or extra):
        if "seg" not in opts:
            seg_mb = 0.5   # 小段：慢源拿一段不会拖住整体
            log("[dl2] 段自动改成 0.5MB（慢源不会拖住快源）")
        try:
            ok = download_multi(sources, part, conns, seg_mb, retries, stall, etag=etag,
                                extra_urls=extra)
        except Exception as e:
            log(f"[dl2] 多源出错：{type(e).__name__}: {e}")
            ok = False
        if not ok and not os.path.exists(state_path):
            log("[dl2] 多源没成，退回单源")
            ok = download_ranged(used_url, info, part, conns, seg_mb, retries, stall, etag=etag)
            if not ok and not os.path.exists(state_path):
                log("[dl2] 多连接没成，改用单连接")
                ok = download_single(used_url, info, part, retries, stall)
    elif info["ranges"] and info["size"] > 1024 * 1024:
        try:
            ok = download_ranged(used_url, info, part, conns, seg_mb, retries, stall, etag=etag)
        except Exception as e:
            log(f"[dl2] 多连接出错：{type(e).__name__}: {e}")
            ok = False
        if not ok and not os.path.exists(state_path):
            ok = download_single(used_url, info, part, retries, stall)
    else:
        if not info["size"]:
            # 服务器不肯说大小（chunked），直接流式读到 EOF
            log("[dl2] 服务器没给文件大小，走流式下载")
            ok = download_blind(used_url, part, stall=max(stall, 30))
        else:
            ok = download_single(used_url, info, part, retries, stall)

    if not ok:
        log(json.dumps({"ok": False, "url": used_url, "path": dest}, ensure_ascii=False))
        write_status(info["size"], os.path.getsize(part) if os.path.exists(part) else 0,
                     0, 0, conns, "fail")
        log_download({"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "ok": False,
                      "url": used_url, "path": dest, "bytes": info["size"]})
        return 1
    if not os.path.exists(part):
        log("[dl2] 下载文件不存在，放弃")
        return 1
    size = os.path.getsize(part)
    src_names = [s["label"] for s in sources]
    want_sha, rc = check_download(part, info["size"], want_sha, used_url, name,
                                  "no-checksum" not in opts)
    if rc:
        try:
            os.remove(part)
        except OSError:
            pass
        return rc
    os.replace(part, dest)     # 全部校验通过才改成正式文件名
    el = time.time() - t_all
    write_status(size, size, size / 1048576 / max(0.1, el), 0, conns, "done")
    log_download({"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "ok": True, "url": used_url,
                  "path": dest, "bytes": size, "seconds": round(el, 1),
                  "mbps": round(size / 1048576 / max(0.1, el), 2),
                  "sources": src_names, "sha256": want_sha or ""})
    log(json.dumps({"ok": True, "engine": "dl2", "path": dest, "bytes": size,
                    "seconds": round(el, 1), "mbps": round(size / 1048576 / max(0.1, el), 2)},
                   ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
