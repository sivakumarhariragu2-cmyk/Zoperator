const DEFAULT_BACKEND_URL = "https://zoperator-backend.onrender.com";

const statusBadge = document.getElementById("status-badge");
const backendUrlInput = document.getElementById("backend-url");
const saveUrlBtn = document.getElementById("save-url-btn");
const backendHealthEl = document.getElementById("backend-health");
const tabTitleEl = document.getElementById("tab-title");
const tabUrlEl = document.getElementById("tab-url");
const pairSection = document.getElementById("pair-section");
const connectedSection = document.getElementById("connected-section");
const pairingCodeInput = document.getElementById("pairing-code");
const pairBtn = document.getElementById("pair-btn");
const disconnectBtn = document.getElementById("disconnect-btn");
const extIdEl = document.getElementById("ext-id");
const errorBox = document.getElementById("error-box");

function renderState(res) {
  if (!res || !res.ok) {
    errorBox.textContent = (res && res.error) || "Extension communication failed.";
    errorBox.classList.remove("hidden");
    return;
  }

  const { config, tab } = res;
  backendUrlInput.value = config.backendUrl || DEFAULT_BACKEND_URL;
  tabTitleEl.textContent = (tab && tab.title) || "No active tab";
  tabUrlEl.textContent = (tab && tab.url) || "—";

  const isConnected = Boolean(config.extensionToken && config.lastStatus === "connected");
  if (isConnected) {
    statusBadge.textContent = "Connected";
    statusBadge.className = "badge badge-on";
    pairSection.classList.add("hidden");
    connectedSection.classList.remove("hidden");
    extIdEl.textContent = config.extensionId || "paired";
  } else {
    statusBadge.textContent = config.lastStatus === "error" ? "Error" : "Disconnected";
    statusBadge.className = "badge badge-off";
    pairSection.classList.remove("hidden");
    connectedSection.classList.add("hidden");
  }

  if (config.lastError) {
    errorBox.textContent = config.lastError;
    errorBox.classList.remove("hidden");
  } else {
    errorBox.classList.add("hidden");
  }
}

function refresh() {
  chrome.runtime.sendMessage({ type: "ZOP_STATUS" }, renderState);
}

saveUrlBtn.addEventListener("click", () => {
  const rawUrl = (backendUrlInput.value || "").trim();
  let parsed;
  try {
    parsed = new URL(rawUrl);
  } catch {
    errorBox.textContent = "Enter a valid http:// or https:// Backend URL.";
    errorBox.classList.remove("hidden");
    return;
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    errorBox.textContent = "Backend URL must start with http:// or https://.";
    errorBox.classList.remove("hidden");
    return;
  }

  saveUrlBtn.disabled = true;
  backendHealthEl.textContent = "Saving & checking backend...";
  chrome.runtime.sendMessage(
    {
      type: "ZOP_SAVE_BACKEND_URL",
      backendUrl: rawUrl,
    },
    (res) => {
      saveUrlBtn.disabled = false;
      if (!res || !res.ok) {
        backendHealthEl.textContent = "";
        errorBox.textContent = (res && res.error) || "Failed to save Backend URL.";
        errorBox.classList.remove("hidden");
        return;
      }
      errorBox.classList.add("hidden");
      backendUrlInput.value = res.config.backendUrl;
      backendHealthEl.textContent = res.backendReachable
        ? "Saved · Backend online"
        : `Saved · Backend unreachable (${res.healthError || "offline"})`;
      refresh();
    }
  );
});

pairBtn.addEventListener("click", () => {
  const code = (pairingCodeInput.value || "").trim().toUpperCase();
  if (!code) {
    errorBox.textContent = "Enter the 6-character pairing code from Z-Operator.";
    errorBox.classList.remove("hidden");
    return;
  }
  pairBtn.disabled = true;
  chrome.runtime.sendMessage(
    {
      type: "ZOP_PAIR",
      backendUrl: backendUrlInput.value,
      pairingCode: code,
    },
    (res) => {
      pairBtn.disabled = false;
      if (!res || !res.ok) {
        errorBox.textContent = (res && res.error) || "Pairing failed.";
        errorBox.classList.remove("hidden");
        return;
      }
      pairingCodeInput.value = "";
      refresh();
    }
  );
});

disconnectBtn.addEventListener("click", () => {
  chrome.runtime.sendMessage({ type: "ZOP_DISCONNECT" }, () => {
    refresh();
  });
});

document.addEventListener("DOMContentLoaded", refresh);
