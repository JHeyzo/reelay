// ==UserScript==
// @name         YYSUB Cookie 抓取助手
// @namespace    https://github.com/JHeyzo/reelay
// @version      1.1.0
// @description  适配 Android Chrome + chromix / Tampermonkey / ScriptCat：一键抓取 www.yysub.cc 完整登录 Cookie（支持 GM.cookie / GM_cookie 读取 HttpOnly 的 PHPSESSID 与 GKEY），供 Reelay 使用。纯本地运行，不上传任何数据。
// @author       Reelay
// @match        https://*.yysub.cc/*
// @match        https://yysub.cc/*
// @match        http://*.yysub.cc/*
// @match        http://yysub.cc/*
// @grant        GM.cookie
// @grant        GM_cookie
// @grant        GM_setClipboard
// @grant        GM_registerMenuCommand
// @run-at       document-idle
// ==/UserScript==

(function () {
  "use strict";

  const CORE_NAMES = new Set([
    "PHPSESSID",
    "GINFO",
    "GKEY",
    "yyets_session",
    "cf_clearance",
    "__cf_bm",
  ]);

  function parseDocumentCookies() {
    if (!document.cookie) return [];
    return document.cookie
      .split(";")
      .map((item) => item.trim())
      .filter(Boolean)
      .map((pair) => {
        const idx = pair.indexOf("=");
        if (idx <= 0) return null;
        return {
          name: pair.slice(0, idx).trim(),
          value: pair.slice(idx + 1).trim(),
          httpOnly: false,
          domain: window.location.hostname,
          path: "/",
        };
      })
      .filter(Boolean);
  }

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
      if (!c || !c.name) continue;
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

  function parseUid(cookies) {
    const ginfo = cookies.find((c) => c.name === "GINFO");
    if (!ginfo || !ginfo.value) return null;
    let decoded = ginfo.value;
    try {
      decoded = decodeURIComponent(decoded);
    } catch (_) {
      // keep raw
    }
    const m = decoded.match(/(?:^|&)uid=(\d+)/);
    return m ? m[1] : null;
  }

  async function listViaModernGm(url) {
    if (typeof GM === "undefined" || !GM || !GM.cookie || typeof GM.cookie.list !== "function") {
      return { supported: false };
    }
    // 传当前页面 URL，让 chromix 直接走当前标签页的 Network.getCookies，最快最稳
    const list = await GM.cookie.list({ url });
    return { supported: true, cookies: Array.isArray(list) ? list : [] };
  }

  function listViaLegacyGm(url) {
    return new Promise((resolve) => {
      if (typeof GM_cookie === "undefined" || !GM_cookie || typeof GM_cookie.list !== "function") {
        resolve({ supported: false });
        return;
      }
      try {
        GM_cookie.list({ url }, (cookies, err) => {
          if (err) {
            resolve({ supported: true, error: String(err) });
          } else {
            resolve({ supported: true, cookies: Array.isArray(cookies) ? cookies : [] });
          }
        });
      } catch (err) {
        resolve({ supported: true, error: String(err && err.message ? err.message : err) });
      }
    });
  }

  async function readCookies() {
    const docList = parseDocumentCookies();
    const url = window.location.href;
    let apiError = "";

    try {
      const modern = await listViaModernGm(url);
      if (modern.supported) {
        return {
          cookies: dedupeCookies([...docList, ...modern.cookies]),
          source: "GM.cookie",
          error: "",
        };
      }
    } catch (err) {
      apiError = String(err && err.message ? err.message : err);
    }

    const legacy = await listViaLegacyGm(url);
    if (legacy.supported) {
      if (!legacy.error) {
        return {
          cookies: dedupeCookies([...docList, ...legacy.cookies]),
          source: "GM_cookie",
          error: "",
        };
      }
      apiError = legacy.error;
    }

    return {
      cookies: dedupeCookies(docList),
      source: "document.cookie",
      error: apiError,
    };
  }

  async function copyText(text) {
    if (typeof GM_setClipboard === "function") {
      GM_setClipboard(text, "text");
      return;
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
      return;
    }
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
  }

  function createUI() {
    if (document.getElementById("reelay-yysub-ck-btn")) return;

    const btn = document.createElement("button");
    btn.id = "reelay-yysub-ck-btn";
    btn.type = "button";
    btn.textContent = "抓取 YYSUB CK";
    Object.assign(btn.style, {
      position: "fixed",
      right: "20px",
      bottom: "28px",
      zIndex: "2147483646",
      padding: "12px 20px",
      borderRadius: "999px",
      border: "2px solid #f6b83d",
      background: "#16181f",
      color: "#f6b83d",
      fontSize: "16px",
      fontWeight: "600",
      cursor: "pointer",
      boxShadow: "0 8px 24px rgba(0,0,0,0.4)",
      fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif',
    });

    btn.addEventListener("click", openPanel);
    document.body.appendChild(btn);

    if (typeof GM_registerMenuCommand === "function") {
      try {
        GM_registerMenuCommand("抓取 YYSUB Cookie", openPanel);
      } catch (_) {
        // ignore
      }
    }
  }

  async function openPanel() {
    const old = document.getElementById("reelay-yysub-ck-modal");
    if (old) old.remove();

    const { cookies, source, error } = await readCookies();
    const uid = parseUid(cookies);
    const hasSess = cookies.some((c) => c.name === "PHPSESSID");
    const hasGkey = cookies.some((c) => c.name === "GKEY");
    const hasAnyHttpOnly = cookies.some((c) => c.httpOnly);

    const overlay = document.createElement("div");
    overlay.id = "reelay-yysub-ck-modal";
    Object.assign(overlay.style, {
      position: "fixed",
      inset: "0",
      zIndex: "2147483647",
      background: "rgba(0,0,0,0.62)",
      display: "flex",
      alignItems: "center",
      justifyContent: "center",
      padding: "20px",
      fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif',
    });

    const box = document.createElement("div");
    Object.assign(box.style, {
      width: "min(680px, 94vw)",
      background: "#14171f",
      color: "#e8ecf1",
      border: "1px solid #2b3140",
      borderRadius: "16px",
      padding: "22px",
      boxShadow: "0 18px 48px rgba(0,0,0,0.55)",
      fontSize: "16px",
      lineHeight: "1.5",
    });

    const header = document.createElement("div");
    Object.assign(header.style, {
      display: "flex",
      alignItems: "center",
      justifyContent: "space-between",
      gap: "12px",
      marginBottom: "14px",
      flexWrap: "wrap",
    });

    const title = document.createElement("div");
    title.textContent = "YYSUB Cookie 抓取助手 v1.1";
    title.style.fontWeight = "700";
    title.style.fontSize = "19px";

    const badge = document.createElement("span");
    const complete = Boolean(uid && (hasSess || hasGkey));
    Object.assign(badge.style, {
      fontSize: "14px",
      padding: "4px 12px",
      borderRadius: "999px",
      border: "1px solid #2b3140",
      background: "#1e222d",
      color: complete ? "#22c55e" : "#f59e0b",
    });
    badge.textContent = complete
      ? `完整登录 CK · uid=${uid}`
      : uid
      ? `缺 HttpOnly CK · uid=${uid}`
      : "未检测到登录信息";

    header.append(title, badge);

    const chips = document.createElement("div");
    Object.assign(chips.style, {
      display: "flex",
      flexWrap: "wrap",
      gap: "8px",
      marginBottom: "12px",
    });

    const modeBar = document.createElement("div");
    Object.assign(modeBar.style, {
      display: "flex",
      gap: "18px",
      marginBottom: "10px",
      color: "#9aa4b2",
      fontSize: "15px",
      flexWrap: "wrap",
    });

    let mode = "core";
    const mkRadio = (val, labelText, checked) => {
      const lbl = document.createElement("label");
      lbl.style.display = "inline-flex";
      lbl.style.alignItems = "center";
      lbl.style.gap = "6px";
      lbl.style.cursor = "pointer";
      const inp = document.createElement("input");
      inp.type = "radio";
      inp.name = "reelay_yysub_ck_mode";
      inp.value = val;
      inp.checked = checked;
      inp.style.transform = "scale(1.2)";
      inp.addEventListener("change", () => {
        mode = val;
        refreshView();
      });
      lbl.append(inp, document.createTextNode(labelText));
      return lbl;
    };
    modeBar.append(
      mkRadio("core", "仅核心登录 CK（推荐）", true),
      mkRadio("all", "全部 yysub.cc CK", false)
    );

    const textarea = document.createElement("textarea");
    textarea.readOnly = true;
    Object.assign(textarea.style, {
      width: "100%",
      height: "150px",
      boxSizing: "border-box",
      background: "#0c0e13",
      color: "#d6dde6",
      border: "1px solid #2b3140",
      borderRadius: "10px",
      padding: "10px 12px",
      fontFamily: "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace",
      fontSize: "13px",
      lineHeight: "1.45",
      wordBreak: "break-all",
    });

    const note = document.createElement("div");
    Object.assign(note.style, {
      marginTop: "10px",
      fontSize: "14px",
      color: "#cbd5e1",
      lineHeight: "1.55",
      background: "#1b202b",
      border: "1px solid #2b3140",
      borderRadius: "10px",
      padding: "10px 12px",
      whiteSpace: "pre-line",
    });

    const status = document.createElement("div");
    Object.assign(status.style, {
      minHeight: "20px",
      marginTop: "8px",
      fontSize: "14px",
      color: "#22c55e",
    });

    const actions = document.createElement("div");
    Object.assign(actions.style, {
      display: "flex",
      gap: "10px",
      marginTop: "12px",
    });

    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.textContent = "一键复制 Cookie";
    Object.assign(copyBtn.style, {
      flex: "1",
      height: "44px",
      border: "none",
      borderRadius: "10px",
      background: "#f6b83d",
      color: "#161207",
      fontSize: "16px",
      fontWeight: "700",
      cursor: "pointer",
    });

    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.textContent = "关闭";
    Object.assign(closeBtn.style, {
      width: "100px",
      height: "44px",
      border: "1px solid #2b3140",
      borderRadius: "10px",
      background: "#232834",
      color: "#e8ecf1",
      fontSize: "15px",
      cursor: "pointer",
    });

    actions.append(copyBtn, closeBtn);

    function refreshView() {
      chips.textContent = "";
      const filtered =
        mode === "core"
          ? cookies.filter((c) => CORE_NAMES.has(c.name))
          : cookies;
      const list = filtered.length > 0 ? filtered : cookies;

      for (const c of list) {
        const chip = document.createElement("span");
        Object.assign(chip.style, {
          fontSize: "13px",
          padding: "3px 8px",
          borderRadius: "6px",
          background: "#232834",
          color: CORE_NAMES.has(c.name) ? "#f6b83d" : "#9aa4b2",
        });
        chip.textContent = c.httpOnly ? `${c.name} (HttpOnly)` : c.name;
        chips.appendChild(chip);
      }

      const headerStr = list.map((c) => `${c.name}=${c.value}`).join("; ");
      textarea.value = headerStr;
      copyBtn.disabled = !headerStr;

      if (complete) {
        note.style.borderColor = "rgba(34, 197, 94, 0.4)";
        note.textContent =
          `读取方式：${source}（已抓全核心登录 Cookie${hasAnyHttpOnly ? "，含 HttpOnly" : ""}）。直接复制粘贴到 Reelay 即可！`;
      } else if (source === "GM.cookie" || source === "GM_cookie") {
        note.style.borderColor = "rgba(245, 158, 11, 0.5)";
        note.textContent =
          `读取方式：${source}，但未拿到 HttpOnly Cookie（PHPSESSID / GKEY）。\n` +
          `请在 chromix 打开以下两项开关后刷新本页：\n` +
          `1. Chrome ⋮ → 设置 → chromix → 模块设置 → 脚本权限 → 打开「允许访问 HttpOnly Cookie」\n` +
          `2. chromix → 用户脚本 → 点进「YYSUB Cookie 抓取助手」→ 打开「允许此脚本访问 HttpOnly Cookie」`;
      } else {
        note.style.borderColor = "rgba(239, 68, 68, 0.45)";
        note.textContent =
          `读取方式：${source}（GM.cookie / GM_cookie 不可用${error ? "：" + error : ""}）。\n` +
          `如正在使用 chromix，请确保不是无痕标签页，并检查 chromix 模块设置与本脚本详情页的「HttpOnly Cookie」权限开关。`;
      }
    }

    copyBtn.addEventListener("click", async () => {
      const val = textarea.value.trim();
      if (!val) return;
      try {
        await copyText(val);
        status.style.color = "#22c55e";
        status.textContent = `已复制 ${val.length} 字符到剪贴板`;
      } catch (err) {
        status.style.color = "#ef4444";
        status.textContent = `复制失败：${err}`;
      }
    });

    closeBtn.addEventListener("click", () => overlay.remove());
    overlay.addEventListener("click", (e) => {
      if (e.target === overlay) overlay.remove();
    });

    refreshView();
    box.append(header, chips, modeBar, textarea, note, actions, status);
    overlay.appendChild(box);
    document.body.appendChild(overlay);
  }

  createUI();
})();
