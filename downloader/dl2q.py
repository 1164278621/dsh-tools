# -*- coding: utf-8 -*-
r"""dl2q.py -- 批量队列：一次给一堆链接，按并发上限挨个下，失败重试，最后出汇总。

清单格式（每行一个任务，竖线分隔，后面两项可省）：
  https://example.com/a.zip | F:\下载 | a.zip
  https://example.com/b.zip
  https://example.com/c.zip | D:\素材

用法：
  python tools\dl2q.py 清单.txt                 # 默认并发 2
  python tools\dl2q.py 清单.txt --parallel=3
  python tools\dl2q.py 清单.txt --parallel=2 --conns=3 --retries=1

每个任务的日志在 tools\tmp\queue-logs\ 下；面板照样能看到每个任务的进度。
"""
import argparse
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DL2 = os.path.join(HERE, "dl2.py")
LOGS = os.path.join(HERE, "tmp", "queue-logs")
DEFAULT_DIR = os.getcwd()


def load_jobs(path):
    jobs = []
    with open(path, encoding="utf-8") as f:
        for ln in f:
            ln = ln.strip()
            if not ln or ln.startswith("#"):
                continue
            parts = [p.strip() for p in ln.split("|")]
            url = parts[0]
            outdir = parts[1] if len(parts) > 1 and parts[1] else DEFAULT_DIR
            name = parts[2] if len(parts) > 2 and parts[2] else ""
            jobs.append((url, outdir, name))
    return jobs


def safe(s, n=40):
    keep = "".join(c if c.isalnum() or c in "-._" else "_" for c in s)
    return keep[-n:]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("listfile")
    ap.add_argument("--parallel", type=int, default=2)
    ap.add_argument("--conns", type=int, default=4)
    ap.add_argument("--retries", type=int, default=1)
    a = ap.parse_args()

    jobs = load_jobs(a.listfile)
    os.makedirs(LOGS, exist_ok=True)
    print(f"[q] {len(jobs)} 个任务，并发 {a.parallel}，每个 {a.conns} 连接", flush=True)

    pending = list(jobs)
    running = []          # (job, proc, logf, name)
    results = []
    t_all = time.time()

    def launch(job):
        url, outdir, name = job
        os.makedirs(outdir, exist_ok=True)
        tag = safe(name or os.path.basename(url) or "job")
        logf = open(os.path.join(LOGS, f"{tag}-{int(time.time())}.log"), "w", encoding="utf-8")
        cmd = [sys.executable, DL2, url, outdir]
        if name:
            cmd.append(name)
        cmd += [f"--conns={a.conns}"]
        p = subprocess.Popen(cmd, cwd=HERE, stdout=logf, stderr=subprocess.STDOUT)
        print(f"[q] 开始 {os.path.basename(name or url)}", flush=True)
        return [job, p, logf, name or os.path.basename(url)]

    while pending or running:
        while pending and len(running) < a.parallel:
            running.append(launch(pending.pop(0)))
        time.sleep(1)
        for item in list(running):
            job, p, logf, nm = item
            rc = p.poll()
            if rc is None:
                continue
            logf.close()
            running.remove(item)
            if rc == 0:
                results.append((nm, "ok", job))
                print(f"[q] 完成 {nm}", flush=True)
            else:
                results.append((nm, f"fail{rc}", job))
                print(f"[q] 失败 {nm} (rc={rc})", flush=True)
                if a.retries:
                    a.retries -= 1
                    pending.append(job)
                    print(f"[q] 重试 {nm}", flush=True)

    ok = sum(1 for r in results if r[1] == "ok")
    print(f"\n[q] 汇总：成功 {ok}/{len(results)}，总耗时 {(time.time()-t_all)/60:.1f} 分钟", flush=True)
    for nm, st, _ in results:
        print(f"   {st:<8}{nm}", flush=True)
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
