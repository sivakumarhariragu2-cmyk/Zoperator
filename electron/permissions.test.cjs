'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const {
  isAllowedInAppUrl,
  isMicrophonePermission,
  evaluatePermission,
} = require('./permissions.cjs');

test('allows microphone permission for production Z-Operator Vercel origin', () => {
  assert.equal(
    evaluatePermission({
      originUrl: 'https://zoperator.vercel.app/',
      permission: 'media',
      details: { mediaTypes: ['audio'] },
    }),
    true
  );
  assert.equal(
    evaluatePermission({
      originUrl: 'https://zoperator.vercel.app',
      permission: 'media',
      details: { mediaType: 'audio' },
    }),
    true
  );
});

test('allows microphone permission for preview Vercel and localhost origins', () => {
  assert.equal(
    evaluatePermission({
      originUrl: 'https://zoperator-6h19i5ob9-hariharans-projects-e1441220.vercel.app/',
      permission: 'media',
      details: { mediaTypes: ['audio'] },
    }),
    true
  );
  assert.equal(
    evaluatePermission({
      originUrl: 'http://localhost:5173/',
      permission: 'audioCapture',
      details: {},
    }),
    true
  );
});

test('denies microphone permission for untrusted websites', () => {
  assert.equal(
    evaluatePermission({
      originUrl: 'https://evil.example.com/',
      permission: 'media',
      details: { mediaTypes: ['audio'] },
    }),
    false
  );
  assert.equal(
    evaluatePermission({
      originUrl: 'file:///C:/temp/test.html',
      permission: 'media',
      details: { mediaTypes: ['audio'] },
    }),
    false
  );
  assert.equal(
    evaluatePermission({
      originUrl: '',
      permission: 'media',
      details: { mediaTypes: ['audio'] },
    }),
    false
  );
});

test('denies camera/video and non-microphone permissions even on trusted origin', () => {
  assert.equal(
    evaluatePermission({
      originUrl: 'https://zoperator.vercel.app/',
      permission: 'media',
      details: { mediaTypes: ['video'] },
    }),
    false
  );
  assert.equal(
    evaluatePermission({
      originUrl: 'https://zoperator.vercel.app/',
      permission: 'media',
      details: { mediaTypes: ['audio', 'video'] },
    }),
    false
  );
  assert.equal(
    evaluatePermission({
      originUrl: 'https://zoperator.vercel.app/',
      permission: 'media',
      details: { mediaType: 'video' },
    }),
    false
  );
  assert.equal(
    evaluatePermission({
      originUrl: 'https://zoperator.vercel.app/',
      permission: 'geolocation',
      details: {},
    }),
    false
  );
  assert.equal(
    evaluatePermission({
      originUrl: 'https://zoperator.vercel.app/',
      permission: 'notifications',
      details: {},
    }),
    false
  );
});

test('isAllowedInAppUrl and isMicrophonePermission handle malformed inputs safely', () => {
  assert.equal(isAllowedInAppUrl(null), false);
  assert.equal(isAllowedInAppUrl('not-a-url'), false);
  assert.equal(isMicrophonePermission('unknown', null), false);
});
