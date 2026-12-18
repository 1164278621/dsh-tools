importScripts("config.js");

const API = (self.DL2_CONFIG && self.DL2_CONFIG.api) || "http://127.0.0.1:8765";
const TOKEN = (self.DL2_CONFIG && self.DL2_CONFIG.token) || "";
const ALARM = "dl2-progress";
const bypassUrls = new Set();
const SNIFF_KEY = "dl2-sniff-v1";
const SNIFF_MAX = 20;
let sniffByTab = null;
let sniffLoad = null;
let sniffSaveTimer = null;
let sniffBadgeTimer = null;

async function sniffMap() {
  if (sniffByTab) return sniffByTab;
  if (!sniffLoad) {
    sniffLoad = chrome.storage.session.get(SNIFF_KEY).then(got => {
      sniffByTab = got[SNIFF_KEY] || {};
      return sniffByTab;
    });
  }
  return sniffLoad;
}

function sniffKind(raw, mime) {
  let u;
  try { u = new URL(raw); } catch { return null; }
  if (!/^https?:$/.test(u.protocol)) return null;
  const p = u.pathname.toLowerCase();
  const m = String(mime || "").split(";")[0].trim().toLowerCase();
  if (m === "text/html" || m === "application/json" || m === "application/xml") return null;
  if (p.endsWith(".m3u8") || ["application/vnd.apple.mpegurl", "application/x-mpegurl", "audio/mpegurl"].includes(m)) return "hls";
  if (p.endsWith(".mpd") || m === "application/dash+xml") return "dash";
  if (/\.(mp4|m4v|webm|mkv|mov|flv|avi|wmv|mpe?g)$/.test(p)) return "video";
  // HLS 的 .ts/.m4s 分片会刷屏，只收整段视频 MIME，不要 video/mp2t 分片
  if (m.startsWith("video/") && m !== "video/mp2t" && m !== "video/iso.segment") return "video";
  return null;
}

function sniffLabel(u, kind) {
  try {
    const base = decodeURIComponent(u.pathname.split("/").pop() || "");
    if (base) return base.slice(0, 90);
  } catch { /* 非法转义就用默认标题 */ }
  return kind === "hls" ? "HLS 视频" : kind === "dash" ? "DASH 视频" : "网页视频";
}

function saveSniffSoon() {
  clearTimeout(sniffSaveTimer);
  sniffSaveTimer = setTimeout(() => {
    sniffSaveTimer = null;
    if (sniffByTab) chrome.storage.session.set({ [SNIFF_KEY]: sniffByTab }).catch(() => {});
  }, 150);
}

function sniffBadgeSoon() {
  clearTimeout(sniffBadgeTimer);
  sniffBadgeTimer = setTimeout(() => { updateBadge().catch(() => {}); }, 250);
}

async function rememberSniff(details, mime) {
  const kind = sniffKind(details.url, mime);
  if (!kind || details.tabId < 0) return;
  const m = await sniffMap();
  const key = String(details.tabId);
  const arr = m[key] || [];
  let u;
  try { u = new URL(details.url); } catch { return; }
  const label = sniffLabel(u, kind);
  const old = arr.find(x => x.url === details.url);
  if (old) {
    if (old.kind === kind) return;
    old.kind = kind;
    old.label = label;
    old.ts = Date.now();
  } else {
    arr.unshift({ url: details.url, kind, label, ts: Date.now() });
    if (arr.length > SNIFF_MAX) arr.length = SNIFF_MAX;
  }
  m[key] = arr;
  saveSniffSoon();
  sniffBadgeSoon();
}

async function sniffList(tabId) {
  const m = await sniffMap();
  const rank = { hls: 0, dash: 1, video: 2 };
  return [...(m[String(tabId)] || [])].sort((a, b) => (rank[a.kind] ?? 9) - (rank[b.kind] ?? 9) || b.ts - a.ts);
}

