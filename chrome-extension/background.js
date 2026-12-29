const DEFAULT_BACKEND_URL = "https://zoperator-backend.onrender.com";
const HEARTBEAT_ALARM = "zoperator-heartbeat";

function normalizeBackendUrl(raw) {
  const trimmed = String(raw || "").trim().replace(/\/+$/, "");
  if (!trimmed) {
    throw new Error("Backend URL cannot be empty.");
  }
  let parsed;
  try {
    parsed = new URL(trimmed);
  } catch {
    throw new Error("Enter a valid http:// or https:// Backend URL.");
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new Error("Backend URL must start with http:// or https://.");
  }
  return trimmed;
}

let pollTimerId = null;
let isPolling = false;
const taskTabMap = new Map();
const TASK_TAB_TTL_MS = 30 * 60 * 1000;

function getSessionStorageArea() {
  return chrome.storage && chrome.storage.session ? chrome.storage.session : chrome.storage.local;
}

async function loadTaskTabMap() {
  try {
    const area = getSessionStorageArea();
    const data = await area.get(["zopTaskTabs"]);
    const raw = (data && data.zopTaskTabs) || {};
    const now = Date.now();
    for (const [tid, entry] of Object.entries(raw)) {
      if (entry && typeof entry.tabId === "number" && now - (entry.updatedAt || 0) < TASK_TAB_TTL_MS) {
        taskTabMap.set(tid, entry);
      }
    }
  } catch {
    // ignore storage read errors
  }
}

async function saveTaskTabMap() {
  try {
    const area = getSessionStorageArea();
    const obj = {};
    for (const [tid, entry] of taskTabMap.entries()) {
      obj[tid] = entry;
    }
    await area.set({ zopTaskTabs: obj });
  } catch {
    // ignore storage write errors
  }
}

async function getPinnedTab(taskId) {
  if (!taskId) return null;
  if (!taskTabMap.has(taskId)) {
    await loadTaskTabMap();
  }
  const entry = taskTabMap.get(taskId);
  if (!entry || typeof entry.tabId !== "number") return null;
  try {
    const tab = await chrome.tabs.get(entry.tabId);
    if (!tab) {
      taskTabMap.delete(taskId);
      await saveTaskTabMap();
      return null;
    }
    return tab;
  } catch {
    taskTabMap.delete(taskId);
    await saveTaskTabMap();
    return null;
  }
}

async function setPinnedTab(taskId, tabId) {
  if (!taskId || typeof tabId !== "number") return;
  taskTabMap.set(taskId, { tabId, updatedAt: Date.now() });
  await saveTaskTabMap();
}

async function clearPinnedTab(taskId) {
  if (!taskId) return;
  if (taskTabMap.delete(taskId)) {
    console.info("[Z-Operator] Cleared pinned tab for task:", taskId);
    await saveTaskTabMap();
  }
}

chrome.tabs.onRemoved.addListener((closedTabId) => {
  let changed = false;
  for (const [tid, entry] of taskTabMap.entries()) {
    if (entry && entry.tabId === closedTabId) {
      taskTabMap.delete(tid);
      changed = true;
    }
  }
  if (changed) {
    void saveTaskTabMap();
  }
});

async function getConfig() {
  const data = await chrome.storage.local.get([
    "backendUrl",
    "extensionToken",
    "extensionId",
    "lastError",
    "lastStatus",
  ]);
  return {
    backendUrl: (data.backendUrl || DEFAULT_BACKEND_URL).replace(/\/+$/, ""),
    extensionToken: data.extensionToken || null,
    extensionId: data.extensionId || null,
    lastError: data.lastError || null,
    lastStatus: data.lastStatus || "disconnected",
  };
}

async function getActiveTabInfo() {
  let tabs = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  if (!tabs || tabs.length === 0) {
    tabs = await chrome.tabs.query({ active: true });
  }
  const tab = tabs && tabs[0] ? tabs[0] : null;
  if (!tab) return { tabId: null, url: null, title: null };
  return {
    tabId: tab.id ?? null,
    url: tab.url || null,
    title: tab.title || null,
  };
}

function isZOperatorTabUrl(url) {
  if (!url) return false;
  const low = url.toLowerCase();
  return (
    low.startsWith("http://localhost:5173") ||
    low.startsWith("http://127.0.0.1:5173") ||
    (low.includes("zoperator") && low.includes("vercel.app"))
  );
}

