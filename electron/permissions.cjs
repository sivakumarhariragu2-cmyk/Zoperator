'use strict';

const ALLOWED_APP_HOSTS = new Set([
  'zoperator.vercel.app',
  'localhost',
  '127.0.0.1',
]);

const MICROPHONE_PERMISSIONS = new Set([
  'media',
  'microphone',
  'audioCapture',
]);

/**
 * Return true only for trusted Z-Operator frontend origins.
 */
function isAllowedInAppUrl(rawUrl) {
  if (!rawUrl || typeof rawUrl !== 'string') {
    return false;
  }
  try {
    const parsed = new URL(rawUrl);
    if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') {
      return false;
    }
    if (ALLOWED_APP_HOSTS.has(parsed.hostname)) {
      return true;
    }
    if (
      parsed.hostname.endsWith('-hariharans-projects-e1441220.vercel.app') &&
      parsed.hostname.startsWith('zoperator')
    ) {
      return true;
    }
    return false;
  } catch {
    return false;
  }
}

/**
 * Return true only when the Electron permission request/check is for microphone/audio.
 * Camera/video and all other sensitive permissions are denied.
 */
function isMicrophonePermission(permission, details) {
  if (!MICROPHONE_PERMISSIONS.has(permission)) {
    return false;
  }
  if (permission === 'media') {
    if (details && Array.isArray(details.mediaTypes) && details.mediaTypes.length > 0) {
      return details.mediaTypes.every((type) => type === 'audio');
    }
    if (details && typeof details.mediaType === 'string') {
      return details.mediaType === 'audio';
    }
  }
  return true;
}

/**
 * Evaluate whether a permission request or check should be granted.
 * Fails closed on any invalid input or untrusted origin.
 */
function evaluatePermission({ originUrl, permission, details }) {
  try {
    if (!isAllowedInAppUrl(originUrl)) {
      return false;
    }
    return isMicrophonePermission(permission, details);
  } catch {
    return false;
  }
}

module.exports = {
  ALLOWED_APP_HOSTS,
  MICROPHONE_PERMISSIONS,
  isAllowedInAppUrl,
  isMicrophonePermission,
  evaluatePermission,
};