chrome.webRequest.onBeforeRequest.addListener(details => {
  if (details.tabId < 0) return;
  sniffMap().then(m => {
    if (m[String(details.tabId)]) {
      delete m[String(details.tabId)];
      saveSniffSoon();
      sniffBadgeSoon();
    }
  }).catch(() => {});
}, { urls: ["<all_urls>"], types: ["main_frame"] });

chrome.webRequest.onHeadersReceived.addListener(details => {
  if (details.tabId < 0) return;
  if (details.statusCode < 200 || details.statusCode >= 300) return;
  let mime = "";
  for (const h of details.responseHeaders || []) {
    if (h.name && h.name.toLowerCase() === "content-type") { mime = h.value || ""; break; }
  }
  rememberSniff(details, mime).catch(() => {});
}, { urls: ["<all_urls>"], types: ["media", "xmlhttprequest", "other"] }, ["responseHeaders"]);

chrome.tabs.onRemoved.addListener(tabId => {
  if (!sniffByTab || !sniffByTab[String(tabId)]) return;
  delete sniffByTab[String(tabId)];
  saveSniffSoon();
});
chrome.tabs.onActivated.addListener(() => sniffBadgeSoon());

async function api(path, opts = {}) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), 2500);
  try {
    return await fetch(API + path, {
      ...opts,
      signal: ctl.signal,
      cache: "no-store",
      headers: { "Content-Type": "application/json", "X-DL2-Token": TOKEN, "X-DL2-Client": "dl2-extension", ...(opts.headers || {}) }
    });
  } finally {
    clearTimeout(timer);
  }
}

async function serverReady() {
  try {
    const r = await fetch(API + "/api/health", { cache: "no-store" });
    return r.ok && (await r.json()).service === "dl2d";
  } catch {
    return false;
  }
}

async function updateBadge() {
  try {
    const r = await api("/api/status");
    if (!r.ok) throw new Error("status " + r.status);
    const s = await r.json();
    if (s.active > 0) {
      await chrome.action.setBadgeBackgroundColor({ color: "#0067c0" });
      await chrome.action.setBadgeText({ text: String(Math.round(s.overall.pct || 0)) });
      await chrome.action.setTitle({ title: `dl2 · ${s.active} 个下载 · ${s.overall.pct || 0}% · ${s.total_speed || 0} MB/s` });
    } else if (s.queued > 0) {
      await chrome.action.setBadgeBackgroundColor({ color: "#0067c0" });
      await chrome.action.setBadgeText({ text: "…" });
      await chrome.action.setTitle({ title: `dl2 · ${s.queued} 个排队` });
    } else if ((s.paused || 0) > 0) {
      await chrome.action.setBadgeBackgroundColor({ color: "#b26a00" });
      await chrome.action.setBadgeText({ text: "Ⅱ" });
      await chrome.action.setTitle({ title: `dl2 · ${s.paused} 个任务已暂停` });
    } else if ((s.failed || 0) > 0) {
      await chrome.action.setBadgeBackgroundColor({ color: "#c42b1c" });
      await chrome.action.setBadgeText({ text: "!" });
      await chrome.action.setTitle({ title: `dl2 · ${s.failed} 个任务失败` });
    } else {
      const tabs = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
      const vids = tabs.length ? await sniffList(tabs[0].id) : [];
      if (vids.length) {
        await chrome.action.setBadgeBackgroundColor({ color: "#7b3fb3" });
        await chrome.action.setBadgeText({ text: vids.length > 9 ? "9+" : String(vids.length) });
        await chrome.action.setTitle({ title: `dl2 · 发现 ${vids.length} 个视频，点我查看` });
      } else {
        await chrome.action.setBadgeText({ text: "" });
        await chrome.action.setTitle({ title: "dl2 下载 · 空闲" });
      }
    }
  } catch {
    await chrome.action.setBadgeText({ text: "!" });
    await chrome.action.setBadgeBackgroundColor({ color: "#9a6700" });
    await chrome.action.setTitle({ title: "dl2 后台未运行" });
  }
}

