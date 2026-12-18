const API = (self.DL2_CONFIG && self.DL2_CONFIG.api) || "http://127.0.0.1:8765";
const TOKEN = (self.DL2_CONFIG && self.DL2_CONFIG.token) || "";
const $ = (id) => document.getElementById(id);

function human(n) {
  n = Number(n || 0);
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return (i ? n.toFixed(1) : n.toFixed(0)) + " " + u[i];
}
function eta(sec) {
  if (sec == null) return "";
  sec = Math.max(0, Math.round(sec));
  return sec < 60 ? sec + " 秒" : Math.floor(sec / 60) + " 分 " + (sec % 60) + " 秒";
}
function taskCard(t) {
  const card = document.createElement("div"); card.className = "card";
  const isVideo = t.kind === "video";
  const row = document.createElement("div"); row.className = "row";
  const name = document.createElement("div"); name.className = "name"; name.textContent = t.name || "下载"; name.title = t.name || "";
  const pct = document.createElement("div"); pct.className = "pct";
  pct.textContent = t.state === "failed" ? "失败" : t.state === "paused" ? "已暂停" : t.state === "queued" ? "排队" : (isVideo && !t.total && t.state !== "done") ? "视频" : Math.round(t.pct || 0) + "%";
  if (t.state === "done") pct.style.color = "var(--ok)";
  if (t.state === "failed") pct.style.color = "var(--bad)";
  if (t.state === "paused") pct.style.color = "var(--dim)";
  row.append(name, pct);
  const track = document.createElement("div"); track.className = "track";
  const bar = document.createElement("div"); bar.className = "bar" + (t.state === "done" ? " done" : t.state === "failed" ? " bad" : "");
  bar.style.width = (t.state === "failed" ? 100 : Math.max(0, Math.min(100, t.pct || 0))) + "%";
  track.append(bar);
  const meta = document.createElement("div"); meta.className = "meta";
  const left = document.createElement("span");
  const right = document.createElement("span");
  if (t.state === "running") {
    if (isVideo && !t.total) {
      left.textContent = "正在解析 / 下载视频…";
      right.textContent = (t.speed || 0) > 0.005 ? (t.speed || 0).toFixed(2) + " MB/s" : "";
    } else {
      left.textContent = human(t.done) + " / " + (t.total ? human(t.total) : "…");
      right.textContent = (t.speed || 0).toFixed(2) + " MB/s" + (t.eta != null ? " · 剩 " + eta(t.eta) : "");
    }
  } else if (t.state === "queued") { left.textContent = "排队中"; }
  else if (t.state === "paused") { left.textContent = "已下载 " + human(t.done) + " / " + (t.total ? human(t.total) : "…"); }
  else if (t.state === "done") { left.textContent = (isVideo ? "视频已完成 · " : "已完成 · ") + human(t.total || t.done); right.textContent = t.sources && t.sources.length ? t.sources[0] : ""; }
  else { left.textContent = "失败"; right.textContent = t.error || ""; }
  meta.append(left, right); card.append(row, track, meta);
  const actions = document.createElement("div"); actions.className = "actions";
  const add = (label, action, danger) => {
    const b = document.createElement("button"); b.type = "button"; b.textContent = label;
    if (danger) b.className = "danger";
    b.addEventListener("click", () => doAction(t.id, action));
    actions.append(b);
  };
  if (t.state === "running" || t.state === "queued") add("暂停", "pause", false);
  if (t.state === "paused") add("继续", "resume", false);
  if (t.state === "failed") add("重试", "resume", false);
  if (["running", "queued", "paused", "failed"].includes(t.state)) add("取消", "cancel", true);
  if (actions.children.length) card.append(actions);
  return card;
}
async function request(path, opts = {}) {
  const r = await fetch(API + path, { ...opts, cache: "no-store", headers: { "Content-Type": "application/json", "X-DL2-Token": TOKEN, "X-DL2-Client": "dl2-extension", ...(opts.headers || {}) } });
  if (!r.ok) {
    const j = await r.json().catch(() => ({}));
    throw new Error(j.error || "HTTP " + r.status);
  }
  return r.json();
}
let busy = false;
async function doAction(id, action) {
  if (busy) return;
  busy = true;
  $("err").textContent = "";
  try {
    await request("/api/action", { method: "POST", body: JSON.stringify({ id, action }) });
  } catch (e) {
    $("err").textContent = "操作失败：" + e.message;
  } finally {
    busy = false;
    await refresh();
  }
}
let lastSniffSig = "";
async function refreshVideos() {
  let tab;
  try { [tab] = await chrome.tabs.query({ active: true, currentWindow: true }); } catch { return; }
  if (!tab || tab.id == null) return;
  let resp;
  try { resp = await chrome.runtime.sendMessage({ type: "dl2-sniff-list", tabId: tab.id }); } catch { return; }
  const items = (resp && resp.ok && resp.items) || [];
  const sig = items.map(x => `${x.kind}|${x.url}|${x.label}`).join("\n");
  if (sig === lastSniffSig) return;
  lastSniffSig = sig;
  const box = $("sniff"), list = $("videoList");
  list.replaceChildren();
  if (!items.length) { box.hidden = true; return; }
  box.hidden = false;
  $("sniffSub").textContent = `发现 ${items.length} 个视频`;
  for (const item of items) {
    const card = document.createElement("div"); card.className = "vcard";
    const type = document.createElement("span"); type.className = "vtype";
    type.textContent = item.kind === "hls" ? "M3U8" : item.kind === "dash" ? "DASH" : "视频";
    const info = document.createElement("div"); info.className = "vinfo";
    const name = document.createElement("div"); name.className = "vname"; name.textContent = item.label || "网页视频"; name.title = item.url;
    const host = document.createElement("div"); host.className = "vhost";
    try { host.textContent = new URL(item.url).hostname; } catch { host.textContent = ""; }
    info.append(name, host);
    const btn = document.createElement("button"); btn.type = "button"; btn.className = "vbtn"; btn.textContent = "交给 dl2";
    btn.addEventListener("click", async () => {
      btn.disabled = true; btn.textContent = "加入中…"; $("err").textContent = "";
      try {
        const [tabNow] = await chrome.tabs.query({ active: true, currentWindow: true });
        const r = await chrome.runtime.sendMessage({ type: "dl2-video-download", url: item.url,
          pageUrl: tabNow && tabNow.url || "", title: item.label || "" });
        if (!r || !r.ok) throw new Error(r && r.error || "加入失败");
        btn.textContent = "已加入"; btn.classList.add("done");
        await refresh();
      } catch (e) {
        btn.disabled = false; btn.textContent = "交给 dl2";
        $("err").textContent = "视频下载失败：" + e.message;
      }
    });
    card.append(type, info, btn); list.append(card);
  }
}
async function refresh() {
  if (busy) return; busy = true;
  try {
    const s = await request("/api/status");
    const wasOffline = document.body.classList.contains("offline");
    document.body.classList.remove("offline");
    if (wasOffline) $("err").textContent = "";
    $("state").textContent = "Edge 接管已开启";
    const active = s.items.filter(x => x.state === "running" || x.state === "queued");
    const current = s.items.filter(x => ["running", "queued", "paused", "failed"].includes(x.state));
    const recent = s.items.filter(x => x.state === "done").slice(-2);
    const show = current.length ? current.slice(0, 3) : recent.slice(-2);
    const list = $("tasks"); list.replaceChildren();
    if (!show.length) {
      const e = document.createElement("div"); e.className = "card empty";
      const b = document.createElement("b"); b.textContent = "现在没有下载任务";
      e.append(b, "在 Edge 里点下载，会自动交给 dl2");
      list.append(e);
    } else {
      for (const t of show) list.append(taskCard(t));
      if (current.length > 3) {
        const m = document.createElement("div"); m.className = "sub"; m.style.textAlign = "center";
        m.textContent = "还有 " + (current.length - 3) + " 个任务…"; list.append(m);
      }
    }
    const pausedN = s.paused || 0, failedN = s.failed || 0;
    if (active.length || s.queued) $("sub").textContent = `共 ${active.length + (s.queued || 0)} 个任务 · 合计 ${(s.total_speed || 0).toFixed(2)} MB/s`;
    else if (pausedN) $("sub").textContent = `${pausedN} 个任务已暂停`;
    else if (failedN) $("sub").textContent = `${failedN} 个任务失败，可重试`;
    else $("sub").textContent = "空闲 · 随时接管下载";
    $("pill").textContent = active.length ? Math.round(s.overall.pct || 0) + "%" : pausedN ? "暂停" : failedN ? "失败" : (show.length ? "已完成" : "空闲");
  } catch {
    document.body.classList.add("offline");
    $("state").textContent = "dl2 后台未运行";
    $("sub").textContent = "连接失败";
    $("pill").textContent = "离线";
    $("err").textContent = "先运行 tools\\dl2助手.cmd，浏览器下载才会转给 dl2。";
    const list = $("tasks"); list.replaceChildren();
    const e = document.createElement("div"); e.className = "card empty";
    const b = document.createElement("b"); b.textContent = "下载助手没有启动";
    e.append(b, "启动后，Edge 默认下载会自动交给 dl2。");
    list.append(e);
  } finally { busy = false; }
}
$("panelBtn").addEventListener("click", async () => {
  try { await request("/api/show", { method: "POST", body: "{}" }); window.close(); }
  catch (e) { $("err").textContent = "打不开桌面面板：" + e.message; }
});
refresh(); setInterval(refresh, 700);
refreshVideos(); setInterval(refreshVideos, 800);
