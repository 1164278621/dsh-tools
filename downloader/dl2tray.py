# -*- coding: utf-8 -*-
r"""dl2tray.py -- dl2 的 Windows 托盘图标 + 右下角进度浮窗。

点托盘图标弹出一个 Win11 风格的圆角小面板（贴在任务栏上方、屏幕右下角）。
所有数据来自同进程的 dl2d.Manager；只做显示，不直接改下载状态。
"""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
import winreg

HERE = Path(__file__).resolve().parent
for _lib in (HERE / "pylibs2", HERE / "pylibs"):
    if _lib.is_dir():
        sys.path.insert(0, str(_lib))

from PIL import Image, ImageDraw, ImageFont, ImageTk
import pystray

FONT_DIR = Path(r"C:\Windows\Fonts")
LIGHT = {"bg": "#0d1c37", "card": "#172b4d", "border": "#2d486f", "fg": "#f5f9ff",
         "dim": "#9cb2d4", "accent": "#62d8ff", "accent_soft": "#204574",
         "track": "#2a456b", "ok": "#65e5b6", "ok_soft": "#123d3c", "bad": "#ff8798"}
DARK = dict(LIGHT)
KEY = "#010203"       # wm_attributes -transparentcolor：窗口外沿变透明
KEY_RGB = (1, 2, 3)
logical = 1.0


def _theme():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return LIGHT if winreg.QueryValueEx(k, "AppsUseLightTheme")[0] else DARK
    except OSError:
        return LIGHT


def _font(name, size, bold=False):
    # 中文必须用雅黑；纯数字也用同一个，混排基线稳定
    path = FONT_DIR / ("msyhbd.ttc" if bold else "msyh.ttc")
    try:
        return ImageFont.truetype(str(path), max(8, int(round(size * logical))))
    except OSError:
        return ImageFont.load_default()


def _s(v):
    return int(round(v * logical))


def human(n):
    n = float(n or 0)
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} TB"


def eta_text(sec):
    if sec is None:
        return ""
    sec = max(0, int(sec))
    if sec < 60:
        return f"{sec} 秒"
    if sec < 3600:
        return f"{sec // 60} 分 {sec % 60} 秒"
    return f"{sec // 3600} 小时 {sec % 3600 // 60} 分"


def _fit(text, font, width):
    if font.getlength(text) <= width:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if font.getlength(text[:mid] + "…") <= width:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo] + "…"


def _task_icon(active, pct, state):
    """托盘 16px 小图标：蓝底白箭头；下载中在外圈画进度；完成变绿勾；空闲灰蓝。"""
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    if state == "done":
        color = "#0f9d58"
    elif state == "failed":
        color = "#c42b1c"
    elif state == "paused":
        color = "#b26a00"
    elif active:
        color = "#0067c0"
    else:
        color = "#526b83"
    d.ellipse((5, 5, 59, 59), fill=color)
    if state == "paused":
        d.rounded_rectangle((20, 17, 28, 47), radius=3, fill="white")
        d.rounded_rectangle((36, 17, 44, 47), radius=3, fill="white")
    elif state in ("done", "failed"):
        if state == "done":
            d.line([(17, 33), (28, 43), (47, 22)], fill="white", width=7, joint="curve")
        else:
            d.line([(21, 21), (43, 43)], fill="white", width=7)
            d.line([(43, 21), (21, 43)], fill="white", width=7)
    else:
        d.polygon([(32, 49), (49, 30), (38, 30), (38, 15), (26, 15), (26, 30), (15, 30)], fill="white")
        if active and pct > 0:
            end = -90 + max(0.02, min(0.9999, pct / 100.0)) * 360
            d.arc((7, 7, 57, 57), start=-90, end=end, fill="#9dd8ff", width=5)
    return img.resize((32, 32), Image.Resampling.LANCZOS)


