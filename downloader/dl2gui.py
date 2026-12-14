# -*- coding: utf-8 -*-
r"""dl2gui.py -- dl2 的桌面监控窗口（tkinter，不装任何东西）。

启动：tools\下载面板.cmd（双击，不弹黑框）

刷新策略：**只更新数字，不重建控件**（重建会闪）。
它只读 dl2 每 2 秒写的状态文件 tools\tmp\dl2-status\*.json，不干扰下载本身。
"""
import json
import os
import subprocess
import threading
import time
import tkinter as tk
import ctypes
from tkinter import ttk

HERE = os.path.dirname(os.path.abspath(__file__))
STATUS_DIR = os.path.join(HERE, "tmp", "dl2-status")
RECORD = os.path.join(HERE, "下载记录.jsonl")

BG = "#14161a"
CARD = "#1d2127"
FG = "#e6e8ea"
DIM = "#8b939c"
ACC = "#60a5fa"
OK = "#4ade80"
BAD = "#f87171"
WARN = "#fbbf24"


def human(n):
    n = float(n or 0)
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} TB"


def dur(s):
    s = max(0, int(s))
    return f"{s//60}:{s%60:02d}"


def pid_alive(pid):
    """进程还在不在——不在就把状态标成中断，免得面板显示幽灵任务。"""
    if not pid:
        return False
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, int(pid))
    if not h:
        return False
    try:
        code = ctypes.c_ulong()
        k.GetExitCodeProcess(h, ctypes.byref(code))
        return code.value == 259
    finally:
        k.CloseHandle(h)


def collect():
    items = []
    now = time.time()
    if os.path.isdir(STATUS_DIR):
        for fn in os.listdir(STATUS_DIR):
            if not fn.endswith(".json"):
                continue
            path = os.path.join(STATUS_DIR, fn)
            try:
                d = json.load(open(path, encoding="utf-8"))
            except Exception:
                continue
            age = now - d.get("ts", 0)
            if age > 120 and d.get("state") == "running":
                continue
            alive = pid_alive(d.get("pid"))
            # 进程没了、文件又放了一阵的，直接删掉，别在面板里挂着
            if not alive and age > 300:
                try:
                    os.remove(path)
                except OSError:
                    pass
                continue
            if not alive and not d.get("total"):
                continue          # 0 字节的残渣，没意义
            d["stale"] = age > 15
            d["elapsed"] = now - d.get("t0", now)
            d["name"] = os.path.basename(d.get("dest") or d.get("url") or fn)
            d["key"] = str(d.get("pid") or fn)
            if d.get("state") == "running" and not alive:
                d["state"] = "fail"
                d["stale"] = True
            items.append(d)
    items.sort(key=lambda x: (x.get("state") != "running", -x.get("t0", 0)))
    return items


def history(n=6):
    out = []
    if os.path.exists(RECORD):
        try:
            with open(RECORD, encoding="utf-8") as f:
                for ln in f.readlines()[-n:]:
                    ln = ln.strip()
                    if ln:
                        d = json.loads(ln)
                        d["name"] = os.path.basename(d.get("path", ""))
                        out.append(d)
        except Exception:
            pass
    return list(reversed(out))


