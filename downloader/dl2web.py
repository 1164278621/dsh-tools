# -*- coding: utf-8 -*-
r"""dl2web.py -- dl2 的可视化面板（本地网页，不装任何东西）。

启动：
  tools\下载面板.cmd          （推荐，双击）
  python tools\dl2web.py [--port 8777]

打开 http://127.0.0.1:8777 就能看：
  * 每个正在下的文件：进度条、已下/总量、实时速度、连接数、ETA、用的哪些源
  * 下完/失败的也留一会儿，方便确认
  * 最近 10 条下载记录（tools\下载记录.jsonl）

数据来源：dl2 每 2 秒往 tools\tmp\dl2-status\<pid>.json 写一行状态，这个面板只读那些文件。
"""
import argparse
import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
STATUS_DIR = os.path.join(HERE, "tmp", "dl2-status")
RECORD = os.path.join(HERE, "下载记录.jsonl")

PAGE = """<!doctype html>
<html lang="zh"><head><meta charset="utf-8">
<title>dl2 下载面板</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
 :root{--bg:#14161a;--card:#1d2127;--fg:#e6e8ea;--dim:#8b939c;--ok:#4ade80;--warn:#fbbf24;--bad:#f87171;--acc:#60a5fa}
 *{box-sizing:border-box}
 body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.5 "Segoe UI","Microsoft YaHei",sans-serif;padding:20px}
 h1{font-size:16px;font-weight:600;margin:0 0 4px}
 .sub{color:var(--dim);font-size:12px;margin-bottom:16px}
 .card{background:var(--card);border-radius:10px;padding:14px 16px;margin-bottom:12px;border:1px solid #262b33}
 .row{display:flex;justify-content:space-between;gap:12px;align-items:baseline}
 .name{font-weight:600;word-break:break-all}
 .pct{font-variant-numeric:tabular-nums;color:var(--acc);font-weight:600}
 .bar{height:8px;background:#2a2f37;border-radius:4px;margin:10px 0 8px;overflow:hidden}
 .fill{height:100%;background:linear-gradient(90deg,#3b82f6,#22d3ee);width:0;transition:width .4s}
 .meta{display:flex;flex-wrap:wrap;gap:14px;color:var(--dim);font-size:12px}
 .meta b{color:var(--fg);font-weight:600}
 .tag{font-size:11px;padding:1px 7px;border-radius:999px;background:#262b33;color:var(--dim)}
 .running{color:var(--ok)} .done{color:var(--ok)} .fail{color:var(--bad)} .stalled{color:var(--warn)}
 .hist{color:var(--dim);font-size:12px;border-top:1px solid #262b33;padding-top:8px;margin-top:4px}
 .empty{color:var(--dim);text-align:center;padding:40px 0}
</style></head><body>
<h1>dl2 下载面板</h1>
<div class="sub">每 2 秒刷新 · <span id="clock"></span></div>
<div id="list"></div>
<div class="card"><div class="name" style="font-size:13px">最近记录</div><div id="hist" class="hist">…</div></div>
<script>
function h(n){if(!n)return"0 B";const u=["B","KB","MB","GB","TB"];let i=0;while(n>=1024&&i<u.length-1){n/=1024;i++}return n.toFixed(i?1:0)+" "+u[i]}
function t(s){s=Math.max(0,Math.round(s));const m=Math.floor(s/60),r=s%60;return m?m+"分"+r+"秒":r+"秒"}
async function tick(){
  const j=await (await fetch('/status')).json();
  document.getElementById('clock').textContent=new Date().toLocaleTimeString();
  const L=document.getElementById('list');
  if(!j.items.length){L.innerHTML='<div class="card empty">现在没有正在下的任务</div>';}
  else{
    L.innerHTML=j.items.map(function(x){
      const pct=x.total?Math.min(100,x.done/x.total*100):0;
      const cls=x.state==='running'?(x.stale?'stalled':'running'):x.state;
      const eta=x.speed>0.05&&x.total>x.done?('剩 '+t((x.total-x.done)/1048576/x.speed)):'';
      return '<div class="card"><div class="row"><div class="name">'+x.name+'</div><div class="pct">'+pct.toFixed(1)+'%</div></div>'
       +'<div class="bar"><div class="fill" style="width:'+pct+'%"></div></div>'
       +'<div class="meta"><span class="'+cls+'">'+({running:'下载中',done:'已完成',fail:'失败',stalled:'卡住?'}[cls]||x.state)+'</span>'
       +'<span>'+h(x.done)+' / '+h(x.total)+'</span>'
       +'<span><b>'+x.speed.toFixed(2)+'</b> MB/s</span>'
       +'<span>连接 <b>'+x.conns+'</b>/'+x.conns_total+'</span>'
       +(eta?'<span>'+eta+'</span>':'')
       +'<span>用时 '+t(x.elapsed)+'</span></div>'
       +(x.sources&&x.sources.length?'<div class="meta" style="margin-top:6px"><span>源：'+x.sources.join(' · ')+'</span></div>':'')
       +'</div>';
    }).join('');
  }
  document.getElementById('hist').innerHTML=(j.history||[]).map(function(r){
    return (r.ok?'<span class="done">✓</span> ':'<span class="fail">✗</span> ')+r.ts+'  '+h(r.bytes)+'  '+(r.seconds?r.seconds+'s':'')+'  '+r.name;
  }).join('<br>')||'还没记录';
}
tick(); setInterval(tick,2000);
</script></body></html>"""


def collect():
    items = []
    now = time.time()
    if os.path.isdir(STATUS_DIR):
        for fn in os.listdir(STATUS_DIR):
            if not fn.endswith(".json"):
                continue
            p = os.path.join(STATUS_DIR, fn)
            try:
                d = json.load(open(p, encoding="utf-8"))
            except Exception:
                continue
            age = now - d.get("ts", 0)
            if age > 120 and d.get("state") == "running":
                continue          # 两分钟没更新的僵尸，不显示
            d["name"] = os.path.basename(d.get("dest") or d.get("url") or fn)
            d["stale"] = age > 15
            d["elapsed"] = now - d.get("t0", now)
            items.append(d)
    items.sort(key=lambda x: (x.get("state") != "running", -x.get("t0", 0)))
    return items


def history(n=10):
    out = []
    if os.path.exists(RECORD):
        try:
            with open(RECORD, encoding="utf-8") as f:
                lines = f.readlines()[-n:]
            for ln in lines:
                ln = ln.strip()
                if not ln:
                    continue
                d = json.loads(ln)
                d["name"] = os.path.basename(d.get("path", ""))
                out.append(d)
        except Exception:
            pass
    return list(reversed(out))


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/status"):
            body = json.dumps({"items": collect(), "history": history()},
                              ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        body = PAGE.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8777)
    a = ap.parse_args()
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), H)
    srv.daemon_threads = True
    print(f"下载面板：http://127.0.0.1:{a.port}   （Ctrl+C 停）", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
