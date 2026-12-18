# dsh-tools

日常攒下来的一堆 Windows 小工具：下载器、Markdown 体检、画图、行程表、UPnP、adb 包装、系统体检。
不依赖框架，Python 只用标准库（标注了额外依赖的除外），PowerShell 用 Windows 自带 5.1 即可。

## 目录

| 目录 | 工具 | 说明 |
|---|---|---|
| `downloader/` | `dl2.py` / `dl2send.py` / `dl2.cmd` | 多连接分段下载：断点续传、多源、自动找 SHA256、GitHub/HF 镜像、`--header/--headers-file` 带 Cookie。`dl2send.py`/`dl2.cmd` 是命令行首选入口，交给 `dl2d` 队列并显示在托盘；`dl2.py` 是直接跑引擎。需要 Python 3.9+ |
|  | `dl2gui.py` / `dl2web.py` | 下载监控（tkinter 桌面窗 / 本地网页，`--port 8777`） |
|  | `dl2q.py` | 批量队列：清单一行一个任务，并发 + 重试 |
|  | `dl2d.py` / `dl2tray.py` | 后台助手：本地队列/API、系统托盘图标、右下角进度面板、暂停/继续/取消/重试、队列持久化与重启续传、开机启动；需要 `pystray` + `Pillow`（仅 Windows 托盘需要） |
|  | `dl2ext/` | Edge/Chrome MV3 扩展：接管默认下载（带 Cookie/Referer/UA）、工具栏进度弹窗与暂停/继续/取消/重试、**HLS/DASH/直链视频嗅探**、链接右键 dl2 下载；见 `downloader/README.md` |
|  | `dl2ui/` / `dl2ui.py` | **下载管理中心**：基于 MIT 开源的 [SoybeanAdmin](https://github.com/soybeanjs/soybean-admin) 定制，dl2d 在 `http://127.0.0.1:8765/` 提供；托盘“打开下载管理台”用 Edge 应用窗打开。真实队列/操作/视频任务/快速新建，不含模板 demo 数据或账号登录 |
| `lint/` | `md_lint.py` | Markdown 体检：字数、BOM、禁用符号、重复段、表格列数 |
|  | `insert_u.py` | 「只增不改」插块：幂等 + 还原校验 + 备份 |
|  | `script_health.ps1` | 脚本树体检：py 语法、ps1 解析、编码、明文 key、.cmd 入口 |
| `fig/` | `figgen.py` | JSON spec → 1600px 白底图（需 matplotlib + numpy） |
| `trip/` | `trip_build.py` | 行程 JSON → xlsx，时间轴 + 花销公式 + 待核（需 openpyxl） |
| `net/` | `upnp.py` | UPnP/IGD 端口映射、查外网 IP（纯标准库） |
|  | `qb.py` / `bc.py` | qBittorrent / BitComet Web API 任务管理 |
| `adb/` | `phone_u2.py` | 按文字点屏、截图、dump、滚动（uiautomator2 + adbutils）；`phone.cmd` 是入口。旧 `phone.ps1`/`droid.ps1` 保留备用 |
| `sys/` | `set-icons.ps1` | 文件夹自定义图标（desktop.ini + 只读 + 刷新缓存） |
|  | `disk-audit.ps1` | 只读磁盘体检：目录占比、最大文件、安装包、空目录 |
|  | `downloads-unify.ps1` | 统一 IDM / qB / BitComet 的下载目录，默认干跑 |

## 要求

- Windows + PowerShell 5.1（`powershell.exe`），Python 3.9+ 在 PATH 里（命令是 `python`）。
- 每个工具自带 `--help` 或文件头 usage；`.cmd` 可直接双击 / 命令行跑。
- 编码约定：`.ps1` 有中文必须存 UTF-8 **带 BOM**；`.cmd` 只写 ASCII 注释（cmd 按字节解析，中文会吞字、`<url>` 会被当重定向）。
- `downloader/bin/yt-dlp.exe` 和 `downloader/ffmpeg/` 是可选的：有它们才支持 `--video`。
- 托盘助手需要 `pip install pystray Pillow`；本机已装。Windows 11 验证过 Edge 扩展；Chrome 未测。
- `adb` 用 PATH 里的，或把 platform-tools 放在仓库上一级（`..\platform-tools\adb.exe`）。

## 快速例子

```bat
python downloader\dl2send.py https://example.com/a.zip D:\Downloads --conns=8
python downloader\dl2send.py https://example.com/b.zip --sha256=<hash>
python downloader\dl2q.py list.txt --parallel=2
python lint\md_lint.py doc.md --profile tts
powershell -ExecutionPolicy Bypass -File lint\script_health.ps1
python trip\trip_build.py trip.json -o trip.xlsx
python net\upnp.py discover
set QB_URL=http://127.0.0.1:18080&& set QB_USER=admin&& set QB_PASS=yourpass&& python net\qb.py list
```

## 已知约定

- `qb.py` / `bc.py` 的地址、账号、密码全部走环境变量（`QB_URL/QB_USER/QB_PASS`，`BC_URL/BC_USER/BC_PASS`），代码里没有默认密码。
- `dl2` 默认保存到当前目录；`--mirror=<url>` 可重复；`--video` 需要 yt-dlp + ffmpeg。
- `dl2d` 本地接口只绑 `127.0.0.1:8765`；token 在它生成的 `tmp/dl2d/token.txt`，扩展的 `config.js` 由 `dl2setup.py` 生成且不入库。
- 许可证：MIT。