def _open_details(port=8765):
    """打开本机管理台：SoybeanAdmin 模板界面，由 dl2d 同源提供。"""
    import webbrowser
    url = f"http://127.0.0.1:{port}/"
    candidates = []
    for env in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        base = os.environ.get(env)
        if base:
            candidates.append(Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe")
    try:
        for exe in candidates:
            if exe.is_file():
                subprocess.Popen([str(exe), f"--app={url}", "--window-size=1440,980"])
                return
        webbrowser.open(url)
    except Exception:
        pass


class TrayUI:
    W = 388

    def __init__(self, manager, token, port):
        self.manager = manager
        self.token = token
        self.port = port
        self.palette = _theme()
        self.root = tk.Tk()
        self.root.withdraw()
        self.win = None
        self.canvas = None
        self.photo = None
        self.visible = False
        self.commands = queue.Queue()
        self.prev_active = set()
        self.prev_done = set()
        self.rendered = (0, 0)
        self.hit = {}
        self.closing = False
        self.last_snap = None
        self._make_icon()
        self.icon.run_detached()
        self.poll()
        self.root.mainloop()

    def _cmd(self, action):
        self.commands.put(action)

    def _make_icon(self):
        menu = pystray.Menu(
            pystray.MenuItem("打开下载进度", lambda i, x: self._cmd("toggle"), default=True),
            pystray.MenuItem("打开下载管理台", lambda i, x: self._cmd("details")),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出 dl2 下载助手", lambda i, x: self._cmd("quit")),
        )
        self.icon = pystray.Icon("dl2", _task_icon(False, 0, "idle"), "dl2 下载", menu)

    def _ensure_window(self):
        if self.win is not None:
            return
        self.win = tk.Toplevel(self.root)
        self.win.title("dl2 下载")
        self.win.overrideredirect(True)
        self.win.configure(bg=KEY)
        self.win.attributes("-topmost", True)
        try:
            self.win.attributes("-transparentcolor", KEY)
        except tk.TclError:
            pass
        self.canvas = tk.Canvas(self.win, bg=KEY, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.win.bind("<Escape>", lambda e: self.hide())
        self.win.bind("<Button-1>", self._click)
        self.win.protocol("WM_DELETE_WINDOW", self.hide)

    def _click(self, event):
        for name, (x0, y0, x1, y1) in self.hit.items():
            if x0 <= event.x <= x1 and y0 <= event.y <= y1:
                if name == "details":
                    _open_details(self.port)
                elif name == "close":
                    self.hide()
                elif isinstance(name, tuple):
                    self._task_action(name[1], name[0])
                break

    def _task_action(self, tid, action):
        try:
            self.manager.action(tid, action)
        except Exception as e:
            try:
                from dl2d import log
                log(f"tray action {action} {tid}: {type(e).__name__}: {e}")
            except Exception:
                pass
        self._render(self.manager.snapshot())

    def show(self):
        self._ensure_window()
        snap = self.manager.snapshot()
        self._render(snap)
        self.win.deiconify()
        self.win.lift()
        self.win.attributes("-topmost", True)
        try:
            self.win.focus_force()
        except tk.TclError:
            pass
        self.visible = True
        self._animate_in(0)

    def _animate_in(self, step):
        """Twinkle Tray 式：从屏幕右缘向左滑入，ease-out 收尾。"""
        if not self.visible:
            return
        frames = 12
        t = min(1.0, step / frames)
        ease = 1 - (1 - t) ** 3
        dx = int((1 - ease) * (_s(self.W) + _s(30)))
        self._place(_s(self.W), self._last_h, dx)
        if step < frames:
            self.root.after(16, lambda: self._animate_in(step + 1))

    def hide(self):
        if self.win is not None:
            self.win.withdraw()
        self.visible = False

    def _workarea(self):
        rect = wintypes.RECT()
        ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)
        return rect.left, rect.top, rect.right, rect.bottom

    def _place(self, w, h, dx=0):
        _, _, right, bottom = self._workarea()
        x = max(0, right - w - _s(12) + dx)
        y = max(0, bottom - h - _s(10))
        self.win.geometry(f"{w}x{h}+{x}+{y}")

    def _items_to_show(self, snap, max_cards=3):
        items = snap.get("items", [])
        order = {"running": 0, "queued": 1, "paused": 2, "failed": 3}
        active = [x for x in items if x["state"] in order]
        if active:
            active.sort(key=lambda x: (order[x["state"]], x.get("created", 0)))
            more = max(0, len(active) - max_cards)
            return active[:max_cards], more, "active"
        now = snap.get("now", time.time())
        recent = [x for x in items if x["state"] == "done" and now - (x.get("ended") or 0) < 20]
        recent.sort(key=lambda x: x.get("ended", 0))
        return recent[-2:], 0, "recent" if recent else "empty"

    def _draw_button(self, draw, text, right, y, pal, action, tid, danger=False):
        f = _font("msyh", 9.2)
        tw = draw.textlength(text, font=f)
        bw, bh = int(tw + _s(14)), _s(20)
        x0 = int(right - bw)
        fill = pal["accent_soft"]
        fg = pal["accent"]
        if danger:
            fill, fg = pal["track"], pal["dim"]
        draw.rounded_rectangle((x0, y, x0 + bw, y + bh), radius=_s(7), fill=fill)
        draw.text((x0 + bw / 2, y + _s(2)), text, font=f, fill=fg, anchor="ma")
        self.hit[(action, tid)] = (x0, y, x0 + bw, y + bh)
        return x0

    def _draw_task(self, draw, x, y, w, task, pal, is_last=False):
        h = _s(78)
        draw.rounded_rectangle((x, y, x + w, y + h), radius=_s(13), fill=pal["card"],
                               outline=pal["border"], width=max(1, _s(1)))
        pad = _s(14)
        fname = _font("msyh", 13.5, True)
        fnum = _font("msyh", 12)
        fmeta = _font("msyh", 9.5)
        state = task["state"]
        pct = float(task.get("pct") or 0)
        is_done = state == "done"
        is_fail = state == "failed"
        is_paused = state == "paused"
        accent = pal["ok"] if is_done else pal["bad"] if is_fail else pal["dim"] if is_paused else pal["accent"]
        # 右上角：百分比/状态 + 小按钮（继续、暂停、重试、取消）
        right_edge = x + w - pad
        pct_txt = "失败" if is_fail else ("排队" if state == "queued" else f"{pct:.0f}%")
        draw.text((right_edge, y + _s(11)), pct_txt, font=fnum, fill=accent, anchor="ra")
        controls_left = right_edge - int(draw.textlength(pct_txt, font=fnum)) - _s(7)
        if state == "running":
            for text, act, danger in (("暂停", "pause", False), ("取消", "cancel", True)):
                controls_left = self._draw_button(draw, text, controls_left, y + _s(7), pal, act,
                                                 task["id"], danger) - _s(5)
        elif state == "queued":
            controls_left = self._draw_button(draw, "取消", controls_left, y + _s(7), pal,
                                              "cancel", task["id"], True) - _s(5)
        elif is_paused:
            for text, act, danger in (("继续", "resume", False), ("取消", "cancel", True)):
                controls_left = self._draw_button(draw, text, controls_left, y + _s(7), pal, act,
                                                 task["id"], danger) - _s(5)
        elif is_fail:
            for text, act, danger in (("重试", "resume", False), ("取消", "cancel", True)):
                controls_left = self._draw_button(draw, text, controls_left, y + _s(7), pal, act,
                                                 task["id"], danger) - _s(5)
        title = task.get("name") or "download"
        title = _fit(title, fname, max(_s(40), controls_left - x - pad - _s(5)))
        draw.text((x + pad, y + _s(10)), title, font=fname, fill=pal["fg"])

        # 进度轨道
        bx, by, bw, bh = x + pad, y + _s(39), w - 2 * pad, _s(6)
        draw.rounded_rectangle((bx, by, bx + bw, by + bh), radius=bh // 2, fill=pal["track"])
        if is_fail:
            fillw = bw
        else:
            fillw = int(bw * max(0.0, min(1.0, pct / 100.0)))
        if fillw > 0:
            draw.rounded_rectangle((bx, by, bx + max(fillw, bh), by + bh),
                                   radius=bh // 2, fill=accent)
        if state == "running":
            speed = float(task.get("speed") or 0)
            total, done = task.get("total") or 0, task.get("done") or 0
            left = f"{human(done)} / {human(total)}" if total else "正在获取大小…"
            tail = []
            if speed > 0.005:
                tail.append(f"{speed:.2f} MB/s")
            if task.get("eta") is not None:
                tail.append("剩 " + eta_text(task["eta"]))
            if task.get("conns_total"):
                tail.append(f"{task.get('conns', 0)} 连接")
            right_txt = " · ".join(tail)
            draw.text((bx, y + _s(53)), left, font=fmeta, fill=pal["dim"])
            if right_txt:
                draw.text((bx + bw, y + _s(53)), right_txt, font=fmeta,
                          fill=pal["dim"], anchor="ra")
        elif state == "queued":
            draw.text((bx, y + _s(53)), "排队中 · 马上交给下载引擎", font=fmeta, fill=pal["dim"])
        elif is_paused:
            txt = f"已暂停 · {human(task.get('done'))} / {human(task.get('total'))}"
            draw.text((bx, y + _s(53)), txt, font=fmeta, fill=pal["dim"])
        elif is_done:
            secs = max(0.1, (task.get("ended") or 0) - (task.get("started") or 0))
            txt = f"已完成 · {human(task.get('total') or task.get('done'))} · {secs:.1f} 秒"
            draw.text((bx, y + _s(53)), txt, font=fmeta, fill=pal["ok"])
        else:
            err = _fit(task.get("error") or "下载失败", fmeta, bw)
            draw.text((bx, y + _s(53)), err, font=fmeta, fill=pal["bad"])

    def _render(self, snap):
        pal = self.palette
        connected = bool(snap.get("browser_connected"))
        items, more, mode = self._items_to_show(snap)
        W = _s(self.W)
        pad = _s(18)
        header_h = _s(88)
        top = _s(86)
        card_h = _s(78)
        gap = _s(10)
        footer_h = _s(58)
        n = len(items)
        extra = _s(24) if more else 0
        body_h = max(_s(134) if mode == "empty" else 0, n * (card_h + gap) - (gap if n else 0)) + extra
        H = header_h + body_h + footer_h
        # 深蓝渐变底卡，圆角外保持 KEY 透明
        grad = Image.new("RGB", (W, H), pal["bg"])
        gd = ImageDraw.Draw(grad)
        c1, c2 = (10, 20, 43), (19, 45, 84)
        for yy in range(H):
            t = yy / max(1, H - 1)
            gd.line((0, yy, W, yy), fill=(int(c1[0] + (c2[0] - c1[0]) * t), int(c1[1] + (c2[1] - c1[1]) * t), int(c1[2] + (c2[2] - c1[2]) * t)))
        gd.ellipse((W - _s(145), -_s(58), W + _s(48), _s(135)), fill=(24, 54, 99))
        gd.ellipse((W - _s(94), _s(30), W + _s(42), _s(166)), fill=(28, 73, 122))
        gd.ellipse((-_s(80), H - _s(96), _s(95), H + _s(42)), fill=(15, 39, 74))
        mask = Image.new("L", (W, H), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, W - 1, H - 1), radius=_s(24), fill=255)
        img = Image.new("RGB", (W, H), KEY_RGB)
        img.paste(grad, (0, 0), mask)
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((0, 0, W - 1, H - 1), radius=_s(24), outline="#2a4269", width=max(1, _s(1)))
        # 顶部品牌区
        bx, by, bs = pad, _s(18), _s(34)
        d.rounded_rectangle((bx - _s(3), by - _s(3), bx + bs + _s(3), by + bs + _s(3)), radius=_s(12), fill="#173b68")
        d.rounded_rectangle((bx, by, bx + bs, by + bs), radius=_s(10), fill="#2f8fff")
        cx, cy = bx + bs // 2, by + bs // 2
        d.polygon([(cx, cy + _s(10)), (cx + _s(8.5), cy - _s(1)), (cx + _s(3.2), cy - _s(1)),
                   (cx + _s(3.2), cy - _s(10)), (cx - _s(3.2), cy - _s(10)),
                   (cx - _s(3.2), cy - _s(1)), (cx - _s(8.5), cy - _s(1))], fill="#ffffff")
        d.ellipse((bx + bs - _s(9), by - _s(2), bx + bs + _s(1), by + _s(8)), fill="#62e4ff")
        d.text((pad + _s(46), _s(13)), "dl2 下载", font=_font("msyh", 18, True), fill=pal["fg"])
        speed = float(snap.get("total_speed") or 0)
        n_active = snap.get("active", 0) + snap.get("queued", 0) + snap.get("paused", 0) + snap.get("failed", 0)
        if not n_active:
            sub = "一切就绪 · 随时接管下载"
        elif speed > 0.005:
            sub = f"{n_active} 个任务 · 合计 {speed:.2f} MB/s"
        elif snap.get("paused", 0) and not snap.get("failed", 0):
            sub = f"{snap.get('paused')} 个任务已暂停"
        else:
            sub = f"{n_active} 个任务 · 当前无下载"
        d.text((pad + _s(47), _s(43)), sub, font=_font("msyh", 9.2), fill=pal["dim"])
        self.hit = {"close": (_s(326), _s(12), _s(370), _s(50))}
        d.text((_s(359), _s(17)), "×", font=_font("msyh", 18), fill="#a9bddb", anchor="ra")

        y = top
        self.last_regions = []
        for task in items:
            self._draw_task(d, pad, y, W - 2 * pad, task, pal)
            y += card_h + gap
        if more:
            d.text((W // 2, y + _s(2)), f"还有 {more} 个任务在排队…",
                   font=_font("msyh", 9.5), fill=pal["dim"], anchor="mt")
            y += extra
        if mode == "empty":
            ecx, ecy = W // 2, top + _s(30)
            d.ellipse((ecx - _s(29), ecy - _s(29), ecx + _s(29), ecy + _s(29)), fill="#15345e")
            d.ellipse((ecx - _s(24), ecy - _s(24), ecx + _s(24), ecy + _s(24)), outline="#366397", width=max(1, _s(1)))
            d.rounded_rectangle((ecx - _s(3), ecy - _s(12), ecx + _s(3), ecy + _s(6)), radius=_s(3), fill="#72dfff")
            d.polygon([(ecx - _s(9), ecy + _s(2)), (ecx + _s(9), ecy + _s(2)), (ecx, ecy + _s(12))], fill="#72dfff")
            d.text((W // 2, top + _s(68)), "现在没有下载任务", font=_font("msyh", 14, True),
                   fill=pal["fg"], anchor="mt")
            hint = "在 Edge 里点下载，会自动交给 dl2" if connected else "Edge 插件未连接，请在扩展页加载 dl2ext"
            d.text((W // 2, top + _s(94)), hint, font=_font("msyh", 9.5),
                   fill=pal["dim"], anchor="mt")

        # 底部状态条 + 进入管理台的小胶囊
        fy = H - footer_h
        d.line((pad, fy, W - pad, fy), fill="#2b4266", width=max(1, _s(1)))
        dot_x, dot_y = pad + _s(4), fy + _s(29)
        d.ellipse((dot_x - _s(5), dot_y - _s(5), dot_x + _s(5), dot_y + _s(5)), fill="#123c48" if connected else "#3d3441")
        d.ellipse((dot_x - _s(2.2), dot_y - _s(2.2), dot_x + _s(2.2), dot_y + _s(2.2)), fill=pal["ok"] if connected else pal["bad"])
        d.text((pad + _s(15), fy + _s(19)), "Edge 已接管" if connected else "Edge 未连接",
               font=_font("msyh", 10), fill="#deecff")
        bw = _s(118)
        pill = (W - pad - bw, fy + _s(14), W - pad, fy + _s(42))
        d.rounded_rectangle(pill, radius=_s(14), fill="#1b3d6c", outline="#3a6396", width=max(1, _s(1)))
        d.text((W - pad - bw // 2, fy + _s(19)), "下载管理台 ↗", font=_font("msyh", 9.6, True), fill="#8de4ff", anchor="mt")
        self.hit["details"] = (pill[0] - _s(2), pill[1] - _s(4), pill[2] + _s(2), pill[3] + _s(4))

        self._last_h = H
        self.photo = ImageTk.PhotoImage(img)
        self.canvas.configure(width=W, height=H)
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, anchor="nw", image=self.photo)
        self._place(W, H)
        self.rendered = (time.time(), len(items))

    def _update_icon(self, snap):
        items = snap.get("items", [])
        active = [x for x in items if x["state"] == "running"]
        queued = snap.get("queued", 0)
        if active:
            done = sum(x.get("done", 0) for x in active)
            total = sum(x.get("total", 0) for x in active)
            pct = done / total * 100 if total else 0
            img = _task_icon(True, pct, "running")
            title = f"dl2 · {pct:.0f}% · {snap.get('total_speed', 0):.2f} MB/s"
            if queued:
                title += f" · 排队 {queued}"
        elif queued:
            img, title = _task_icon(True, 0, "running"), f"dl2 · 排队 {queued}"
        elif snap.get("paused", 0):
            img, title = _task_icon(False, 0, "paused"), f"dl2 · 已暂停 {snap.get('paused')} 个任务"
        elif snap.get("failed", 0):
            img, title = _task_icon(False, 0, "failed"), f"dl2 · {snap.get('failed')} 个任务失败"
        else:
            recent = [x for x in items if x["state"] == "done" and time.time() - (x.get("ended") or 0) < 10]
            last = recent[-1] if recent else None
            if last and last["state"] == "done":
                img = _task_icon(False, 100, "done")
                title = f"dl2 · 已完成 {last.get('name', '')}"
            elif last:
                img, title = _task_icon(False, 0, "failed"), "dl2 · 下载失败"
            else:
                img, title = _task_icon(False, 0, "idle"), "dl2 下载 · 空闲"
        self.icon.icon = img
        self.icon.title = title[:120]

    def poll(self):
        if self.closing:
            return
        try:
            while True:
                try:
                    cmd = self.commands.get_nowait()
                except queue.Empty:
                    break
                if cmd == "toggle":
                    self.hide() if self.visible else self.show()
                elif cmd == "details":
                    _open_details(self.port)
                elif cmd == "quit":
                    if self.manager.request_exit():
                        self._finish()
                        return
                    try:
                        self.icon.notify("还有任务在下载，等完成后才能退出。", "dl2 下载助手")
                    except Exception:
                        pass
            if getattr(self.manager, "show_requested", False):
                self.manager.show_requested = False
                self.show()
            snap = self.manager.snapshot()
            self.last_snap = snap
            self._update_icon(snap)
            if self.visible and time.time() - self.rendered[0] >= 0.45:
                self._render(snap)
            if self.manager.exit_event.is_set():
                self._finish()
                return
        except Exception as e:
            try:
                from dl2d import log
                log(f"tray poll: {type(e).__name__}: {e}")
            except Exception:
                pass
        if not self.closing:
            self.root.after(300, self.poll)

    def _finish(self):
        if self.closing:
            return
        self.closing = True
        try:
            self.icon.stop()
        except Exception:
            pass
        try:
            self.root.quit()
            self.root.destroy()
        except Exception:
            pass


def run_tray(manager, token, port):
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass
    global logical
    try:
        logical = max(1.0, ctypes.windll.user32.GetDpiForSystem() / 96.0)
    except Exception:
        logical = 1.0
    TrayUI(manager, token, port)