class App:
    def __init__(self, root):
        self.root = root
        root.title("dl2 下载面板")
        root.geometry("640x470")
        root.minsize(520, 320)
        root.configure(bg=BG)

        st = ttk.Style()
        try:
            st.theme_use("default")
        except Exception:
            pass
        st.configure("x.Horizontal.TProgressbar", troughcolor="#2a2f37",
                     bordercolor="#2a2f37", lightcolor=ACC, darkcolor=ACC, thickness=8)

        self.head = tk.Label(root, text="", bg=BG, fg=DIM, anchor="w",
                             font=("Microsoft YaHei", 9))
        self.head.pack(fill="x", padx=16, pady=(10, 6))

        self.body = tk.Frame(root, bg=BG)
        self.body.pack(fill="both", expand=True, padx=14, pady=0)

        self.empty = tk.Label(self.body, text="现在没有正在下的任务",
                              bg=BG, fg=DIM, font=("Microsoft YaHei", 11), justify="center")
        self.hist_box = tk.Frame(self.body, bg=BG)
        self.hist_title = tk.Label(self.hist_box, text="最近记录", bg=BG, fg=DIM, anchor="w",
                                   font=("Microsoft YaHei", 9))
        self.hist_title.pack(fill="x", pady=(8, 2))
        self.hist_lines = tk.Label(self.hist_box, text="", bg=BG, fg=DIM, anchor="w",
                                   justify="left", font=("Consolas", 8))
        self.hist_lines.pack(fill="x")

        self.cards = {}          # key -> dict(控件)
        self.hist_sig = None
        self.refresh()

    # ---------- 卡片只建一次，之后只改数值 ----------
    def make_card(self):
        f = tk.Frame(self.body, bg=CARD, padx=12, pady=10)
        top = tk.Frame(f, bg=CARD)
        top.pack(fill="x")
        name = tk.Label(top, text="", bg=CARD, fg=FG, anchor="w",
                        font=("Microsoft YaHei", 10, "bold"))
        name.pack(side="left", fill="x", expand=True)
        pct = tk.Label(top, text="", bg=CARD, fg=ACC, font=("Segoe UI", 10, "bold"))
        pct.pack(side="right")
        bar = ttk.Progressbar(f, style="x.Horizontal.TProgressbar", maximum=100, value=0)
        bar.pack(fill="x", pady=(8, 6))
        meta = tk.Label(f, text="", bg=CARD, fg=DIM, anchor="w", font=("Microsoft YaHei", 8))
        meta.pack(fill="x")
        src = tk.Label(f, text="", bg=CARD, fg=DIM, anchor="w", font=("Microsoft YaHei", 8))
        src.pack(fill="x")
        return {"frame": f, "name": name, "pct": pct, "bar": bar, "meta": meta, "src": src}

    def update_card(self, w, d):
        total = d.get("total") or 0
        done = d.get("done") or 0
        pct = (done / total * 100) if total else 0
        state = d.get("state", "running")
        color = OK if state == "done" else BAD if state == "fail" else (WARN if d.get("stale") else ACC)
        w["name"].config(text=d["name"])
        w["pct"].config(text=f"{pct:.1f}%", fg=color)
        w["bar"].config(value=pct)
        speed = d.get("speed", 0)
        eta = f" · 剩 {dur((total-done)/1048576/speed)}" if (speed > 0.05 and total > done) else ""
        state_txt = {"running": "下载中", "done": "已完成", "fail": "失败"}.get(state, state)
        if d.get("stale") and state == "running":
            state_txt = "卡住？"
        w["meta"].config(
            text=f"{state_txt} · {human(done)} / {human(total)} · {speed:.2f} MB/s"
                 f" · 连接 {d.get('conns',0)}/{d.get('conns_total',0)}{eta}"
                 f" · 用时 {dur(d.get('elapsed',0))}")
        srcs = d.get("sources") or []
        w["src"].config(text=("源：" + " · ".join(srcs)) if srcs else "")

    def refresh(self):
        try:
            items = collect()
            keys = set()
            for d in items:
                k = d["key"]
                keys.add(k)
                if k not in self.cards:
                    self.cards[k] = self.make_card()
                self.update_card(self.cards[k], d)
            for k in list(self.cards):
                if k not in keys:
                    self.cards[k]["frame"].destroy()
                    del self.cards[k]
            # 保持顺序：卡片的 pack 顺序按首次出现，先来先上
            for k in keys:
                self.cards[k]["frame"].pack(fill="x", pady=4)

            if items:
                self.empty.pack_forget()
                self.hist_box.pack(fill="x", pady=(4, 8))
            else:
                if not self.empty.winfo_ismapped():
                    self.empty.pack(pady=30)
                self.hist_box.pack(fill="x", pady=(4, 8))

            hm = history()
            sig = tuple((r.get("ts"), r.get("name"), r.get("ok")) for r in hm)
            if sig != self.hist_sig:
                self.hist_sig = sig
                lines = []
                for r in hm:
                    mark = "✓" if r.get("ok") else "✗"
                    lines.append(f"{mark} {r.get('ts','')}  {human(r.get('bytes'))}  "
                                 f"{r.get('seconds','')}s  {r['name'][:46]}")
                self.hist_lines.config(text="\n".join(lines) or "还没记录",
                                       fg=DIM)
            speed = sum(x.get("speed", 0) for x in items if x.get("state") == "running")
            self.head.config(text=f"共 {len(items)} 个任务 · 总速度 {speed:.2f} MB/s"
                                  f" · {time.strftime('%H:%M:%S')}")
        except Exception as e:      # 面板自己别崩
            self.head.config(text=f"面板出错：{type(e).__name__}: {e}")
        self.root.after(1000, self.refresh)


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
