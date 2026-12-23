const CORE_NAMES = new Set([
  "PHPSESSID",
  "GINFO",
  "GKEY",
  "yyets_session",
  "cf_clearance",
  "__cf_bm",
]);

let cachedCookies = [];

function rankCookie(c) {
  let score = 0;
  if (c.domain === "www.yysub.cc") score += 4;
  else if (c.domain === ".yysub.cc" || c.domain === "yysub.cc") score += 2;
  score += Math.min((c.path || "/").length, 50) / 100;
  if (c.httpOnly) score += 0.5;
  return score;
}

function dedupeCookies(list) {
  const byName = new Map();
  for (const c of list) {
    if (!c.name) continue;
    const prev = byName.get(c.name);
    if (!prev || rankCookie(c) > rankCookie(prev)) {
      byName.set(c.name, c);
    }
  }
  return Array.from(byName.values()).sort((a, b) => {
    const aCore = CORE_NAMES.has(a.name) ? 0 : 1;
    const bCore = CORE_NAMES.has(b.name) ? 0 : 1;
    if (aCore !== bCore) return aCore - bCore;
    return a.name.localeCompare(b.name);
  });
}

function parseUidFromGinfo(cookies) {
  const ginfo = cookies.find((c) => c.name === "GINFO");
  if (!ginfo || !ginfo.value) return null;
  let decoded = ginfo.value;
  try {
    decoded = decodeURIComponent(decoded);
  } catch (_) {
    // keep raw value
  }
  const m = decoded.match(/(?:^|&)uid=(\d+)/);
  return m ? m[1] : null;
}

function selectedMode() {
  const checked = document.querySelector('input[name="mode"]:checked');
  return checked ? checked.value : "core";
}

function render() {
  const badge = document.getElementById("statusBadge");
  const chips = document.getElementById("cookieChips");
  const output = document.getElementById("cookieOutput");
  const copyBtn = document.getElementById("copyBtn");
  const statusMsg = document.getElementById("statusMsg");

  statusMsg.textContent = "";
  chips.textContent = "";

  const uid = parseUidFromGinfo(cachedCookies);
  const hasSess = cachedCookies.some((c) => c.name === "PHPSESSID");
  const hasGkey = cachedCookies.some((c) => c.name === "GKEY");

  if (uid && (hasSess || hasGkey)) {
    badge.textContent = `已登录 · uid=${uid}`;
    badge.className = "badge ok";
  } else if (cachedCookies.length > 0) {
    badge.textContent = "未登录或凭据不全";
    badge.className = "badge warn";
  } else {
    badge.textContent = "未读取到 Cookie";
    badge.className = "badge err";
  }

  const mode = selectedMode();
  const filtered =
    mode === "core"
      ? cachedCookies.filter((c) => CORE_NAMES.has(c.name))
      : cachedCookies;

  const listToUse = filtered.length > 0 ? filtered : cachedCookies;

  for (const c of listToUse) {
    const span = document.createElement("span");
    span.className = CORE_NAMES.has(c.name) ? "chip key" : "chip";
    span.textContent = c.httpOnly ? `${c.name} (HttpOnly)` : c.name;
    chips.appendChild(span);
  }

  const headerStr = listToUse.map((c) => `${c.name}=${c.value}`).join("; ");
  output.value = headerStr;
  copyBtn.disabled = !headerStr;
}

async function loadCookies() {
  const badge = document.getElementById("statusBadge");
  badge.textContent = "读取中…";
  badge.className = "badge";
  try {
    const raw = await chrome.cookies.getAll({ domain: "yysub.cc" });
    cachedCookies = dedupeCookies(raw || []);
    render();
  } catch (err) {
    badge.textContent = "读取失败";
    badge.className = "badge err";
    document.getElementById("statusMsg").textContent = String(err);
  }
}

async function copyCookie() {
  const output = document.getElementById("cookieOutput");
  const statusMsg = document.getElementById("statusMsg");
  const text = output.value.trim();
  if (!text) return;
  try {
    await navigator.clipboard.writeText(text);
  } catch (_) {
    output.select();
    document.execCommand("copy");
  }
  statusMsg.textContent = `已复制 ${text.length} 字符，可直接粘贴到 Reelay`;
}

document.addEventListener("DOMContentLoaded", () => {
  document.getElementById("copyBtn").addEventListener("click", copyCookie);
  document.getElementById("refreshBtn").addEventListener("click", loadCookies);
  for (const radio of document.querySelectorAll('input[name="mode"]')) {
    radio.addEventListener("change", render);
  }
  loadCookies();
});