async function apiFetch(path, options = {}, token = null, timeoutMs = 12000) {
  const cfg = await getConfig();
  const headers = {
    "Content-Type": "application/json",
    ...(options.headers || {}),
  };
  if (token) {
    headers["X-Extension-Token"] = token;
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const resp = await fetch(`${cfg.backendUrl}${path}`, {
      ...options,
      headers,
      signal: controller.signal,
    });
    const text = await resp.text();
    let json = null;
    try {
      json = text ? JSON.parse(text) : null;
    } catch {
      json = null;
    }
    if (!resp.ok) {
      const detail = (json && (json.detail || json.message)) || `HTTP ${resp.status}`;
      const err = new Error(detail);
      err.status = resp.status;
      throw err;
    }
    return json;
  } finally {
    clearTimeout(timer);
  }
}

async function waitForTabComplete(tabId, timeoutMs = 18000) {
  const start = Date.now();
  const initialTab = await chrome.tabs.get(tabId);
  const initialStatus = initialTab ? initialTab.status : "unknown";
  const initialUrl = initialTab ? initialTab.url : "";
  let sawLoading = initialStatus === "loading";
  let lastTab = initialTab;
  while (Date.now() - start < timeoutMs) {
    const tab = await chrome.tabs.get(tabId);
    lastTab = tab;
    if (tab && tab.status === "loading") sawLoading = true;
    if (tab && tab.status === "complete") {
      return {
        tab,
        navRace: {
          initialStatus,
          initialUrl,
          sawLoading,
          resolvedStatus: tab.status,
          resolvedUrl: tab.url || "",
          resolvedOnFirstPollWithoutLoading: initialStatus === "complete" && !sawLoading,
          elapsedMs: Date.now() - start,
        },
      };
    }
    await new Promise((r) => setTimeout(r, 350));
  }
  lastTab = await chrome.tabs.get(tabId);
  return {
    tab: lastTab,
    navRace: {
      initialStatus,
      initialUrl,
      sawLoading,
      resolvedStatus: lastTab ? lastTab.status : "unknown",
      resolvedUrl: lastTab ? lastTab.url || "" : "",
      resolvedOnFirstPollWithoutLoading: false,
      timedOut: true,
      elapsedMs: Date.now() - start,
    },
  };
}

async function sendActionToTab(tabId, command) {
  try {
    return await chrome.tabs.sendMessage(tabId, {
      type: "ZOP_EXECUTE_ACTION",
      command,
    });
  } catch {
    await chrome.scripting.executeScript({
      target: { tabId },
      files: ["content.js"],
    });
    return await chrome.tabs.sendMessage(tabId, {
      type: "ZOP_EXECUTE_ACTION",
      command,
    });
  }
}

