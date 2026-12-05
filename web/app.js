"use strict";
/* 电视直播网页版
   数据：与电视版同一份 channels.json（jsDelivr 三节点 + 本地缓存 + 内置兜底快照）
   播放：hls.js（本地文件）；Safari 用原生 HLS
   网页可播判定：预置线路经 2026-12-05 实测（CORS/https/编码），见 WEB_VERIFIED；
   自行导入的线路按 https 规则判定，播放失败时给出真实原因，不假装能播。 */

/* 读取顺序：raw 源站最先（永远最新，5 秒超时），再 jsDelivr 三节点兜底。
   2026-12-05 实测 jsDelivr @main 分支解析有延迟（purge 后仍返回旧文件），故 raw 优先保新鲜、jsDelivr 保国内可达。 */
var CHANNEL_URLS = [
  "https://raw.githubusercontent.com/bin999tool/shenghuogongjuxiang-update/main/channels.json",
  "https://gcore.jsdelivr.net/gh/bin999tool/shenghuogongjuxiang-update@main/channels.json",
  "https://testingcf.jsdelivr.net/gh/bin999tool/shenghuogongjuxiang-update@main/channels.json",
  "https://cdn.jsdelivr.net/gh/bin999tool/shenghuogongjuxiang-update@main/channels.json"
];
var FALLBACK_URL = "channels.fallback.json";
/* 节目单备用源：broadcastatlas 指南不带跨域头，浏览器读不到；epg.pw 国内指南带跨域头，按频道名匹配 */
var EPG_FALLBACKS = [
  "https://epg.pw/xmltv/epg_CN.xml.gz",
  "https://epg.pw/xmltv/epg_CN.xml"
];
/* 预置线路网页实测结论（2026-12-05，curl 带 Origin 头验证播放列表）：
   playable = https + 允许跨域 + H.264；conditional = 主列表通过、变体主机在验证网络不可达，待国内网络复测 */
var WEB_VERIFIED = {
  "dw": "playable",
  "france24": "playable",
  "aljazeera": "playable",
  "bbc-news": "playable",
  "trt-world": "playable",
  "abc-news-au": "playable",
  "neimenggu-tv": "playable",
  "zhejiang-tv": "playable",
  "cgtn": "conditional"
};

var LS_CHANNELS = "tvlive.channels.v1";
var LS_FAVS = "tvlive.favs.v1";
var LS_CUSTOM = "tvlive.custom.v1";
var LS_EPG = "tvlive.epg.v1";

var state = {
  data: null,
  custom: [],
  favs: new Set(),
  activeGroup: "all",
  search: "",
  onlyPlayable: false,
  current: null,      // {channel, lineIndex}
  hls: null,
  epgById: {},        // epgId -> [{start,stop,title}]
  epgByName: {},      // 归一化频道名 -> [{start,stop,title}]
  epgLoaded: false,
  triedLines: new Set()
};

function $(id) { return document.getElementById(id); }
function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); }
function normName(s) { return String(s || "").replace(/[\s\-·・]/g, "").toUpperCase(); }
function lsGet(k) { try { var v = localStorage.getItem(k); return v ? JSON.parse(v) : null; } catch (e) { return null; } }
function lsSet(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* 存储满则忽略 */ } }

/* ---------- 线路网页可播判定 ---------- */
function lineStatus(channel, line) {
  if (!line || !line.url) return { ok: false, reason: "待添加源" };
  var url = String(line.url);
  if (url.indexOf("http://") === 0 && location.protocol === "https:") {
    return { ok: false, reason: "网页暂不支持 · 需要http（https页面播不了http线路）" };
  }
  var v = WEB_VERIFIED[channel.id];
  if (v === "playable") return { ok: true, reason: "网页可播放" };
  if (v === "conditional") return { ok: true, conditional: true, reason: "网页可尝试 · 线路待复测" };
  if (/\.m3u8(\?|$)/i.test(url) || url.indexOf("m3u8") >= 0) return { ok: true, reason: "网页可尝试播放" };
  return { ok: true, reason: "网页可尝试播放" };
}
function channelStatus(channel) {
  var lines = channel.lines || [];
  if (!lines.length) return { kind: "none", text: "待添加源" };
  var anyOk = false, anyCond = false, firstReason = "";
  lines.forEach(function (ln) {
    var s = lineStatus(channel, ln);
    if (s.ok) { anyOk = true; if (s.conditional) anyCond = true; }
    else if (!firstReason) firstReason = s.reason;
  });
  if (anyOk) return { kind: anyCond ? "warn" : "ok", text: anyCond ? "网页可尝试 · 待复测" : "网页可播放" };
  return { kind: "bad", text: firstReason || "网页暂不支持" };
}
function isPlayable(channel) { var s = channelStatus(channel); return s.kind === "ok" || s.kind === "warn"; }

