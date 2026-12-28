const DEFAULT_BACKEND_URL = "http://127.0.0.1:8000";
const HEARTBEAT_ALARM = "zoperator-heartbeat";

let pollTimerId = null;
let isPolling = false;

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
  while (Date.now() - start < timeoutMs) {
    const tab = await chrome.tabs.get(tabId);
    if (tab && tab.status === "complete") return tab;
    await new Promise((r) => setTimeout(r, 350));
  }
  return await chrome.tabs.get(tabId);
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
  const tabInfo = await getActiveTabInfo();
  let targetTabId = tabInfo.tabId;

  if (cmd.action === "navigate") {
    const url = (cmd.target || "").trim();
    if (!/^https?:\/\//i.test(url)) {
      return {
        status: "failed",
        error_message: `Invalid navigation URL '${url}'. Only http/https URLs are allowed.`,
      };
    }

    // Do not overwrite the user's open Z-Operator dashboard tab
    if (!targetTabId || isZOperatorTabUrl(tabInfo.url) || (tabInfo.url || "").startsWith("chrome")) {
      const created = await chrome.tabs.create({ url, active: true });
      targetTabId = created.id;
    } else {
      await chrome.tabs.update(targetTabId, { url, active: true });
    }

    const loaded = await waitForTabComplete(targetTabId, 18000);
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

  const res = await sendActionToTab(targetTabId, cmd);
  if (res && res.status === "completed" && ["click", "type", "submit"].includes(cmd.action)) {
    await new Promise((r) => setTimeout(r, 1200));
    const tab = await chrome.tabs.get(targetTabId);
    if (tab && tab.status !== "complete") {
      await waitForTabComplete(targetTabId, 15000);
    }
    try {
      const post = await sendActionToTab(targetTabId, { action: "check_auth", target: "" });
      return {
        ...res,
        status: post.status === "completed" ? "completed" : post.status,
        login_reason: post.login_reason || res.login_reason,
        error_message: post.error_message || res.error_message,
        current_url: post.current_url || res.current_url,
        page_title: post.page_title || res.page_title,
      };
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
    if (next && next.hasCommand && next.command) {
      const cmd = next.command;
      console.info("[Z-Operator] Command received:", cmd.commandId, cmd.action, cmd.stepNumber);
      let result;
      try {
        result = await executeCommand(cmd);
      } catch (execErr) {
        result = {
          status: "failed",
          error_message: execErr instanceof Error ? execErr.message : String(execErr),
        };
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
    if (msg.type === "ZOP_PAIR") {
      if (msg.backendUrl) {
        await chrome.storage.local.set({
          backendUrl: String(msg.backendUrl).trim().replace(/\/+$/, ""),
        });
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