async function executeCommand(cmd) {
  const taskId = cmd.taskId || cmd.task_id || null;
  const pinnedTab = await getPinnedTab(taskId);
  let targetTabId = pinnedTab ? pinnedTab.id : null;
  let currentTabUrl = pinnedTab ? (pinnedTab.url || "") : "";

  if (cmd.action === "navigate") {
    const url = (cmd.target || "").trim();
    if (!/^https?:\/\//i.test(url)) {
      return {
        status: "failed",
        error_message: `Invalid navigation URL '${url}'. Only http/https URLs are allowed.`,
      };
    }

    if (pinnedTab) {
      await chrome.tabs.update(pinnedTab.id, { url, active: true });
      targetTabId = pinnedTab.id;
    } else {
      const tabInfo = await getActiveTabInfo();
      targetTabId = tabInfo.tabId;
      // Do not overwrite the user's open Z-Operator dashboard tab
      if (!targetTabId || isZOperatorTabUrl(tabInfo.url) || (tabInfo.url || "").startsWith("chrome")) {
        const created = await chrome.tabs.create({ url, active: true });
        targetTabId = created.id;
      } else {
        await chrome.tabs.update(targetTabId, { url, active: true });
      }
      await setPinnedTab(taskId, targetTabId);
    }

    console.info("[Z-Operator] Tab target:", {
      taskId,
      pinnedTabId: targetTabId,
      currentUrl: url,
      action: cmd.action,
      stepNumber: cmd.stepNumber,
    });

    const waitRes = await waitForTabComplete(targetTabId, 18000);
    const loaded = waitRes.tab;
    try {
      const check = await sendActionToTab(targetTabId, { action: "check_auth", target: "" });
      return {
        ...check,
        current_url: loaded.url || check.current_url || url,
        page_title: loaded.title || check.page_title || "",
        note: check.status === "completed" ? `Navigated to ${loaded.url || url}` : check.note,
      };
    } catch {
      return {
        status: "completed",
        current_url: loaded.url || url,
        page_title: loaded.title || "",
        note: `Navigated to ${loaded.url || url}`,
      };
    }
  }

  if (!targetTabId) {
    const tabInfo = await getActiveTabInfo();
    targetTabId = tabInfo.tabId;
    currentTabUrl = tabInfo.url || "";
    if (targetTabId && taskId) {
      await setPinnedTab(taskId, targetTabId);
    }
  }

  console.info("[Z-Operator] Tab target:", {
    taskId,
    pinnedTabId: targetTabId,
    currentUrl: currentTabUrl,
    action: cmd.action,
    stepNumber: cmd.stepNumber,
  });

  if (cmd.action === "wait") {
    const raw = String(cmd.value || cmd.target || "").trim().toLowerCase();
    let waitMs = 1500;
    const msMatch = raw.match(/^(\d+(?:\.\d+)?)\s*ms$/);
    const secMatch = raw.match(/^(\d+(?:\.\d+)?)\s*(?:s|sec|secs|second|seconds)?$/);
    if (msMatch) {
      waitMs = Math.round(parseFloat(msMatch[1]));
    } else if (secMatch) {
      const n = parseFloat(secMatch[1]);
      waitMs = n >= 100 ? Math.round(n) : Math.round(n * 1000);
    }
    // Strict bounded maximum wait of 15,000 ms
    waitMs = Math.max(250, Math.min(waitMs, 15000));

    if (!targetTabId) {
      await new Promise((r) => setTimeout(r, waitMs));
      return {
        status: "completed",
        note: `Waited ${waitMs}ms.`,
      };
    }

    // If target looks like an element/selector rather than a duration, poll for it up to waitMs
    const isNumericOnly = Boolean(msMatch || secMatch);
    if (!isNumericOnly && cmd.target) {
      const deadline = Date.now() + waitMs;
      let found = false;
      while (Date.now() < deadline) {
        try {
          const chk = await sendActionToTab(targetTabId, {
            action: "find_element",
            target: cmd.target,
          });
          if (chk && chk.status === "completed") {
            found = true;
            break;
          }
          if (chk && (chk.status === "login_required" || chk.status === "blocked")) {
            return chk;
          }
        } catch {
          // ignore transient tab transition errors while waiting
        }
        await new Promise((r) => setTimeout(r, 400));
      }
      const tab = await chrome.tabs.get(targetTabId);
      return {
        status: "completed",
        current_url: tab.url || "",
        page_title: tab.title || "",
        note: found
          ? `Element '${cmd.target}' appeared within ${waitMs}ms.`
          : `Waited ${waitMs}ms for '${cmd.target}'.`,
      };
    }

    await new Promise((r) => setTimeout(r, waitMs));
    const tab = await chrome.tabs.get(targetTabId);
    try {
      const post = await sendActionToTab(targetTabId, { action: "check_auth", target: "" });
      return {
        ...post,
        current_url: tab.url || post.current_url || "",
        page_title: tab.title || post.page_title || "",
        note: post.status === "completed" ? `Waited ${waitMs}ms.` : post.note,
      };
    } catch {
      return {
        status: "completed",
        current_url: tab.url || "",
        page_title: tab.title || "",
        note: `Waited ${waitMs}ms.`,
      };
    }
  }

  if (!targetTabId) {
    return {
      status: "failed",
      error_message: "No active Chrome tab found to execute action.",
    };
  }

  const tStart = Date.now();
  const res = await sendActionToTab(targetTabId, cmd);
  const actionMs = Date.now() - tStart;
  if (res && (res.status === "failed" || res.status === "blocked")) {
    try {
      const shotUrl = await chrome.tabs.captureVisibleTab(null, { format: "png" });
      res.diagnostics = { ...(res.diagnostics || {}), screenshotDataUrl: shotUrl, timingsMs: { actionMs } };
    } catch {
      res.diagnostics = { ...(res.diagnostics || {}), timingsMs: { actionMs } };
    }
    return res;
  }
  if (res && res.status === "completed" && ["click", "type", "submit"].includes(cmd.action)) {
    await new Promise((r) => setTimeout(r, 1200));
    const tab = await chrome.tabs.get(targetTabId);
    let navRace = null;
    if (tab && tab.status !== "complete") {
      const waitRes = await waitForTabComplete(targetTabId, 15000);
      navRace = waitRes.navRace;
    } else {
      navRace = {
        initialStatus: tab ? tab.status : "unknown",
        initialUrl: tab ? tab.url || "" : "",
        sawLoading: false,
        skippedWaitForTabComplete: true,
        elapsedMs: 1200,
      };
    }
    try {
      const post = await sendActionToTab(targetTabId, { action: "check_auth", target: "" });
      const out = {
        ...res,
        status: post.status === "completed" ? "completed" : post.status,
        login_reason: post.login_reason || res.login_reason,
        error_message: post.error_message || res.error_message,
        current_url: post.current_url || res.current_url,
        page_title: post.page_title || res.page_title,
      };
      if (out.status === "failed" || out.status === "blocked") {
        try {
          const shotUrl = await chrome.tabs.captureVisibleTab(null, { format: "png" });
          out.diagnostics = { ...(post.diagnostics || {}), screenshotDataUrl: shotUrl, navRace, timingsMs: { actionMs } };
        } catch {
          out.diagnostics = { ...(post.diagnostics || {}), navRace, timingsMs: { actionMs } };
        }
      }
      return out;
    } catch {
      return res;
    }
  }
  return res || { status: "failed", error_message: "Content script returned empty response." };
}