function baseName(p) {
  return String(p || "").split(/[\\/]/).pop() || "";
}

async function cookieHeaderFor(target, original) {
  const cookies = new Map();
  for (const u of [target, original]) {
    if (!u) continue;
    try {
      for (const c of await chrome.cookies.getAll({ url: u })) {
        if (!cookies.has(c.name)) cookies.set(c.name, c.value);
      }
    } catch { /* 某些 URL 不允许读 cookie，交给目标站决定 */ }
  }
  return [...cookies].map(([k, v]) => `${k}=${v}`).join("; ");
}

async function createTask(payload) {
  const r = await api("/api/download", { method: "POST", body: JSON.stringify(payload) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok || !j.ok) {
    const err = new Error(j.error || "本地后台返回 " + r.status);
    err.code = j.code || "";
    err.task = j.task || null;
    throw err;
  }
  return j.task;
}

async function notifyDuplicate(err) {
  const name = (err && err.task && err.task.name) || "这个文件";
  try {
    await chrome.notifications.create("dl2-duplicate-" + Date.now(), {
      type: "basic",
      iconUrl: "icons/128.png",
      title: "dl2 · 已阻止重复下载",
      message: `《${name}》已经在下载队列里，没有重复添加。`,
      priority: 2
    });
  } catch { /* 通知权限关闭时后台也会拦下重复任务 */ }
  await updateBadge().catch(() => {});
}

async function startVideoDownload(msg) {
  const url = String(msg.url || "");
  if (!/^https?:\/\//i.test(url)) throw new Error("不支持的视频链接");
  const pageUrl = /^https?:\/\//i.test(msg.pageUrl || "") ? msg.pageUrl : "";
  const headers = { "User-Agent": navigator.userAgent, "Accept-Language": navigator.language || "zh-CN" };
  const cookie = await cookieHeaderFor(url, pageUrl || undefined);
  if (cookie) headers.Cookie = cookie;
  if (pageUrl) headers.Referer = pageUrl;
  const r = await api("/api/video", {
    method: "POST",
    body: JSON.stringify({ url, title: String(msg.title || "视频下载").slice(0, 120), headers })
  });
  const j = await r.json().catch(() => ({}));
  if (!r.ok || !j.ok) throw new Error(j.error || "本地后台返回 " + r.status);
  await updateBadge().catch(() => {});
  return j.task;
}

async function fallbackDownload(url, filename) {
  try {
    await chrome.downloads.download({ url, filename: filename || undefined, conflictAction: "uniquify" });
  } catch { /* 浏览器也接不住就只能算了 */ }
}

function nameFromDisposition(cd) {
  if (!cd) return "";
  let m = /filename\*\s*=\s*(?:UTF-8|utf-8)?''([^;]+)/i.exec(cd);
  if (m) { try { return decodeURIComponent(m[1].trim().replace(/^"|"$/g, "")); } catch { /* 用普通 filename */ } }
  m = /filename\s*=\s*"([^"]+)"/i.exec(cd) || /filename\s*=\s*([^;]+)/i.exec(cd);
  if (!m) return "";
  const v = m[1].trim().replace(/^"|"$/g, "");
  try { return decodeURIComponent(v); } catch { return v; }
}

async function probeDownloadName(url, headers, fallback) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), 1800);
  try {
    const r = await fetch(url, { method: "HEAD", headers, credentials: "include", redirect: "follow", cache: "no-store", signal: ctl.signal });
    if (r.ok) {
      const cd = nameFromDisposition(r.headers.get("content-disposition"));
      if (cd) return cd;
      let u = r.url || url;
      try { u = decodeURIComponent(new URL(u).pathname); } catch {}
      const fromFinal = baseName(u);
      if (fromFinal) return fromFinal;
    }
  } catch { /* HEAD 不被支持就用浏览器最初给的名称 */ }
  finally { clearTimeout(timer); }
  return fallback;
}

