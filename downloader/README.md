# dl2 浏览器接管与托盘助手

把 dl2 从命令行下载器补成可日常替代 IDM 的入口：后台常驻队列、Edge 默认下载接管、工具栏进度、Windows 右下角托盘与弹出面板。

## 文件

- `dl2d.py`：后台助手。只监听 `127.0.0.1:8765`，`/api/download` 收 URL+可选的 Cookie/Referer/UA，排队后调用 `dl2.py` 子进程；`/api/status`、`/api/action`、`/api/show`、`/api/shutdown` 需请求头 `X-DL2-Token`。默认同时最多 2 个任务，下载到用户 Downloads；重名自动加 ` (1)`。`POST /api/action {id,action}` 支持 `pause|resume|cancel`：暂停保留 `.part/.dl2state`，继续从断点续传，取消清理半成品，失败可重试。任务队列原子写入 `tmp/dl2d/tasks.json`，助手重启后把上次运行中的任务重新排队、保留暂停/失败任务供继续，最多最近 60 条。
- `dl2tray.py`：pystray 托盘图标 + 自绘的 Win11 风格右下角浮窗。**只在点托盘图标时显示**，不会随下载自动弹窗；任务卡片右上角按状态显示 暂停/取消、继续/取消、重试/取消；右键有打开详情/退出。依赖 `pystray` 和 `Pillow`（`pip install pystray Pillow`）。
- `dl2ext/`：Manifest V3 扩展。`chrome.downloads.onCreated` 时先暂停等 Content-Disposition 真文件名，再取消并把链接、Cookie、Referer、UA 交给 `dl2d`。后台没开时不拦截；blob:/data: 留给浏览器；文件名/请求头安全处理。工具栏弹窗显示任务、支持暂停/继续/重试/取消（`POST /api/action`），并可请求桌面右下角面板；角标显示百分比、排队、暂停、失败；链接右键有「用 dl2 下载此链接」。
- **视频嗅探（v1.1.0）**：`webRequest` 被动观察当前标签页，收 HLS `.m3u8`、DASH `.mpd`、常见视频后缀及 `application/vnd.apple.mpegurl` / `application/dash+xml` / `video/*` 响应（排除 `.ts/.m4s` 分片、错误响应、HTML/JSON），每页最多 20 条，换页清空，session 存储。空闲时工具栏角标变紫显示候选数，弹窗顶部“视频嗅探”列表点「交给 dl2」就会带页面 Referer 和 Cookie 发给 `POST /api/video`。下载用 `dl2.py --video`（yt-dlp+ffmpeg：拉 m3u8/mpd/直链并合并），任务在同一个队列/托盘/弹窗中可暂停、继续、取消、重试；`--video-stage` 保存每任务分片以支持重试续传，`--result-file` 回传产出文件，`--add-header` 传浏览器请求头，进度 template 让任务显示速度/总量。DRM/专有加密流、MSE blob、站点签名接口不保证。
- `dl2setup.py`：生成随机 token、`dl2ext/config.js` 和图标；`--startup` 在当前用户的 Startup 文件夹建立指向 `pythonw dl2d.py` 的快捷方式。
- `dl2.py` 新增 `--header="Name: value"`（可重复）和 `--headers-file=<json>`，随探测/分段/单连接/盲下请求发送；`Accept-Encoding` 强制 identity。浏览器任务由 `dl2d` 写临时头文件，完成后删掉。
- `dl2send.py` / `dl2.cmd`：命令行默认入口改为 POST `/api/download`（或 `/api/video`）交给 `dl2d` 队列，终端跟着打印进度并等完成；右下角托盘/面板可见且可暂停、继续、取消。透传常用连接/校验/镜像/请求头/视频参数，请求头仍走临时文件。助手没运行、只读 `--probe/--list/--help` 或未适配的选项会明确提示并直连引擎兜底；直接运行 `dl2.py` 是引擎内部入口，不进队列。

## 安装

```bat
python -m pip install pystray Pillow
python downloader\dl2setup.py --startup
pythonw downloader\dl2d.py
```

1. Edge 打开 `edge://extensions`，打开「开发人员模式」，选择「加载解压缩的扩展」，选 `downloader\dl2ext`。
2. 在工具栏「扩展」菜单里把 **dl2 下载助手** 固定到工具栏（点图标显示进度，弹窗里可打开桌面面板）。
3. 如果平时用 Chrome，同样加载这个目录即可；未在 Chrome 实测。`config.js` 含随机 token，已被 `dl2ext/.gitignore` 排除，不要把本机文件发布出去。

## 已验证（2026-12-18，Edge 159 / Windows）

- 本地 API 集成测试：鉴权、参数校验、顺序排队、同名不覆盖、Cookie/Referer 确实送到 dl2、SHA 校验、显式 show、空闲退出。
- 控制/持久化测试：8MB/8 连接慢源暂停（已写 3.28MB）→ `.part/.dl2state` 与 tasks.json 落盘 → 销毁旧 Manager 重建（模拟助手重启）→ 恢复暂停任务 → 下载 SHA256 一致，线上总字节只多约 1.8MB（非整包重下）→ 另一任务下载中取消，成品、part、state 全清。`tools\py.cmd 下载器\脚本\test_dl2d_controls.py`。
- 视频嗅探端到端（隔离无头 Edge 159）：本地页请求 `/hls/index.m3u8` 和 `/sample.mp4` → 工具栏标题“发现 2 个视频” → 弹窗两行候选 → 点「交给 dl2」→ 独立视频任务完成，ffprobe h264+aac；实测直链 MP4 也能下，`--add-header` 的 Cookie/Referer 确认到 HLS 清单与分片；暂停/取消视频会连同 yt-dlp 子进程一起停并清掉未完成分片。脚本 `下载器\脚本\test_video_sniff.mjs` / `test_video_auth.py`（本地 fixture 由 test harness 起静态 HTTP 服务）。
- 真实 Edge 解压缩扩展：点击需要浏览器 Cookie 的下载链接（服务端对缺 Cookie 返回 403），扩展接管后由 dl2 下完，2 MB 文件 SHA256 与服务端一致；服务端看到 Cookie 和 Referer；工具栏按钮已固定，显示空闲状态。
- 托盘左键回调（与 Shell_NotifyIcon 的 WM_LBUTTONUP 同路径）弹出浮窗；下载开始时不会自动弹；右下角任务栏截图可见蓝底白箭头图标。
- 队列入口回归 `下载器\脚本\test_dl2_queue_cli.py`：命令行 argv → `dl2d` running → 托盘快照 → SHA256 + Cookie 校验 → done；实测队列里暂停到 `paused` 后继续，从断点下载到 100% 同一内容（重复文件状态 `duplicate`），客户端退出码 0。

## 边界

- 已支持暂停/继续/取消/失败重试与队列持久化；不含 IDM 的限速、计划任务、视频嗅探、BT/磁力等全功能。
- 持久化续传按已提交的完整段恢复：进程内正在传、还没写进状态文件的少量字节会重下，进度可能回退一小截。助手被强杀时上次运行中的任务重启后自动重新排队；暂停/失败任务保留由用户继续或取消。
- 需 JS 计算 URL、一次性 POST、交互式登录挑战的下载不保证；仅转发 URL 和请求头，不模拟页面动作。若另一个下载器扩展也接管下载会冲突，应在 `edge://extensions` 只保留本扩展的接管开关。
