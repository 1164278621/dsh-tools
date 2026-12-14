#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""md_lint.py -- one command instead of five hand-written checks.

Replaces the ad-hoc "chars / BOM / banned tokens / duplicate paragraphs / ### count"
block that was retyped in at least 7 sessions.

usage:
  python md_lint.py FILE [FILE ...] [--profile md|tts] [--json] [--quiet]

profiles:
  md   -- markdown 讲义 / 文档
  tts  -- 口播稿 (will be read by 微信读书 TTS)

exit code: 0 = no FAIL, 1 = at least one FAIL
"""
import argparse
import hashlib
import json
import os
import re
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# symbols that TTS reads out loud as garbage
TTS_BAD = "＝=→←↑↓′″℃×÷≥≤≠≈≦≧√∛∫∑∏∂∞±⋯…°·※§¶†‡•○●◆■□▲△▽★☆⚡✅❌🔒①②③④⑤"
TTS_BAD_SET = set(TTS_BAD)

QUOTE_PAIRS = [("“", "”"), ("‘", "’"), ("「", "」"), ("（", ")"), ("【", "】")]

EN_RUN = re.compile(r"[A-Za-z]*[a-z][A-Za-z]{2,}")
BARE_NUM = re.compile(r"(?<![\d.,:：-])\d{5,}(?![\d.,%-])")
COLON_HEAD = re.compile(r"^[^：:]{2,20}[：:].+")
# inline math / code may legally contain '|' (e.g. $|f|\le M$), so mask before counting
MASK_RE = re.compile(r"\$[^$\n]*\$|`[^`\n]*`|\\\|")


def mask(line):
    return MASK_RE.sub("_", line)


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def lint(path, profile="md", max_chars=0):
    fails, warns, stats = [], [], {}
    raw = open(path, "rb").read()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        return [("decode", "FAIL", f"not valid UTF-8: {e}")], [], {"bytes": len(raw)}

    stats["bytes"] = len(raw)
    stats["chars"] = len(text)
    stats["bom"] = raw.startswith(b"\xef\xbb\xbf")

    if stats["bom"]:
        warns.append(("bom", "WARN", "file starts with UTF-8 BOM"))
    if max_chars and stats["chars"] > max_chars:
        warns.append(("length", "WARN", f"{stats['chars']} chars > limit {max_chars}"))

    n_dollar = text.count("$")
    if n_dollar % 2:
        fails.append(("dollar", "FAIL", f"{n_dollar} '$' (odd) -> formula pairing broken"))

    n_fence = len(re.findall(r"^```", text, re.M))
    if n_fence % 2:
        fails.append(("fence", "FAIL", f"{n_fence} code fences (odd)"))

    # markdown table column consistency
    lines = text.split("\n")
    block = []
    for i, line in enumerate(lines + [""]):
        if line.strip().startswith("|"):
            block.append((i + 1, line))
            continue
        if len(block) >= 2:
            counts = {len(mask(l).strip().strip("|").split("|")) for _, l in block}
            if len(counts) > 1:
                fails.append(("table", "FAIL", f"table at line {block[0][0]}: column counts {sorted(counts)}"))
        block = []

    # duplicate paragraphs
    paras = {}
    for p in re.split(r"\n\s*\n", text):
        key = re.sub(r"\s+", "", p)
        if len(key) >= 20:
            paras[key] = paras.get(key, 0) + 1
    dups = [k for k, v in paras.items() if v > 1]
    if dups:
        fails.append(("dup_para", "FAIL", f"{len(dups)} duplicated paragraph(s), e.g. {dups[0][:30]}..."))

    n_h3 = len(re.findall(r"^###\s", text, re.M))
    stats["h3"] = n_h3
    stats["h2"] = len(re.findall(r"^##\s", text, re.M))

    if profile == "tts":
        bad = {}
        for ch in text:
            if ch in TTS_BAD_SET:
                bad[ch] = bad.get(ch, 0) + 1
        if bad:
            top = ", ".join(f"{k}x{v}" for k, v in sorted(bad.items(), key=lambda kv: -kv[1])[:8])
            fails.append(("tts_symbols", "FAIL", f"TTS will misread {len(bad)} symbol kinds: {top}"))

        for opener, closer in QUOTE_PAIRS:
            a, b = text.count(opener), text.count(closer)
            if a != b:
                fails.append(("quote", "FAIL", f"quote pair {opener}{closer}: {a} vs {b}"))

        en = EN_RUN.findall(text)
        if len(en) > 3:
            warns.append(("english", "WARN", f"{len(en)} latin runs (3+ letters): {', '.join(sorted(set(en))[:6])}"))

        nums = BARE_NUM.findall(text)
        if nums:
            warns.append(("numbers", "WARN", f"{len(nums)} long number runs: {', '.join(nums[:5])}"))

        colon = [l for l in lines if COLON_HEAD.match(l.strip()) and not l.strip().startswith(("#", "-", "|", ">"))]
        if len(colon) > max(2, len(lines) // 40):
            warns.append(("colon_list", "WARN", f"{len(colon)} '标题：内容' style lines (he asked for connected speech)"))
    else:
        if n_h3 == 0 and stats["chars"] > 2000:
            warns.append(("h3", "WARN", "no '###' section markers"))

    return fails, warns, stats


def main():
    ap = argparse.ArgumentParser(description="lint markdown / TTS scripts")
    ap.add_argument("files", nargs="+")
    ap.add_argument("--profile", choices=["md", "tts"], default="md")
    ap.add_argument("--max-chars", type=int, default=0)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    report = []
    bad = 0
    targets = []
    for f in args.files:
        if os.path.isdir(f):
            for dirpath, _, names in os.walk(f):
                for n in sorted(names):
                    if n.lower().endswith((".md", ".txt")):
                        targets.append(os.path.join(dirpath, n))
        else:
            targets.append(f)

    for f in targets:
        fails, warns, stats = lint(f, args.profile, args.max_chars)
        if fails:
            bad += 1
        report.append({"file": f, "profile": args.profile, "stats": stats,
                       "fails": [{"code": c, "level": l, "msg": m} for c, l, m in fails],
                       "warns": [{"code": c, "level": l, "msg": m} for c, l, m in warns]})
        if not args.json:
            mark = "FAIL" if fails else ("WARN" if warns else "PASS")
            print(f"[{mark}] {f}  chars={stats.get('chars', 0)}  ###={stats.get('h3', 0)}")
            for c, l, m in fails + warns:
                print(f"    - {l} {c}: {m}")

    if args.json:
        print(json.dumps({"ok": bad == 0, "files": report}, ensure_ascii=False, indent=1))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
