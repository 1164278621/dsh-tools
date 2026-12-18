importScripts("config.js");

const API = (self.DL2_CONFIG && self.DL2_CONFIG.api) || "http://127.0.0.1:8765";
const TOKEN = (self.DL2_CONFIG && self.DL2_CONFIG.token) || "";
const ALARM = "dl2-progress";
const bypassUrls = new Set();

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
      await chrome.action.setBadgeText({ text: "" });
      await chrome.action.setTitle({ title: "dl2 下载 · 空闲" });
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
  if (!r.ok || !j.ok) throw new Error(j.error || "本地后台返回 " + r.status);
  return j.task;
}

async function fallbackDownload(url, filename) {
  try {
    await chrome.downloads.download({ url, filename: filename || undefined, conflictAction: "uniquify" });
  } catch { /* 浏览器也接不住就只能算了 */ }
}

async function onCreated(item) {
  // 自己回退触发的浏览器下载不再截；其他扩展的下载也不抢
  if (item.byExtensionId || bypassUrls.has(item.url)) return;
  let target = item.finalUrl || item.url || "";
  if (!/^https?:\/\//i.test(target)) return;      // blob:/data: 等仍由浏览器自己下
  if (!(await serverReady())) return;            // 后台没开就不影响浏览器正常下载
  let current = item;
  // onCreated 那一刻文件名多半还是 URL 的最后一段；先暂停几百毫秒，等响应头把
  // Content-Disposition 的真文件名带回来再取消，不能让所有下载都叫 file.bin。
  try {
    await chrome.downloads.pause(item.id);
    const initial = baseName(item.filename);
    for (let i = 0; i < 8; i++) {
      await new Promise(r => setTimeout(r, 100));
      const got = await chrome.downloads.search({ id: item.id });
      if (got && got[0]) {
        current = got[0];
        if (baseName(current.filename) !== initial || current.state !== "in_progress") break;
      }
    }
    if (current.state === "complete") return;      // 太快已经下完：这本就是浏览器自己的，不必重下
  } catch { /* 暂停/查询失败就按当前信息接管 */ }
  target = current.finalUrl || current.url || target;
  const filename = baseName(current.filename);
  item = current;
  let canceled = false;
  try {
    await chrome.downloads.cancel(item.id);
    canceled = true;
    await chrome.downloads.erase({ id: item.id }).catch(() => {});
  } catch {
    canceled = false;
  }
  if (!canceled) return;
  const headers = { "User-Agent": navigator.userAgent, "Accept-Language": navigator.language || "zh-CN" };
  const cookie = await cookieHeaderFor(target, item.url);
  if (cookie) headers.Cookie = cookie;
  if (item.referrer) headers.Referer = item.referrer;
  try {
    await createTask({ url: target, filename: filename || undefined, headers });
    await updateBadge();
  } catch {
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
  } catch { /* 本地后台不在或请求被拒：不弹窗打扰 */ }
});
