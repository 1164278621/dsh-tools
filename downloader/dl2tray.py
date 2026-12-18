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
LIGHT = {"bg": "#f7f7f7", "card": "#ffffff", "border": "#d8d8d8", "fg": "#1b1b1b",
         "dim": "#686868", "accent": "#0067c0", "accent_soft": "#e6f1fc",
         "track": "#e0e0e0", "ok": "#0e7a3a", "ok_soft": "#e8f5ec", "bad": "#c42b1c"}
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
    W = 356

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
        self._shown_at = 0.0
        self._anim_until = 0.0
        self._had_focus = False
        self._was_down = False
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
        # 先在隐藏状态把窗口放到屏幕右缘外，再显示，避免第一帧先闪在终点
        self._place(_s(self.W), self._last_h, _s(self.W) + _s(30))
        self.win.deiconify()
        self.win.lift()
        self.win.attributes("-topmost", True)
        try:
            self.win.focus_force()
        except tk.TclError:
            pass
        self.visible = True
        self._shown_at = time.time()
        self._anim_until = self._shown_at + 0.38
        self._had_focus = False
        self._was_down = False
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
        f = _font("msyh", 8.5)
        tw = draw.textlength(text, font=f)
        bw, bh = int(tw + _s(11)), _s(18)
        x0 = int(right - bw)
        fill, fg = (pal["track"], pal["dim"]) if danger else (pal["accent_soft"], pal["accent"])
        draw.rounded_rectangle((x0, y, x0 + bw, y + bh), radius=_s(6), fill=fill)
        draw.text((x0 + bw / 2, y + _s(2)), text, font=f, fill=fg, anchor="ma")
        self.hit[(action, tid)] = (x0, y, x0 + bw, y + bh)
        return x0

    def _draw_task(self, draw, x, y, w, task, pal):
        h = _s(88)
        draw.rounded_rectangle((x, y, x + w, y + h), radius=_s(12), fill=pal["card"],
                               outline=pal["border"], width=max(1, _s(1)))
        pad = _s(11)
        fname = _font("msyh", 11.2, True)
        fnum = _font("msyh", 10.5, True)
        fmeta = _font("msyh", 8.6)
        state = task["state"]
        pct = float(task.get("pct") or 0)
        is_done, is_fail, is_paused = state == "done", state == "failed", state == "paused"
        accent = pal["ok"] if is_done else pal["bad"] if is_fail else pal["dim"] if is_paused else pal["accent"]
        right_edge = x + w - pad
        pct_txt = "失败" if is_fail else ("排队" if state == "queued" else f"{pct:.0f}%")
        draw.text((right_edge, y + _s(9)), pct_txt, font=fnum, fill=accent, anchor="ra")
        title = _fit(task.get("name") or "download", fname,
                     w - 2 * pad - int(draw.textlength(pct_txt, font=fnum)) - _s(7))
        draw.text((x + pad, y + _s(8)), title, font=fname, fill=pal["fg"])
        bx, by, bw, bh = x + pad, y + _s(31), w - 2 * pad, _s(4)
        draw.rounded_rectangle((bx, by, bx + bw, by + bh), radius=bh // 2, fill=pal["track"])
        fillw = bw if is_fail else int(bw * max(0.0, min(1.0, pct / 100.0)))
        if fillw > 0:
            draw.rounded_rectangle((bx, by, bx + max(fillw, bh), by + bh), radius=bh // 2, fill=accent)
        # 信息行：左文字，右小按钮（暂停/继续/重试/取消）
        bottom_y = y + _s(57)
        actions = []
        if state == "running":
            tail = f"{human(task.get('done'))} / {human(task.get('total'))}"
            if task.get("eta") is not None:
                tail += " · " + eta_text(task["eta"])
            actions = [("暂停", "pause", False), ("取消", "cancel", True)]
        elif state == "queued":
            tail = "排队中，马上开始"
            actions = [("取消", "cancel", True)]
        elif is_paused:
            tail = "已暂停 · " + human(task.get("done"))
            actions = [("继续", "resume", False), ("取消", "cancel", True)]
        elif is_fail:
            tail = task.get("error") or "下载失败"
            actions = [("重试", "resume", False), ("取消", "cancel", True)]
        elif is_done:
            secs = max(0.1, (task.get("ended") or 0) - (task.get("started") or 0))
            tail = f"已完成 · {human(task.get('total') or task.get('done'))} · {secs:.1f} 秒"
        else:
            tail = "已取消"
        right_cursor = right_edge
        for text, action, danger in reversed(actions):
            # reversed 后先画最右，仍保持主要动作在左、取消在最右
            right_cursor = self._draw_button(draw, text, right_cursor, bottom_y - _s(1), pal,
                                             action, task["id"], danger) - _s(4)
        avail = max(_s(30), right_cursor - bx - _s(4))
        draw.text((bx, bottom_y + _s(1)), _fit(tail, fmeta, avail), font=fmeta,
                  fill=pal["bad"] if is_fail else pal["dim"])

    def _render(self, snap):
        pal = self.palette
        connected = bool(snap.get("browser_connected"))
        items, more, mode = self._items_to_show(snap)
        W = _s(self.W)
        pad = _s(13)
        header_h = _s(62)
        top = _s(62)
        card_h = _s(88)
        gap = _s(8)
        footer_h = _s(42)
        n = len(items)
        extra = _s(18) if more else 0
        body_h = max(_s(128) if mode == "empty" else 0, n * (card_h + gap) - (gap if n else 0)) + extra
        H = header_h + body_h + (0 if mode == "empty" else footer_h)
        img = Image.new("RGB", (W, H), KEY_RGB)
        d = ImageDraw.Draw(img)
        # 白色 Fluent 浮窗：贴边浅灰细线、10px 圆角（Twinkle Tray 的 flyout 宽 216px）
        d.rounded_rectangle((0, 0, W - 1, H - 1), radius=_s(11), fill=pal["bg"],
                            outline="#bcbcbc", width=max(1, _s(1)))
        # 顶栏
        ix, iy, isz = pad, _s(13), _s(25)
        d.rounded_rectangle((ix, iy, ix + isz, iy + isz), radius=_s(7), fill=pal["accent"])
        d.text((ix + isz // 2, iy + isz // 2 - _s(1)), "↓", font=_font("msyh", 17, True), fill="#ffffff", anchor="mm")
        d.text((pad + _s(34), _s(9)), "dl2 下载", font=_font("msyh", 14.5, True), fill=pal["fg"])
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
        if mode != "empty":
            d.text((pad + _s(35), _s(32)), sub, font=_font("msyh", 8.2), fill=pal["dim"])
        self.hit = {}
        y = top
        self.last_regions = []
        for task in items:
            self._draw_task(d, pad, y, W - 2 * pad, task, pal)
            y += card_h + gap
        if more:
            d.text((W // 2, y + _s(1)), f"还有 {more} 个任务在排队…", font=_font("msyh", 8.2),
                   fill=pal["dim"], anchor="mt")
            y += extra
        if mode == "empty":
            ecx, ecy = W // 2, top + _s(21)
            d.ellipse((ecx - _s(20), ecy - _s(20), ecx + _s(20), ecy + _s(20)), fill="#e3f0fd")
            d.text((ecx, ecy - _s(1)), "↓", font=_font("msyh", 22, True), fill=pal["accent"], anchor="mm")
            d.text((W // 2, top + _s(48)), "没有下载任务", font=_font("msyh", 11.5, True),
                   fill=pal["fg"], anchor="mt")
        if mode != "empty":
            fy = H - footer_h
            d.line((pad, fy, W - pad, fy), fill=pal["border"], width=max(1, _s(1)))
            dot_x, dot_y = pad + _s(3), fy + _s(21)
            d.ellipse((dot_x - _s(3.5), dot_y - _s(3.5), dot_x + _s(3.5), dot_y + _s(3.5)),
                      fill="#12965d" if connected else "#aaaaaa")
            d.text((pad + _s(11), fy + _s(13)), "Edge 已接管" if connected else "Edge 未连接",
                   font=_font("msyh", 9), fill=pal["fg"])
            self.hit["details"] = (W - pad - _s(74), fy + _s(5), W - pad + _s(3), fy + _s(36))
            d.text((W - pad, fy + _s(13)), "管理台 ↗", font=_font("msyh", 9, True), fill=pal["accent"], anchor="ra")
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
            if self.visible and time.time() >= self._anim_until and time.time() - self._shown_at > 0.35:
                try:
                    u = ctypes.windll.user32
                    u.GetForegroundWindow.restype = wintypes.HWND
                    u.GetAncestor.restype = wintypes.HWND
                    hwnd = u.GetAncestor(self.win.winfo_id(), 2)
                    fg = int(u.GetForegroundWindow() or 0)
                    if fg == int(hwnd or 0):
                        self._had_focus = True
                    elif self._had_focus:
                        self.hide()
                    down = bool(u.GetAsyncKeyState(0x01) & 0x8000)
                    if down and not self._was_down:
                        pt = wintypes.POINT()
                        rc = wintypes.RECT()
                        u.GetCursorPos(ctypes.byref(pt))
                        u.GetWindowRect(hwnd, ctypes.byref(rc))
                        if not (rc.left <= pt.x <= rc.right and rc.top <= pt.y <= rc.bottom):
                            self.hide()
                    self._was_down = down
                except Exception:
                    pass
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
            self.root.after(80 if self.visible else 300, self.poll)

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
