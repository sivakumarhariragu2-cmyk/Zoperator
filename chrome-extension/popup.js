const statusBadge = document.getElementById("status-badge");
const backendUrlInput = document.getElementById("backend-url");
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
  backendUrlInput.value = config.backendUrl || "http://127.0.0.1:8000";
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
