#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""insert_u.py -- insert-only edits with proof.

The pattern used on 18 lectures ("只增不改"): insert a block after an anchor line,
then prove nothing else changed. Done by hand it cost ~450 tool calls and still
needed a human to eyeball the diff.

usage:
  python insert_u.py --file X.md --anchor "**答案**：" --block blk.md [--id speed]
                     [--after|--before] [--contains] [--dry-run] [--no-backup]

Guarantees:
  * idempotent: if the marker <!-- insert:ID --> is already present, nothing changes
  * assertion: inserted blocks == anchor lines found
  * assertion: removing the inserted lines reproduces the original bytes exactly
"""
import argparse
import difflib
import hashlib
import json
import os
import sys
import time

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def sha(b):
    return hashlib.sha256(b).hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", required=True)
    ap.add_argument("--anchor", required=True)
    ap.add_argument("--block", required=True)
    ap.add_argument("--id", default="insert")
    ap.add_argument("--after", action="store_true", default=True)
    ap.add_argument("--before", dest="after", action="store_false")
    ap.add_argument("--contains", action="store_true", help="anchor may be part of a line")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-backup", action="store_true")
    a = ap.parse_args()

    marker = f"<!-- insert:{a.id} -->"
    with open(a.file, "rb") as f:
        original = f.read()
    text = original.decode("utf-8")
    block = open(a.block, "r", encoding="utf-8").read().strip("\n")

    if marker in text:
        print(json.dumps({"file": a.file, "status": "already", "chars": len(text)}, ensure_ascii=False))
        return 0

    lines = text.split("\n")
    idx = []
    for i, line in enumerate(lines):
        hit = (a.anchor in line) if a.contains else (line.strip() == a.anchor.strip())
        if hit:
            idx.append(i)
    if not idx:
        print(json.dumps({"file": a.file, "status": "anchor_not_found", "anchor": a.anchor}, ensure_ascii=False))
        return 2

    ins = [marker] + block.split("\n")
    out = []
    for i, line in enumerate(lines):
        if i in idx:
            if a.after:
                out.append(line)
                out.extend(ins)
            else:
                out.extend(ins)
                out.append(line)
        else:
            out.append(line)
    new_text = "\n".join(out)

    # proof 1: exactly one block per anchor
    got = new_text.count(marker)
    if got != len(idx):
        print(json.dumps({"file": a.file, "status": "count_mismatch", "anchors": len(idx), "inserted": got}, ensure_ascii=False))
        return 3

    # proof 2: deleting the inserted lines gives back the original
    keep = [l for l in new_text.split("\n") if l not in ins]
    restored = "\n".join(keep)
    if restored != text:
        diff = list(difflib.unified_diff(text.split("\n"), restored.split("\n"), lineterm="", n=1))
        print(json.dumps({"file": a.file, "status": "would_modify_other_lines", "diff": diff[:20]}, ensure_ascii=False, indent=1))
        return 4

    report = {
        "file": a.file,
        "status": "dry-run" if a.dry_run else "written",
        "anchors": len(idx),
        "inserted_lines": len(ins) * len(idx),
        "chars_before": len(text),
        "chars_after": len(new_text),
        "sha256_before": sha(original),
        "sha256_after": sha(new_text.encode("utf-8")),
    }
    if a.dry_run:
        print(json.dumps(report, ensure_ascii=False, indent=1))
        return 0

    if not a.no_backup:
        bak = f"{a.file}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
        with open(bak, "wb") as f:
            f.write(original)
        report["backup"] = bak
    with open(a.file, "w", encoding="utf-8", newline="") as f:
        f.write(new_text)
    # proof 3: re-read equals what we think we wrote
    written = open(a.file, "rb").read()
    report["verified"] = sha(written) == report["sha256_after"]
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0 if report["verified"] else 5


if __name__ == "__main__":
    sys.exit(main())
