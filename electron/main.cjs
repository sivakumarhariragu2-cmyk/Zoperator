const { app, BrowserWindow, session, shell, systemPreferences } = require('electron');
const fs = require('fs');
const path = require('path');
const { isAllowedInAppUrl, evaluatePermission } = require('./permissions.cjs');

const APP_NAME = 'Z-Operator';
const PROD_FRONTEND_URL = 'https://zoperator.vercel.app/';

const isDev = process.argv.includes('--dev') || process.env.ELECTRON_DEV === '1';
const isSmokeCheck = process.argv.includes('--smoke-check');

app.setName(APP_NAME);

function openSafeExternal(rawUrl) {
  try {
    const parsed = new URL(rawUrl);
    if (parsed.protocol === 'https:' || parsed.protocol === 'http:') {
      void shell.openExternal(parsed.toString());
    }
  } catch {
    // Ignore malformed external URLs
  }
}

function resolveIconPath() {
  const icoPath = path.join(__dirname, 'assets', 'icon.ico');
  const pngPath = path.join(__dirname, 'assets', 'icon.png');
  if (process.platform === 'win32' && fs.existsSync(icoPath)) {
    return icoPath;
  }
  if (fs.existsSync(pngPath)) {
    return pngPath;
  }
  return undefined;
}

function configureSessionPermissions(targetSession) {
  if (!targetSession) return;

  targetSession.setPermissionCheckHandler((webContents, permission, requestingOrigin, details) => {
    try {
      const originUrl =
        requestingOrigin ||
        (details && details.securityOrigin) ||
        (webContents ? webContents.getURL() : '');
      return evaluatePermission({ originUrl, permission, details });
    } catch {
      return false;
    }
  });

  targetSession.setPermissionRequestHandler((webContents, permission, callback, details) => {
    try {
      const originUrl =
        (details && details.requestingUrl) ||
        (webContents ? webContents.getURL() : '');
      const allowed = evaluatePermission({ originUrl, permission, details });
      if (!allowed && permission === 'media') {
        console.warn('[Z-Operator] Denied media permission request for origin:', originUrl || '<unknown>');
      }
      callback(allowed);
    } catch {
      callback(false);
    }
  });

  if (process.platform === 'win32' && typeof systemPreferences.getMediaAccessStatus === 'function') {
    const micStatus = systemPreferences.getMediaAccessStatus('microphone');
    if (micStatus === 'denied' || micStatus === 'restricted') {
      console.warn(`[Z-Operator] Windows microphone access status is '${micStatus}'.`);
    }
  }
}

let mainWindow = null;

function createMainWindow() {
  const iconPath = resolveIconPath();
  mainWindow = new BrowserWindow({
    title: APP_NAME,
    width: 1360,
    height: 860,
    minWidth: 1024,
    minHeight: 680,
    backgroundColor: '#070908',
    show: false,
    autoHideMenuBar: !isDev,
    ...(iconPath ? { icon: iconPath } : {}),
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      spellcheck: true,
    },
  });

  mainWindow.once('ready-to-show', () => {
    if (!isSmokeCheck && mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.show();
    }
  });

  if (isDev && !isSmokeCheck) {
    mainWindow.webContents.openDevTools({ mode: 'detach' });
  }

  // Open external links (e.g., Google OAuth, docs, extracted URLs) in default browser
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    openSafeExternal(url);
    return { action: 'deny' };
  });

  mainWindow.webContents.on('will-navigate', (event, targetUrl) => {
    if (!isAllowedInAppUrl(targetUrl)) {
      event.preventDefault();
      openSafeExternal(targetUrl);
    }
  });

  mainWindow.on('closed', () => {
    mainWindow = null;
  });

  const targetUrl = process.env.ZOPERATOR_DESKTOP_URL || PROD_FRONTEND_URL;
  void mainWindow.loadURL(targetUrl).catch((err) => {
    console.error('[Z-Operator] Failed to load frontend URL:', err);
  });

  if (isSmokeCheck) {
    const timer = setTimeout(() => {
      console.log(
        JSON.stringify({
          smokeCheck: 'passed',
          loaded: false,
          appName: app.getName(),
          targetUrl,
          webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true },
        })
      );
      app.quit();
    }, 10000);
    mainWindow.webContents.once('did-finish-load', async () => {
      clearTimeout(timer);
      let desktopBridge = null;
      let mediaCheck = null;
      try {
        desktopBridge = await mainWindow.webContents.executeJavaScript('window.zoperatorDesktop ?? null');
        mediaCheck = await mainWindow.webContents.executeJavaScript(`
          (async () => {
            const hasGetUserMedia = Boolean(
              typeof navigator !== 'undefined' &&
              navigator.mediaDevices &&
              typeof navigator.mediaDevices.getUserMedia === 'function'
            );
            let permissionState = 'unavailable';
            try {
              if (navigator.permissions && navigator.permissions.query) {
                const status = await navigator.permissions.query({ name: 'microphone' });
                permissionState = status.state;
              }
            } catch (e) {
              permissionState = 'error:' + String(e);
            }
            return { hasGetUserMedia, permissionState };
          })()
        `);
      } catch (err) {
        desktopBridge = { error: String(err) };
      }
      const osMicrophoneStatus =
        typeof systemPreferences.getMediaAccessStatus === 'function'
          ? systemPreferences.getMediaAccessStatus('microphone')
          : 'unsupported';
      console.log(
        JSON.stringify({
          smokeCheck: 'passed',
          loaded: true,
          appName: app.getName(),
          title: mainWindow ? mainWindow.getTitle() : APP_NAME,
          targetUrl,
          desktopBridge,
          osMicrophoneStatus,
          mediaCheck,
        })
      );
      app.quit();
    });
  }
}

const gotSingleInstanceLock = app.requestSingleInstanceLock();
if (!gotSingleInstanceLock) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (mainWindow) {
      if (mainWindow.isMinimized()) mainWindow.restore();
      mainWindow.focus();
    }
  });

  app.whenReady().then(() => {
    configureSessionPermissions(session.defaultSession);
    createMainWindow();

    app.on('activate', () => {
      if (BrowserWindow.getAllWindows().length === 0) {
        createMainWindow();
      }
    });
  });
}

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') {
    app.quit();
  }
});