/* ---------- 数据加载 ---------- */
function fetchJson(url) {
  var ctrl = ("AbortController" in window) ? new AbortController() : null;
  var timer = ctrl ? setTimeout(function () { ctrl.abort(); }, 6000) : null;
  return fetch(url, { cache: "no-store", signal: ctrl ? ctrl.signal : undefined }).then(function (r) {
    if (timer) clearTimeout(timer);
    if (!r.ok) throw new Error("HTTP " + r.status);
    return r.json();
  }).catch(function (e) { if (timer) clearTimeout(timer); throw e; });
}
function fetchChannels() {
  var i = 0;
  function next() {
    if (i >= CHANNEL_URLS.length) return Promise.reject(new Error("all nodes failed"));
    var url = CHANNEL_URLS[i++];
    return fetchJson(url + "?t=" + Date.now()).catch(next);
  }
  return next();
}
function applyData(data, sourceLabel) {
  if (!data || !Array.isArray(data.channels)) return false;
  state.data = data;
  lsSet(LS_CHANNELS, { at: Date.now(), data: data });
  $("dataStatus").textContent = sourceLabel + " · 共 " + visibleChannels().length + " 个频道";
  applySplash(data);
  renderAll();
  loadEpg(data);
  loadSubscriptions(data);
  return true;
}
function bootData() {
  var cached = lsGet(LS_CHANNELS);
  if (cached && cached.data) {
    state.data = cached.data;
    $("dataStatus").textContent = "已显示上次保存的频道，正在更新…";
    applySplash(cached.data);
    renderAll();
    loadEpg(cached.data);
  }
  fetchChannels().then(function (data) {
    applyData(data, "频道已更新");
  }).catch(function () {
    if (state.data) { $("dataStatus").textContent = "网络更新失败，继续显示已保存的频道"; return; }
    fetchJson(FALLBACK_URL).then(function (data) {
      applyData(data, "使用内置频道（网络数据暂不可用）");
    }).catch(function () {
      $("dataStatus").textContent = "频道加载失败，请检查网络后刷新";
      $("emptyMsg").textContent = "频道加载失败，请检查网络后刷新页面。";
      $("emptyMsg").classList.remove("hidden");
    });
  });
}
function loadSubscriptions(data) {
  var subs = (data && data.subscriptions) || [];
  subs.forEach(function (s) {
    var url = typeof s === "string" ? s : (s && s.url);
    if (!url) return;
    if (s && typeof s === "object") {
      if (s.enabled === false) return;
      if (s.type === "xmltv") return; /* 节目单订阅在 loadEpg 里处理 */
    }
    fetch(url).then(function (r) { if (!r.ok) throw new Error(r.status); return r.text(); })
      .then(function (text) { mergeCustom(parsePlaylist(text), false); })
      .catch(function () { /* 订阅失败静默，本地导入不受影响 */ });
  });
}

/* ---------- 开屏 ---------- */
function applySplash(data) {
  var sp = data && data.splash;
  var bar = $("topbar");
  if (sp && sp.enabled && sp.imageUrl) {
    bar.classList.add("splash-bg");
    bar.style.backgroundImage = "linear-gradient(rgba(15,20,32,.55),rgba(15,20,32,.85)),url(" + sp.imageUrl + ")";
    var el = $("splash");
    el.style.backgroundImage = "url(" + sp.imageUrl + ")";
    el.classList.remove("hidden");
    var ms = Math.max(600, Math.min(5000, (sp.durationSec || 2) * 1000));
    var hide = function () { el.classList.add("hidden"); };
    el.onclick = hide;
    setTimeout(hide, ms);
  }
}