async function sendHeartbeat() {
  const cfg = await getConfig();
  if (!cfg.extensionToken) return;
  try {
    const tab = await getActiveTabInfo();
    await apiFetch(
      "/api/extension/heartbeat",
      {
        method: "POST",
        body: JSON.stringify({
          active_tab_url: tab.url,
          active_tab_title: tab.title,
        }),
      },
      cfg.extensionToken
    );
    await chrome.storage.local.set({ lastStatus: "connected", lastError: null });
  } catch (err) {
    if (err.status === 401) {
      await chrome.storage.local.set({
        extensionToken: null,
        extensionId: null,
        lastStatus: "disconnected",
        lastError: "Session expired — please pair again.",
      });
      stopCommandPolling();
    } else {
      await chrome.storage.local.set({
        lastStatus: "error",
        lastError: err.message || "Backend unreachable",
      });
    }
  }
}

async function pollOnce() {
  if (isPolling) return;
  const cfg = await getConfig();
  if (!cfg.extensionToken) return;

  isPolling = true;
  try {
    const next = await apiFetch("/api/extension/commands/next", { method: "GET" }, cfg.extensionToken);
    if (next && Array.isArray(next.finishedTaskIds)) {
      for (const finishedId of next.finishedTaskIds) {
        await clearPinnedTab(finishedId);
      }
    }
    if (next && next.hasCommand && next.command) {
      const cmd = next.command;
      console.info("[Z-Operator] Command received:", cmd.commandId, cmd.action, cmd.stepNumber, "task:", cmd.taskId);
      let result;
      try {
        result = await executeCommand(cmd);
      } catch (execErr) {
        result = {
          status: "failed",
          error_message: execErr instanceof Error ? execErr.message : String(execErr),
        };
      }
      if (result && (result.status === "failed" || result.status === "blocked") && cmd.taskId) {
        await clearPinnedTab(cmd.taskId);
      }
      console.info("[Z-Operator] Submitting result:", cmd.commandId, result.status);
      await apiFetch(
        `/api/extension/commands/${encodeURIComponent(cmd.commandId)}/result`,
        {
          method: "POST",
          body: JSON.stringify(result),
        },
        cfg.extensionToken
      );
      console.info("[Z-Operator] Result acknowledged:", cmd.commandId);
      // Immediately check for the next queued step
      setTimeout(() => {
        void pollOnce();
      }, 150);
    }
  } catch (err) {
    if (err.status === 401) {
      await chrome.storage.local.set({
        extensionToken: null,
        extensionId: null,
        lastStatus: "disconnected",
        lastError: "Session expired — please pair again.",
      });
      stopCommandPolling();
    }
  } finally {
    isPolling = false;
  }
}

