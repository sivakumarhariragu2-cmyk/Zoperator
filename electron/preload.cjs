const { contextBridge } = require('electron');

const PROD_BACKEND_URL = 'https://zoperator-backend.onrender.com';
const PROD_WS_URL = PROD_BACKEND_URL.replace(/^http/i, 'ws');

contextBridge.exposeInMainWorld('zoperatorDesktop', Object.freeze({
  appName: 'Z-Operator',
  isDesktop: true,
  platform: process.platform,
  apiBaseUrl: PROD_BACKEND_URL,
  wsBaseUrl: PROD_WS_URL,
  versions: Object.freeze({
    electron: process.versions.electron,
    chrome: process.versions.chrome,
  }),
}));