/* ---------- 频道集合 ---------- */
function visibleChannels() {
  var list = ((state.data && state.data.channels) || []).filter(function (c) { return !c.hidden; });
  return list.concat(state.custom);
}
function sortedGroups() {
  var gs = ((state.data && state.data.groups) || []).slice().sort(function (a, b) { return (a.sort || 0) - (b.sort || 0); });
  var hasCustom = gs.some(function (g) { return g.id === "custom"; });
  if (!hasCustom && state.custom.length) gs.push({ id: "custom", name: "自定义", sort: 999 });
  return gs;
}
function importGroupId() {
  var gs = (state.data && state.data.groups) || [];
  if (gs.some(function (g) { return g.id === "custom"; })) return "custom";
  return "custom";
}
function channelsOfGroup(gid) {
  var all = visibleChannels();
  if (gid === "all") return all;
  if (gid === "fav") return all.filter(function (c) { return state.favs.has(c.id); });
  return all.filter(function (c) { return c.groupId === gid; })
    .sort(function (a, b) { return (a.sort || 0) - (b.sort || 0); });
}
function filteredChannels() {
  var list = channelsOfGroup(state.activeGroup);
  if (state.onlyPlayable) list = list.filter(isPlayable);
  if (state.search) {
    var q = normName(state.search);
    list = visibleChannels().filter(function (c) {
      return normName(c.name).indexOf(q) >= 0 || normName(c.id).indexOf(q) >= 0;
    });
    if (state.onlyPlayable) list = list.filter(isPlayable);
  }
  return list;
}

/* ---------- 节目单 EPG ---------- */
function parseXmltvTime(s) {
  var m = String(s || "").match(/^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})\s*([+-]\d{4})?/);
  if (!m) return null;
  var iso = m[1] + "-" + m[2] + "-" + m[3] + "T" + m[4] + ":" + m[5] + ":" + m[6];
  var tz = m[7] ? (m[7].slice(0, 3) + ":" + m[7].slice(3)) : "Z";
  var t = Date.parse(iso + tz);
  return isNaN(t) ? null : t;
}
function fetchEpgText(url) {
  return fetch(url).then(function (r) {
    if (!r.ok) throw new Error("HTTP " + r.status);
    return r.arrayBuffer();
  }).then(function (buf) {
    var bytes = new Uint8Array(buf);
    var isGz = bytes.length > 2 && bytes[0] === 0x1f && bytes[1] === 0x8b;
    if (!isGz) return new TextDecoder("utf-8").decode(buf);
    if (typeof DecompressionStream === "undefined") throw new Error("no gzip support");
    var stream = new Blob([buf]).stream().pipeThrough(new DecompressionStream("gzip"));
    return new Response(stream).text();
  });
}
function parseEpg(xmlText) {
  var doc = new DOMParser().parseFromString(xmlText, "text/xml");
  if (doc.querySelector("parsererror")) throw new Error("xml parse error");
  var byId = {}, byName = {}, idToName = {};
  Array.prototype.forEach.call(doc.querySelectorAll("channel"), function (ch) {
    var id = ch.getAttribute("id");
    var dn = ch.querySelector("display-name");
    if (id && dn) idToName[id] = dn.textContent.trim();
  });
  Array.prototype.forEach.call(doc.querySelectorAll("programme"), function (p) {
    var chId = p.getAttribute("channel");
    var start = parseXmltvTime(p.getAttribute("start"));
    var stop = parseXmltvTime(p.getAttribute("stop"));
    var titleEl = p.querySelector("title");
    if (!chId || start == null || !titleEl) return;
    var item = { start: start, stop: stop || (start + 3600000), title: titleEl.textContent.trim() };
    (byId[chId] = byId[chId] || []).push(item);
    var nm = idToName[chId];
    if (nm) (byName[normName(nm)] = byName[normName(nm)] || []).push(item);
  });
  Object.keys(byId).forEach(function (k) { byId[k].sort(function (a, b) { return a.start - b.start; }); });
  Object.keys(byName).forEach(function (k) { byName[k].sort(function (a, b) { return a.start - b.start; }); });
  if (!Object.keys(byId).length) throw new Error("empty epg");
  return { byId: byId, byName: byName };
}
function loadEpg(data) {
  var xmltvSubs = (((data && data.subscriptions) || [])
    .filter(function (s) { return s && typeof s === "object" && s.type === "xmltv" && s.enabled !== false && s.url; })
    .map(function (s) { return s.url; }));
  var urls = (((data && data.epgUrls) || []).concat(xmltvSubs).concat(EPG_FALLBACKS));
  var i = 0;
  function next() {
    if (i >= urls.length) { state.epgLoaded = false; renderEpgBits(); return; }
    var url = urls[i++];
    fetchEpgText(url).then(function (text) {
      var parsed = parseEpg(text);
      state.epgById = parsed.byId;
      state.epgByName = parsed.byName;
      state.epgLoaded = true;
      renderEpgBits();
    }).catch(next);
  }
  next();
}
function epgFor(channel) {
  var list = null;
  if (channel.epgId && state.epgById[channel.epgId]) list = state.epgById[channel.epgId];
  if (!list) list = state.epgByName[normName(channel.name)];
  if (!list) {
    var short = normName(channel.name).replace(/综合|财经|综艺|中文国际|体育赛事|体育|电影|国防军事|电视剧|纪录|科教|戏曲|社会与法|新闻|少儿|音乐|奥林匹克|农业农村|超高清/g, "");
    if (short && short !== normName(channel.name)) list = state.epgByName[short];
  }
  if (!list || !list.length) return null;
  var now = Date.now();
  var cur = null, nxt = null;
  for (var i = 0; i < list.length; i++) {
    if (list[i].start <= now && now < list[i].stop) { cur = list[i]; nxt = list[i + 1] || null; break; }
    if (list[i].start > now) { nxt = list[i]; break; }
  }
  if (!cur && !nxt) return null;
  return { cur: cur, nxt: nxt };
}
function fmtTime(t) {
  var d = new Date(t);
  function p(n) { return (n < 10 ? "0" : "") + n; }
  return p(d.getHours()) + ":" + p(d.getMinutes());
}
function epgText(channel, withNext) {
  var e = epgFor(channel);
  if (!e) return state.epgLoaded ? "节目单暂无此频道" : "节目单加载中…";
  var s = "";
  if (e.cur) s = "正在播：" + e.cur.title + "（" + fmtTime(e.cur.start) + "–" + fmtTime(e.cur.stop) + "）";
  if (withNext && e.nxt) s += (s ? "　" : "") + "接下来：" + e.nxt.title + "（" + fmtTime(e.nxt.start) + "）";
  return s || "节目单暂无当前节目";
}
function renderEpgBits() {
  document.querySelectorAll("[data-epg-for]").forEach(function (el) {
    var id = el.getAttribute("data-epg-for");
    var ch = visibleChannels().find(function (c) { return c.id === id; });
    if (ch) el.textContent = epgText(ch, false);
  });
  if (state.current) $("nowEpg").innerHTML = "<b>节目单</b>　" + esc(epgText(state.current.channel, true));
}