function startCommandPolling() {
  if (pollTimerId === null) {
    pollTimerId = setInterval(() => {
      void pollOnce();
    }, 1000);
  }
  chrome.alarms.create(HEARTBEAT_ALARM, { periodInMinutes: 0.5 });
}

function stopCommandPolling() {
  if (pollTimerId !== null) {
    clearInterval(pollTimerId);
    pollTimerId = null;
  }
  chrome.alarms.clear(HEARTBEAT_ALARM);
}

async function resumeIfPaired() {
  const cfg = await getConfig();
  if (cfg.extensionToken) {
    startCommandPolling();
    void pollOnce();
  }
}

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === HEARTBEAT_ALARM) {
    void resumeIfPaired();
    void sendHeartbeat();
  }
});

chrome.runtime.onStartup.addListener(() => {
  void resumeIfPaired();
  void sendHeartbeat();
});

chrome.runtime.onInstalled.addListener(() => {
  void resumeIfPaired();
});

// Resume polling whenever the MV3 service worker wakes up
void resumeIfPaired();

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  (async () => {
    if (msg.type === "ZOP_SAVE_BACKEND_URL") {
      const normalized = normalizeBackendUrl(msg.backendUrl);
      const prev = await getConfig();
      const changed = prev.backendUrl !== normalized;
      if (changed && prev.extensionToken) {
        stopCommandPolling();
        await chrome.storage.local.set({
          backendUrl: normalized,
          extensionId: null,
          extensionToken: null,
          lastStatus: "disconnected",
          lastError: null,
        });
      } else {
        await chrome.storage.local.set({
          backendUrl: normalized,
          lastError: null,
        });
      }
      let backendReachable = false;
      let healthError = null;
      try {
        await apiFetch("/api/health", { method: "GET" }, null, 8000);
        backendReachable = true;
      } catch (healthErr) {
        healthError = healthErr instanceof Error ? healthErr.message : String(healthErr);
      }
      const updated = await getConfig();
      sendResponse({
        ok: true,
        config: updated,
        backendReachable,
        healthError,
      });
      return;
    }

    if (msg.type === "ZOP_PAIR") {
      if (msg.backendUrl) {
        const normalized = normalizeBackendUrl(msg.backendUrl);
        await chrome.storage.local.set({ backendUrl: normalized });
      }
      const tab = await getActiveTabInfo();
      const data = await apiFetch("/api/extension/pair/complete", {
        method: "POST",
        body: JSON.stringify({
          pairing_code: msg.pairingCode,
          extension_version: chrome.runtime.getManifest().version,
          browser_name: "Chrome",
          active_tab_url: tab.url,
          active_tab_title: tab.title,
        }),
      });
      await chrome.storage.local.set({
        extensionId: data.extensionId,
        extensionToken: data.extensionToken,
        lastStatus: "connected",
        lastError: null,
      });
      startCommandPolling();
      void sendHeartbeat();
      void pollOnce();
      sendResponse({ ok: true, data });
      return;
    }

    if (msg.type === "ZOP_DISCONNECT") {
      const cfg = await getConfig();
      if (cfg.extensionToken) {
        try {
          await apiFetch("/api/extension/disconnect", { method: "POST" }, cfg.extensionToken);
        } catch {
          // ignore network errors on disconnect
        }
      }
      stopCommandPolling();
      await chrome.storage.local.set({
        extensionId: null,
        extensionToken: null,
        lastStatus: "disconnected",
        lastError: null,
      });
      sendResponse({ ok: true });
      return;
    }

    if (msg.type === "ZOP_STATUS") {
      const cfg = await getConfig();
      const tab = await getActiveTabInfo();
      if (cfg.extensionToken) {
        startCommandPolling();
        await sendHeartbeat();
        void pollOnce();
      }
      const updated = await getConfig();
      sendResponse({ ok: true, config: updated, tab });
      return;
    }
  })().catch(async (err) => {
    await chrome.storage.local.set({ lastError: err.message || String(err) });
    sendResponse({ ok: false, error: err.message || String(err) });
  });
  return true;
});