async function onCreated(item) {
  // 自己回退触发的浏览器下载不再截；其他扩展的下载也不抢
  if (item.byExtensionId || bypassUrls.has(item.url)) return;
  let target = item.finalUrl || item.url || "";
  if (!/^https?:\/\//i.test(target)) return;      // blob:/data: 等仍由浏览器自己下
  // 不等健康检查、不等响应头：onCreated 第一件事立刻取消并抹掉 Edge 原生下载项，
  // 否则原生下载气泡会挂着显示几百毫秒（之前的 8×100ms 等待是元凶）。
  let current = item;
  let canceled = false;
  try {
    await chrome.downloads.cancel(item.id);
    canceled = true;
  } catch { canceled = false; }
  if (!canceled) return;
  try { const got = await chrome.downloads.search({ id: item.id }); if (got && got[0]) current = got[0]; } catch {}
  await chrome.downloads.erase({ id: item.id }).catch(() => {});
  target = current.finalUrl || current.url || target;
  let filename = baseName(current.filename);
  // 后台没开：把原生下载还给浏览器；应急回退本来就应该出现浏览器下载项。
  if (!(await serverReady())) {
    bypassUrls.add(item.url);
    await fallbackDownload(target, filename);
    setTimeout(() => bypassUrls.delete(item.url), 5000);
    return;
  }
  const headers = { "User-Agent": navigator.userAgent, "Accept-Language": navigator.language || "zh-CN" };
  const cookie = await cookieHeaderFor(target, item.url);
  if (cookie) headers.Cookie = cookie;
  if (item.referrer) headers.Referer = item.referrer;
  filename = await probeDownloadName(target, headers, filename);
  item = current;
  try {
    await createTask({ url: target, filename: filename || undefined, headers });
    await updateBadge();
  } catch (err) {
    if (err && err.code === "duplicate") {
      await notifyDuplicate(err);
      return;
    }
    bypassUrls.add(item.url);
    await fallbackDownload(item.url || target, filename);
    setTimeout(() => bypassUrls.delete(item.url), 5000);
  }
}

async function setup() {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({ id: "dl2-download-link", title: "用 dl2 下载此链接", contexts: ["link"] });
  });
  try { await chrome.alarms.create(ALARM, { periodInMinutes: 0.5 }); } catch { /* 旧浏览器忽略 */ }
  await updateBadge();
}

chrome.runtime.onInstalled.addListener(setup);
chrome.runtime.onStartup.addListener(setup);
chrome.alarms.onAlarm.addListener((a) => { if (a.name === ALARM) updateBadge(); });
chrome.downloads.onCreated.addListener((item) => { onCreated(item).catch(() => {}); });

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg || typeof msg !== "object") return;
  if (msg.type === "dl2-sniff-list") {
    sniffList(msg.tabId).then(items => sendResponse({ ok: true, items }))
      .catch(e => sendResponse({ ok: false, items: [], error: String(e && e.message || e) }));
    return true;
  }
  if (msg.type === "dl2-video-download") {
    startVideoDownload(msg).then(task => sendResponse({ ok: true, task }))
      .catch(e => sendResponse({ ok: false, error: String(e && e.message || e) }));
    return true;
  }
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId !== "dl2-download-link" || !/^https?:\/\//i.test(info.linkUrl || "")) return;
  if (!(await serverReady())) return;
  const headers = { "User-Agent": navigator.userAgent, "Accept-Language": navigator.language || "zh-CN" };
  const cookie = await cookieHeaderFor(info.linkUrl);
  if (cookie) headers.Cookie = cookie;
  if (info.pageUrl) headers.Referer = info.pageUrl;
  try {
    await createTask({ url: info.linkUrl, headers });
    await updateBadge();
  } catch (err) {
    if (err && err.code === "duplicate") await notifyDuplicate(err);
  }
});
