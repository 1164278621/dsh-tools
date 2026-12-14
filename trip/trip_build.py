#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""trip_build.py -- itinerary JSON -> xlsx (时间轴 + 花销公式 + 待核).

Why: the 2026-10-29 session built one trip by writing a 9-sheet workbook by hand
(edit 149 times, write 42 times), then did four more trips the same way. The
structure never changed: day-by-day timeline, cost by category, open questions.

usage:
  tools\py.cmd tools\trip\trip_build.py trip.json [-o 旅行规划/成品/xxx.xlsx]

input JSON:
{
  "name": "西北环线",
  "people": 2,
  "note": "5.28-6.4，含西安中转",
  "days": [
    {"date": "2026-05-28", "city": "西安",
     "items": [
       {"time": "12:20", "what": "到西安北", "type": "交通", "cost": 0, "note": "车次 G..."},
       {"time": "14:00", "what": "兵马俑", "type": "门票", "cost": 240, "note": ""}
     ]}
  ],
  "todo": ["D1 兵马俑时间线待核", "门票按一人算还是两人算要统一"]
}
"""
import json
import sys
import os
import argparse

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from openpyxl import Workbook
from openpyxl.styles import Font, Alignment, PatternFill
from openpyxl.utils import get_column_letter

HEAD_FILL = PatternFill("solid", fgColor="1F6FEB")
HEAD_FONT = Font(color="FFFFFF", bold=True)
SUM_FONT = Font(bold=True)


def build(spec, out_path):
    name = spec.get("name") or "未命名行程"
    people = int(spec.get("people") or 1)
    days = spec.get("days") or []

    wb = Workbook()

    # 1. 总览
    ws = wb.active
    ws.title = "总览"
    ws["A1"] = name
    ws["A1"].font = Font(size=16, bold=True)
    rows = [
        ("人数", people),
        ("天数", len(days)),
        ("起止", f"{days[0]['date']} → {days[-1]['date']}" if days else "-"),
        ("备注", spec.get("note", "")),
        ("总花销", "=花销!B99"),  # 占位，下面重填
        ("人均", "=IF(B2=0,0,总花销/B2)"),
    ]
    for i, (k, v) in enumerate(rows, start=3):
        ws.cell(row=i, column=1, value=k).font = Font(bold=True)
        ws.cell(row=i, column=2, value=v)
    ws.column_dimensions["A"].width = 12
    ws.column_dimensions["B"].width = 40

    # 2. 时间轴
    tl = wb.create_sheet("时间轴")
    head = ["日期", "城市", "时间", "事项", "类型", "费用(总额)", "备注"]
    for c, h in enumerate(head, 1):
        cell = tl.cell(row=1, column=c, value=h)
        cell.fill = HEAD_FILL
        cell.font = HEAD_FONT
        cell.alignment = Alignment(horizontal="center")
    r = 2
    for d in days:
        first = True
        for it in d.get("items", []):
            tl.cell(row=r, column=1, value=d["date"] if first else None)
            tl.cell(row=r, column=2, value=d.get("city", "") if first else None)
            tl.cell(row=r, column=3, value=it.get("time", ""))
            tl.cell(row=r, column=4, value=it.get("what", ""))
            tl.cell(row=r, column=5, value=it.get("type", ""))
            cost = it.get("cost")
            tl.cell(row=r, column=6, value=cost if cost is not None else None)
            tl.cell(row=r, column=7, value=it.get("note", ""))
            first = False
            r += 1
    last_data_row = r - 1
    widths = [12, 10, 8, 40, 10, 12, 30]
    for i, w in enumerate(widths, 1):
        tl.column_dimensions[get_column_letter(i)].width = w
    tl.freeze_panes = "A2"

    # 3. 花销（按类型汇总，公式，不写死数）
    cs = wb.create_sheet("花销")
    cs["A1"] = "类型"
    cs["B1"] = "金额"
    cs["C1"] = "占总额"
    for c in ("A1", "B1", "C1"):
        cs[c].fill = HEAD_FILL
        cs[c].font = HEAD_FONT
    types = []
    for d in days:
        for it in d.get("items", []):
            t = it.get("type") or "其它"
            if t not in types:
                types.append(t)
    rng = f"时间轴!$E$2:$E${last_data_row}"
    crng = f"时间轴!$F$2:$F${last_data_row}"
    total_row = 2 + len(types)
    for i, t in enumerate(types):
        row = 2 + i
        cs.cell(row=row, column=1, value=t)
        cs.cell(row=row, column=2, value=f'=SUMIF({rng},A{row},{crng})')
        cs.cell(row=row, column=3, value=f'=IF($B${total_row}=0,0,B{row}/$B${total_row})')
        cs.cell(row=row, column=3).number_format = "0.0%"
    cs.cell(row=total_row, column=1, value="合计").font = SUM_FONT
    cs.cell(row=total_row, column=2, value=f"=SUM(B2:B{total_row - 1})").font = SUM_FONT
    cs.cell(row=total_row + 1, column=1, value="人均").font = SUM_FONT
    cs.cell(row=total_row + 1, column=2, value=f"=IF({people}=0,0,B{total_row}/{people})").font = SUM_FONT
    cs.column_dimensions["A"].width = 16
    cs.column_dimensions["B"].width = 14
    cs.column_dimensions["C"].width = 10

    # 总览里的引用改到真实行号
    ws["B7"] = f"=花销!B{total_row}"
    ws["B8"] = f"=IF(B3=0,0,B7/B3)"

    # 4. 待核
    if spec.get("todo"):
        td = wb.create_sheet("待核")
        td["A1"] = "待核事项"
        td["A1"].fill = HEAD_FILL
        td["A1"].font = HEAD_FONT
        for i, t in enumerate(spec["todo"], start=2):
            td.cell(row=i, column=1, value=t)
        td.column_dimensions["A"].width = 60

    # 打开时重算公式（openpyxl 不写缓存值）
    wb.calculation.fullCalcOnLoad = True
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    wb.save(out_path)
    return {"file": out_path, "sheets": wb.sheetnames, "days": len(days),
            "items": sum(len(d.get("items", [])) for d in days), "types": types}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("spec")
    ap.add_argument("-o", "--out", default="")
    a = ap.parse_args()
    spec = json.load(open(a.spec, "r", encoding="utf-8-sig"))
    out = a.out or os.path.join("旅行规划", "成品", (spec.get("name") or "行程") + ".xlsx")
    print(json.dumps(build(spec, out), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
