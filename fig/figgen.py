#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""figgen.py -- one renderer for all teaching figures, driven by a JSON spec.
Before this, every lecture got its own throwaway fig_dayNN.py (21 of them) with the
same style block (white bg / 1600px / 微软雅黑 / lw 2 / grid alpha .3) and the same
six failure modes (mathtext \begin{cases}, \sqrt3, missing glyph, 1601px width...).

usage:
  tools\py.cmd tools\fig\figgen.py spec.json [-o out.png]

spec.json:
{
  "out": "img/x.png",
  "title": "拉格朗日中值定理",
  "size": [1600, 900],
  "xlim": [-1, 6], "ylim": [-1, 5],
  "grid": true,
  "items": [
    {"type": "line",  "xy": [[0,0],[2,4],[4,3]], "color": "#1f6feb", "lw": 2.4, "label": "f(x)"},
    {"type": "point", "xy": [2,4], "color": "#d1242f", "r": 30},
    {"type": "text",  "xy": [2,4], "text": "A(2,4)", "dx": 12, "dy": -16},
    {"type": "arrow", "xy": [[0,0],[3,0]], "color": "#57606a"},
    {"type": "rect",  "xy": [[0,0],[1,1]], "fill": "#ddf4ff", "alpha": .5},
    {"type": "hline", "y": 2, "color": "#8c959f", "ls": "--"},
    {"type": "vline", "x": 3, "color": "#8c959f", "ls": "--"}
  ],
  "legend": true
}

Exit: 0 ok, 1 assertion failed.
"""
import json
import sys
import os
import argparse

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager as fm

FONT_CANDIDATES = [r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf"]
PAPER = "#FFFFFF"
INK = "#1f2328"


def pick_font():
    for f in FONT_CANDIDATES:
        if os.path.exists(f):
            fm.fontManager.addfont(f)
            return fm.FontProperties(fname=f)
    return None


def draw(spec, out_path):
    w, h = spec.get("size", [1600, 900])
    dpi = 100
    fig = plt.figure(figsize=(w / dpi, h / dpi), dpi=dpi, facecolor=PAPER)
    ax = fig.add_axes([0.06, 0.08, 0.90, 0.84])
    ax.set_facecolor(PAPER)
    fp = pick_font()
    if fp:
        ax.tick_params(labelsize=13)
        for lbl in ax.get_xticklabels() + ax.get_yticklabels():
            lbl.set_fontproperties(fp)

    if spec.get("xlim"):
        ax.set_xlim(*spec["xlim"])
    if spec.get("ylim"):
        ax.set_ylim(*spec["ylim"])
    if spec.get("grid", True):
        ax.grid(True, alpha=0.3, lw=1)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    ax.axhline(0, color="#8c959f", lw=1.2)
    ax.axvline(0, color="#8c959f", lw=1.2)

    for it in spec.get("items", []):
        t = it.get("type")
        color = it.get("color", INK)
        lw = it.get("lw", 2.2)
        if t == "line":
            xs = [p[0] for p in it["xy"]]
            ys = [p[1] for p in it["xy"]]
            ax.plot(xs, ys, color=color, lw=lw, ls=it.get("ls", "-"),
                    label=it.get("label"), zorder=3)
            if fp and it.get("label"):
                ax.legend(prop=fp, frameon=False, loc=it.get("legend_loc", "best"))
        elif t == "point":
            ax.scatter([it["xy"][0]], [it["xy"][1]], s=it.get("r", 40), color=color, zorder=5)
        elif t == "text":
            tx, ty = it["xy"]
            # dx/dy are PIXEL offsets, not data units (data-unit offsets put labels
            # outside the axes and matplotlib silently clips them)
            ax.annotate(it["text"], xy=(tx, ty), xytext=(it.get("dx", 10), it.get("dy", 10)),
                        textcoords="offset points", color=color,
                        fontsize=it.get("size", 15), fontproperties=fp,
                        ha=it.get("ha", "left"), va=it.get("va", "bottom"), zorder=6,
                        annotation_clip=False,
                        bbox=dict(boxstyle="round,pad=0.2", fc=PAPER, ec="none", alpha=.85))
        elif t == "arrow":
            (x1, y1), (x2, y2) = it["xy"][0], it["xy"][1]
            ax.annotate("", xy=(x2, y2), xytext=(x1, y1),
                        arrowprops=dict(arrowstyle="->", color=color, lw=lw))
        elif t == "hline":
            ax.axhline(it["y"], color=color, lw=lw, ls=it.get("ls", "--"))
        elif t == "vline":
            ax.axvline(it["x"], color=color, lw=lw, ls=it.get("ls", "--"))
        elif t == "rect":
            (x1, y1), (x2, y2) = it["xy"][0], it["xy"][1]
            ax.add_patch(plt.Rectangle((min(x1, x2), min(y1, y2)), abs(x2 - x1), abs(y2 - y1),
                                       facecolor=it.get("fill", "#ddf4ff"),
                                       edgecolor=it.get("edge", "none"),
                                       alpha=it.get("alpha", .5), zorder=1))
        else:
            raise SystemExit(f"unknown item type: {t}")

    if spec.get("title"):
        fig.text(0.06, 0.955, spec["title"], fontsize=22, color=INK,
                 fontproperties=fp, ha="left", va="center")

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    fig.savefig(out_path, dpi=dpi, facecolor=PAPER)
    plt.close(fig)


def verify(out_path, want_w):
    from PIL import Image
    im = Image.open(out_path).convert("RGB")
    w, h = im.size
    px = im.load()
    corners = [px[2, 2], px[w - 3, 2], px[2, h - 3], px[w - 3, h - 3]]
    white_corners = all(c == (255, 255, 255) for c in corners)
    small = im.resize((max(1, w // 8), max(1, h // 8)))
    sw, sh = small.size
    px2 = small.load()
    ink = 0
    total = sw * sh
    for yy in range(sh):
        for xx in range(sw):
            r, g, b = px2[xx, yy]
            if (r + g + b) < 700:
                ink += 1
    ratio = ink / max(1, total)
    ok = (w == want_w) and white_corners and ratio > 0.01
    return {"width": w, "height": h, "white_corners": white_corners,
            "ink_ratio": round(ratio, 4), "ok": ok}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("spec")
    ap.add_argument("-o", "--out", default="")
    a = ap.parse_args()
    spec = json.load(open(a.spec, "r", encoding="utf-8-sig"))
    out = a.out or spec.get("out") or (os.path.splitext(a.spec)[0] + ".png")
    draw(spec, out)
    rep = verify(out, spec.get("size", [1600, 900])[0])
    rep["file"] = out
    print(json.dumps(rep, ensure_ascii=False))
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