/* ---------- 渲染 ---------- */
function renderGroups() {
  var box = $("groups");
  var html = "";
  function btn(id, name, count) {
    return '<button type="button" class="group-btn' + (state.activeGroup === id ? " active" : "") + '" data-group="' + esc(id) + '">' + esc(name) + '<span class="cnt">' + count + "</span></button>";
  }
  html += btn("all", "全部", visibleChannels().length);
  if (state.favs.size) html += btn("fav", "收藏", channelsOfGroup("fav").length);
  sortedGroups().forEach(function (g) {
    var n = channelsOfGroup(g.id).length;
    if (g.id === "custom" && n === 0) { html += btn(g.id, g.name, 0); return; }
    html += btn(g.id, g.name, n);
  });
  box.innerHTML = html;
  box.querySelectorAll("[data-group]").forEach(function (b) {
    b.addEventListener("click", function () {
      state.activeGroup = b.getAttribute("data-group");
      state.search = ""; $("search").value = "";
      renderAll();
    });
  });
}
function logoHtml(c) {
  if (c.logo) return '<img class="logo" src="' + esc(c.logo) + '" alt="" loading="lazy" onerror="this.outerHTML=\'<div class=&quot;logo-text&quot;>' + esc(c.name.slice(0, 4)) + '</div>\'">';
  return '<div class="logo-text">' + esc(c.name.slice(0, 4)) + "</div>";
}
function renderGrid() {
  var list = filteredChannels();
  var title = "全部频道";
  if (state.search) title = "搜索：" + state.search;
  else if (state.activeGroup === "fav") title = "我的收藏";
  else if (state.activeGroup !== "all") {
    var g = sortedGroups().find(function (x) { return x.id === state.activeGroup; });
    title = g ? g.name : title;
  }
  $("gridTitle").textContent = title + "（" + list.length + "）";
  var grid = $("grid");
  if (!list.length) {
    grid.innerHTML = "";
    $("emptyMsg").textContent = state.activeGroup === "custom" ? "还没有导入频道。用页面上方「导入我自己的频道」添加。" : "没有符合条件的频道。";
    $("emptyMsg").classList.remove("hidden");
    return;
  }
  $("emptyMsg").classList.add("hidden");
  grid.innerHTML = list.map(function (c) {
    var st = channelStatus(c);
    var playing = state.current && state.current.channel.id === c.id;
    var badgeCls = st.kind === "ok" ? "ok" : st.kind === "warn" ? "warn" : st.kind === "bad" ? "bad" : "";
    var action = "";
    if (st.kind === "ok" || st.kind === "warn") {
      action = '<button type="button" class="play-btn" data-play="' + esc(c.id) + '">' + (playing ? "播放中" : "▶ 播放") + "</button>";
    } else if (st.kind === "none") {
      action = '<span class="badge">待添加源</span>';
    } else {
      action = '<span class="badge bad">' + esc(st.text) + "</span>";
    }
    var fav = state.favs.has(c.id);
    return '<article class="card' + (playing ? " playing" : "") + '">' +
      '<div class="card-top">' + logoHtml(c) + '<div class="card-name">' + esc(c.name) + "</div></div>" +
      '<div class="card-epg" data-epg-for="' + esc(c.id) + '">' + esc(epgText(c, false)) + "</div>" +
      '<div class="card-actions">' + action +
      (st.kind === "ok" || st.kind === "warn" ? '<span class="badge ' + badgeCls + '">' + esc(st.text) + "</span>" : "") +
      '<button type="button" class="star-btn' + (fav ? " on" : "") + '" data-fav="' + esc(c.id) + '" aria-label="收藏">' + (fav ? "★" : "☆") + "</button>" +
      "</div></article>";
  }).join("");
  grid.querySelectorAll("[data-play]").forEach(function (b) {
    b.addEventListener("click", function () {
      var ch = visibleChannels().find(function (c) { return c.id === b.getAttribute("data-play"); });
      if (ch) playChannel(ch, firstPlayableLine(ch));
    });
  });
  grid.querySelectorAll("[data-fav]").forEach(function (b) {
    b.addEventListener("click", function () { toggleFav(b.getAttribute("data-fav")); });
  });
}
function renderAll() { renderGroups(); renderGrid(); renderNow(); }
function renderNow() {
  var cur = state.current;
  var favBtn = $("favBtn");
  if (!cur) { $("nowName").textContent = "未选择频道"; favBtn.classList.add("hidden"); $("lineBtns").innerHTML = ""; return; }
  var c = cur.channel;
  $("nowName").textContent = c.name;
  favBtn.classList.remove("hidden");
  var fav = state.favs.has(c.id);
  favBtn.textContent = fav ? "★ 已收藏" : "☆ 收藏";
  favBtn.classList.toggle("on", fav);
  $("nowEpg").innerHTML = "<b>节目单</b>　" + esc(epgText(c, true));
  $("lineBtns").innerHTML = (c.lines || []).map(function (ln, idx) {
    var s = lineStatus(c, ln);
    return '<button type="button" class="line-btn' + (idx === cur.lineIndex ? " active" : "") + '" data-line="' + idx + '"' + (s.ok ? "" : " disabled") + ' title="' + esc(s.reason) + '">' + esc(ln.name || ("线路" + (idx + 1))) + (s.ok ? "" : "（网页暂不支持）") + "</button>";
  }).join("");
  $("lineBtns").querySelectorAll("[data-line]").forEach(function (b) {
    b.addEventListener("click", function () { playChannel(c, parseInt(b.getAttribute("data-line"), 10)); });
  });
}
function toggleFav(id) {
  if (state.favs.has(id)) state.favs.delete(id); else state.favs.add(id);
  lsSet(LS_FAVS, Array.from(state.favs));
  if (state.activeGroup === "fav" && !state.favs.size) state.activeGroup = "all";
  renderAll();
}
function firstPlayableLine(c) {
  var lines = c.lines || [];
  for (var i = 0; i < lines.length; i++) if (lineStatus(c, lines[i]).ok) return i;
  return 0;
}

