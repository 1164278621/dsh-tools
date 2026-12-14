# -*- coding: utf-8 -*-
"""py_syntax.py -- compile every .py under a root, print only failures.

Used by script_health.ps1. Prints one `FAIL path:line  msg` per broken file,
then a summary line; exit 1 when anything failed.
"""
import os
import sys

SKIP = {
    'node_modules', '.git', 'pylibs', 'war', 'wcp', 'wcq', 'so', 'fw', 'nlp',
    'pyplot', 'mplcache', 'site-packages', '__pycache__', '.tmp', 'gopeed',
    'platform-tools', 'scrcpy', 'llama-vulkan', 'three-0.187.0', '资料', '图片导出', '垃圾箱',
}

root = sys.argv[1] if len(sys.argv) > 1 else os.getcwd()
bad = []
n = 0
for d, dirs, files in os.walk(root):
    dirs[:] = [x for x in dirs if x not in SKIP and not x.startswith('.')]
    for f in files:
        if not f.endswith('.py'):
            continue
        p = os.path.join(d, f)
        try:
            src = open(p, 'rb').read()
        except OSError as e:
            bad.append((p, 0, 'read: %s' % e))
            continue
        n += 1
        try:
            compile(src, p, 'exec')
        except SyntaxError as e:
            bad.append((p, e.lineno, e.msg))
        except Exception as e:  # noqa: BLE001
            bad.append((p, 0, '%s: %s' % (type(e).__name__, e)))

for p, ln, msg in bad:
    print('FAIL %s:%s  %s' % (os.path.relpath(p, root), ln, msg))
print('py %d 个，失败 %d 个' % (n, len(bad)))
sys.exit(1 if bad else 0)
