const API = (self.DL2_CONFIG && self.DL2_CONFIG.api) || "http://127.0.0.1:8765";
const TOKEN = (self.DL2_CONFIG && self.DL2_CONFIG.token) || "";
const $ = id => document.getElementById(id);
const FILE_ICON = '<svg viewBox="0 0 32 32" aria-hidden="true"><path fill="currentColor" d="M7 3.5h11.5L25 10v17a1.5 1.5 0 0 1-1.5 1.5h-16A1.5 1.5 0 0 1 6 27V5a1.5 1.5 0 0 1 1-1.5Z"/><path fill="#fff" fill-opacity=".72" d="M18.5 4.5v5a1.5 1.5 0 0 0 1.5 1.5h5Z"/></svg>';
const FOLDER_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round" aria-hidden="true"><path d="M3.5 6.5a2 2 0 0 1 2-2h4.6l2 2.2h6.4a2 2 0 0 1 2 2v8.8a2 2 0 0 1-2 2h-15a2 2 0 0 1-2-2V6.5Z"/></svg>';
const OPEN_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M13 4h7v7M20 4l-9 9M10 4H5v15h15v-5"/></svg>';
const TRASH_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 7h14M9 7V4.8h6V7m-8 0 .9 12.2h8.2L17 7M10 10.5v5M14 10.5v5"/></svg>';