/* ---------- 播放 ---------- */
function setStatus(msg, isErr) {
  var el = $("playStatus");
  el.textContent = msg || "";
  el.classList.toggle("err", !!isErr);
}
function destroyHls() {
  if (state.hls) { try { state.hls.destroy(); } catch (e) {} state.hls = null; }
}
function playChannel(channel, lineIndex) {
  var lines = channel.lines || [];
  if (!lines.length) { setStatus("这个频道还没有线路（待添加源）。", true); return; }
  var line = lines[lineIndex] || lines[0];
  var st = lineStatus(channel, line);
  if (!st.ok) { setStatus(st.reason + "。电视版可正常播放。", true); return; }
  state.current = { channel: channel, lineIndex: lineIndex };
  state.triedLines = new Set([lineIndex]);
  renderAll();
  startPlayback(channel, lineIndex, false);
  document.querySelector(".player-card").scrollIntoView({ behavior: "smooth", block: "start" });
}
function startPlayback(channel, lineIndex, isAutoRetry) {
  var line = channel.lines[lineIndex];
  var video = $("video");
  $("videoHint").classList.add("hidden");
  setStatus("正在打开「" + channel.name + " · " + (line.name || "线路") + "」…");
  destroyHls();
  video.removeAttribute("src");
  video.load();
  var url = line.url;
  var isHls = /\.m3u8(\?|$)/i.test(url) || url.indexOf("m3u8") >= 0;
  var nativeHls = video.canPlayType && video.canPlayType("application/vnd.apple.mpegurl");
  if (!isHls || nativeHls) {
    video.src = url;
    video.play().catch(function () { setStatus("已加载，点播放器上的播放键开始。"); });
    video.onerror = function () { onPlayFail(channel, lineIndex, "浏览器没能打开这条线路"); };
    video.onplaying = function () { setStatus("正在播放：" + channel.name); };
    return;
  }
  if (typeof Hls === "undefined" || !Hls.isSupported()) {
    setStatus("这个浏览器不支持网页直播播放，请换 Chrome/Edge/Safari 试试，或用电视版。", true);
    return;
  }
  var hls = new Hls({ capLevelToPlayerSize: true, maxBufferLength: 30 });
  state.hls = hls;
  hls.loadSource(url);
  hls.attachMedia(video);
  hls.on(Hls.Events.MANIFEST_PARSED, function () {
    try {
      var cap = -1;
      hls.levels.forEach(function (lv, i) { if ((lv.height || 0) <= 1080) cap = i; });
      if (cap >= 0) hls.autoLevelCapping = cap;
    } catch (e) {}
    video.play().catch(function () { setStatus("已加载，点播放器上的播放键开始。"); });
  });
  hls.on(Hls.Events.ERROR, function (evt, data) {
    if (!data || !data.fatal) return;
    var reason = "线路打开失败";
    if (data.type === Hls.ErrorTypes.NETWORK_ERROR) reason = "网页暂不支持 · 浏览器跨域限制或线路连不上";
    else if (data.type === Hls.ErrorTypes.MEDIA_ERROR) reason = "网页暂不支持 · 编码不支持或媒体错误";
    onPlayFail(channel, lineIndex, reason);
  });
  video.onplaying = function () { setStatus("正在播放：" + channel.name + "（" + (line.name || "线路") + "）"); };
}
function onPlayFail(channel, lineIndex, reason) {
  var lines = channel.lines || [];
  for (var i = 0; i < lines.length; i++) {
    if (!state.triedLines.has(i) && lineStatus(channel, lines[i]).ok) {
      state.triedLines.add(i);
      state.current = { channel: channel, lineIndex: i };
      setStatus(reason + "，自动换「" + (lines[i].name || "另一条线路") + "」重试…", true);
      renderNow();
      startPlayback(channel, i, true);
      return;
    }
  }
  destroyHls();
  setStatus(reason + "。这条线路在网页上播不了，电视版可正常播放；也可以稍后再试。", true);
  $("videoHint").textContent = "网页暂不支持这条线路，请换个频道，或在电视版观看";
  $("videoHint").classList.remove("hidden");
}

/* ---------- 导入 M3U / TXT ---------- */
function parsePlaylist(text) {
  var out = [];
  var lines = String(text || "").split(/\r?\n/);
  var isM3u = text.indexOf("#EXTM3U") >= 0 || text.indexOf("#EXTINF") >= 0;
  if (isM3u) {
    var cur = null;
    lines.forEach(function (raw) {
      var line = raw.trim();
      if (line.indexOf("#EXTINF") === 0) {
        var name = line.split(",").slice(1).join(",").trim() || "未命名频道";
        var logoM = line.match(/tvg-logo="([^"]*)"/);
        cur = { name: name, logo: logoM ? logoM[1] : "" };
      } else if (line && line.indexOf("#") !== 0 && cur) {
        out.push({ name: cur.name, logo: cur.logo, url: line });
        cur = null;
      }
    });
  } else {
    lines.forEach(function (raw) {
      var line = raw.trim();
      if (!line || line.indexOf("#genre#") >= 0) return;
      var idx = line.indexOf(",");
      if (idx > 0) {
        var name = line.slice(0, idx).trim();
        var url = line.slice(idx + 1).trim();
        if (/^https?:\/\//i.test(url)) out.push({ name: name || "未命名频道", logo: "", url: url });
      }
    });
  }
  return out;
}
function mergeCustom(items, persist) {
  if (!items.length) return 0;
  var seen = new Set(state.custom.map(function (c) { return (c.lines[0] || {}).url; }));
  var added = 0;
  items.forEach(function (it, i) {
    if (!it.url || seen.has(it.url)) return;
    seen.add(it.url);
    state.custom.push({
      id: "custom-" + Math.abs(hashCode(it.url)),
      name: it.name || "未命名频道",
      groupId: importGroupId(),
      logo: it.logo || "",
      epgId: "",
      sort: 1000 + state.custom.length,
      hidden: false,
      lines: [{ name: "导入线路", url: it.url }]
    });
    added++;
  });
  if (persist !== false) lsSet(LS_CUSTOM, state.custom);
  if (added) renderAll();
  return added;
}
function hashCode(s) { var h = 0; for (var i = 0; i < s.length; i++) { h = ((h << 5) - h + s.charCodeAt(i)) | 0; } return h; }
function importFromUrl() {
  var url = $("importUrl").value.trim();
  var msg = $("importMsg");
  if (!/^https?:\/\//i.test(url)) { msg.textContent = "请粘贴完整的订阅链接"; return; }
  msg.textContent = "正在导入…";
  fetch(url).then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.text(); })
    .then(function (text) {
      var n = mergeCustom(parsePlaylist(text), true);
      msg.textContent = n ? ("已导入 " + n + " 个频道到「自定义」") : "链接里没有可识别的频道，或已导入过";
      if (n) { state.activeGroup = "custom"; renderAll(); }
    })
    .catch(function () { msg.textContent = "导入失败：链接打不开或不允许跨域读取，可下载文件后用「选择文件导入」"; });
}
function importFromFile(file) {
  var msg = $("importMsg");
  var reader = new FileReader();
  reader.onload = function () {
    var n = mergeCustom(parsePlaylist(String(reader.result || "")), true);
    msg.textContent = n ? ("已导入 " + n + " 个频道到「自定义」") : "文件里没有可识别的频道，或已导入过";
    if (n) { state.activeGroup = "custom"; renderAll(); }
  };
  reader.onerror = function () { msg.textContent = "文件读取失败，请重试"; };
  reader.readAsText(file);
}

/* ---------- 初始化 ---------- */
function init() {
  state.favs = new Set(lsGet(LS_FAVS) || []);
  state.custom = lsGet(LS_CUSTOM) || [];
  $("search").addEventListener("input", function (e) { state.search = e.target.value.trim(); renderGrid(); });
  $("onlyPlayable").addEventListener("change", function (e) { state.onlyPlayable = e.target.checked; renderGrid(); });
  $("favBtn").addEventListener("click", function () { if (state.current) toggleFav(state.current.channel.id); });
  $("importUrlBtn").addEventListener("click", importFromUrl);
  $("importFile").addEventListener("change", function (e) { if (e.target.files && e.target.files[0]) importFromFile(e.target.files[0]); e.target.value = ""; });
  $("clearCustom").addEventListener("click", function () {
    state.custom = [];
    lsSet(LS_CUSTOM, []);
    $("importMsg").textContent = "已清除导入的频道";
    if (state.activeGroup === "custom") state.activeGroup = "all";
    renderAll();
  });
  setInterval(renderEpgBits, 60000);
  var su = $("shareUrl");
  if (su) su.textContent = "本页地址：" + location.href.split("#")[0];
  bootData();
}
document.addEventListener("DOMContentLoaded", init);