function human(n) {
  n = Number(n || 0);
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return (i ? n.toFixed(1) : n.toFixed(0)) + " " + u[i];
}
function taskCard(t) {
  const item = document.createElement("div"); item.className = "item";
  const icon = document.createElement("span"); icon.className = "file-icon" + (t.kind === "video" ? " video" : ""); icon.innerHTML = FILE_ICON;
  const body = document.createElement("div"); body.className = "item-body";
  const name = document.createElement("div"); name.className = "name"; name.textContent = t.name || "下载"; name.title = t.name || "";
  body.append(name);
  const running = t.state === "running" || t.state === "queued" || t.state === "paused";
  if (running) {
    const row = document.createElement("div"); row.className = "progress-row";
    const track = document.createElement("div"); track.className = "progress";
    const fill = document.createElement("i"); fill.style.width = Math.max(0, Math.min(100, t.pct || 0)) + "%"; track.append(fill);
    const pct = document.createElement("span"); pct.className = "pct"; pct.textContent = t.state === "queued" ? "排队" : Math.round(t.pct || 0) + "%";
    row.append(track, pct); body.append(row);
  }
  const sub = document.createElement("div"); sub.className = "sub";
  if (t.state === "running") {
    sub.textContent = `${human(t.done)} / ${t.total ? human(t.total) : "…"} · ${(t.speed || 0).toFixed(2)} MB/s`;
  } else if (t.state === "queued") sub.textContent = "正在等待下载";
  else if (t.state === "paused") sub.textContent = `已暂停 · ${human(t.done)} / ${t.total ? human(t.total) : "…"}`;
  else if (t.state === "duplicate") sub.textContent = t.warning || t.error || "发现内容相同的文件，请选择保留或删除";
  else if (t.state === "failed") sub.textContent = t.error || "下载失败";
  else if (t.state === "done") sub.textContent = t.exists === false ? "已删除" : (t.warning || "已完成");
  else sub.textContent = "已取消";
  body.append(sub);
  const actions = document.createElement("div"); actions.className = "actions";
  const add = (label, action, danger) => {
    const b = document.createElement("button"); b.type = "button"; b.textContent = label;
    if (danger) b.className = "danger";
    b.addEventListener("click", () => doAction(t.id, action)); actions.append(b);
  };
  if (t.state === "running" || t.state === "queued") add("暂停", "pause", false);
  if (t.state === "paused") add("继续", "resume", false);
  if (t.state === "failed") add("重试", "resume", false);
  if (["running", "queued", "paused", "failed"].includes(t.state)) add("取消", "cancel", true);
  if (actions.children.length) body.append(actions);
  item.append(icon, body);
  if (t.state === "duplicate") {
    const choices = document.createElement("div"); choices.className = "duplicate-choices";
    const keep = document.createElement("button"); keep.type = "button"; keep.className = "choice-keep"; keep.textContent = "保留";
    keep.addEventListener("click", () => doAction(t.id, "keep"));
    const del = document.createElement("button"); del.type = "button"; del.className = "choice-del"; del.textContent = "删除";
    del.addEventListener("click", () => doAction(t.id, "cancel"));
    choices.append(keep, del); item.append(choices);
  } else if (t.state === "done") {
    const tools = document.createElement("div"); tools.className = "row-actions";
    const open = document.createElement("button"); open.type = "button"; open.title = "打开文件"; open.setAttribute("aria-label", "打开文件"); open.innerHTML = OPEN_ICON;
    open.disabled = t.exists === false;
    open.addEventListener("click", async () => { try { await request("/api/open-file", { method: "POST", body: JSON.stringify({ id: t.id }) }); } catch (e) { $("err").textContent = e.message; } });
    const show = document.createElement("button"); show.type = "button"; show.title = "打开所在文件夹"; show.setAttribute("aria-label", "打开所在文件夹"); show.innerHTML = FOLDER_ICON;
    show.disabled = t.exists === false;
    show.addEventListener("click", async () => { try { await request("/api/reveal", { method: "POST", body: JSON.stringify({ id: t.id }) }); } catch (e) { $("err").textContent = e.message; } });
    const del = document.createElement("button"); del.type = "button"; del.title = "删除"; del.setAttribute("aria-label", "删除"); del.innerHTML = TRASH_ICON;
    del.addEventListener("click", () => doAction(t.id, "delete"));
    tools.append(open, show, del); item.append(tools);
  }
  return item;
}
async function request(path, opts = {}) {
  const r = await fetch(API + path, { ...opts, cache: "no-store", headers: { "Content-Type": "application/json", "X-DL2-Token": TOKEN, "X-DL2-Client": "dl2-extension", ...(opts.headers || {}) } });
  if (!r.ok) { const j = await r.json().catch(() => ({})); throw new Error(j.error || "HTTP " + r.status); }
  return r.json();
}
let busy = false;
async function doAction(id, action) {
  if (busy) return; busy = true; $("err").textContent = "";
  try { await request("/api/action", { method: "POST", body: JSON.stringify({ id, action }) }); }
  catch (e) { $("err").textContent = e.message; }
  finally { busy = false; await refresh(); }
}
async function refresh() {
  if (busy) return; busy = true;
  try {
    const s = await request("/api/status");
    const wasOffline = document.body.classList.contains("offline");
    document.body.classList.remove("offline");
    if (wasOffline) $("err").textContent = "";
    const list = $("tasks"); list.replaceChildren();
    const rank = { running: 0, queued: 1, paused: 2, done: 3, duplicate: 4, failed: 5 };
    const show = s.items.slice().reverse().filter(t => t.state !== "canceled").sort((a, b) => (rank[a.state] ?? 9) - (rank[b.state] ?? 9));
    if (!show.length) {
      const e = document.createElement("div"); e.className = "empty"; e.textContent = "没有下载任务"; list.append(e);
    } else {
      for (const t of show) list.append(taskCard(t));
    }
  } catch {
    document.body.classList.add("offline");
    $("err").textContent = "下载助手没有运行。启动 tools\\dl2助手.cmd 后，Edge 下载会自动交给 dl2。";
    const list = $("tasks"); list.replaceChildren();
    const e = document.createElement("div"); e.className = "empty"; e.textContent = "没有下载任务"; list.append(e);
  } finally { busy = false; }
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
  $("sniffSub").textContent = `发现 ${items.length} 个`;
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
        const r = await chrome.runtime.sendMessage({ type: "dl2-video-download", url: item.url, pageUrl: tabNow && tabNow.url || "", title: item.label || "" });
        if (!r || !r.ok) throw new Error(r && r.error || "加入失败");
        btn.textContent = "已加入"; btn.classList.add("done"); await refresh();
      } catch (e) { btn.disabled = false; btn.textContent = "交给 dl2"; $("err").textContent = "视频下载失败：" + e.message; }
    });
    card.append(type, info, btn); list.append(card);
  }
}
$("folderBtn").addEventListener("click", async () => {
  $("err").textContent = "";
  try { await request("/api/open-folder", { method: "POST", body: "{}" }); }
  catch (e) { $("err").textContent = "打不开本地文件夹：" + e.message; }
});
$("openDirBtn").addEventListener("click", async () => {
  $("err").textContent = "";
  try { await request("/api/open-folder", { method: "POST", body: "{}" }); }
  catch (e) { $("err").textContent = "打不开本地文件夹：" + e.message; }
});
refresh(); setInterval(refresh, 700);
refreshVideos(); setInterval(refreshVideos, 800);
