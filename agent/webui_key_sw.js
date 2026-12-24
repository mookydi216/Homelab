// Homelab USB key - service worker (2026-11-22). Registered by /ui/key with scope /ui/ while a T-Dongle is
// plugged in and unlocked. It serves the Homelab web app's pages from the dongle's SD card and sends every
// /ui/api call to the server sealed by the dongle (POST /x), so nothing readable crosses the computer's network
// and nothing is kept on the computer (every answer is no-store; the page unregisters this worker on exit).
// When no dongle session is on, it does nothing and the normal web UI works as usual.
'use strict';

let on = false;
let pageId = '';
const PAGES = new Set(['app', 'account', 'media', 'reader', 'chat', 'camera', 'notes', 'sandbox', 'extras',
  'filetools', 'retro', 'setup', 'screen']);
const TYPES = { html: 'text/html; charset=utf-8', js: 'text/javascript; charset=utf-8', mjs: 'text/javascript; charset=utf-8',
  css: 'text/css; charset=utf-8', wasm: 'application/wasm', json: 'application/json', map: 'application/json',
  svg: 'image/svg+xml', png: 'image/png', ico: 'image/x-icon', woff: 'font/woff', woff2: 'font/woff2' };

self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));
self.addEventListener('message', (e) => {
  const d = e.data || {};
  if (d.t === 'on') { on = true; pageId = e.source && e.source.id; }
  if (d.t === 'off') { on = false; pageId = ''; }
});

// ask the /ui/key page (which holds the USB port) to do something with the dongle
async function ask(msg) {
  const page = pageId && await self.clients.get(pageId);
  if (!page) throw new Error('The USB key page is closed');
  return new Promise((resolve, reject) => {
    const ch = new MessageChannel();
    const timer = setTimeout(() => reject(new Error('The dongle did not answer')), 120000);
    ch.port1.onmessage = (ev) => { clearTimeout(timer); ev.data && ev.data.error ? reject(new Error(ev.data.error)) : resolve(ev.data.data); };
    page.postMessage(msg, [ch.port2]);
  });
}

const plain = (status, text, ctype) => new Response(text, { status, headers: { 'content-type': ctype || 'text/plain; charset=utf-8', 'cache-control': 'no-store' } });

async function file(name) {
  try {
    const buf = await ask({ t: 'file', path: name });
    const ext = name.split('.').pop().toLowerCase();
    return new Response(buf, { status: 200, headers: { 'content-type': TYPES[ext] || 'application/octet-stream', 'cache-control': 'no-store' } });
  } catch (e) {
    return null;
  }
}

async function api(method, path, body) {
  const sealed = new Uint8Array(await ask({ t: 'seal', m: method, p: path, body }));
  const nonce = sealed.slice(0, 12);
  const r = await fetch('/x', { method: 'POST', body: sealed.slice(12), cache: 'no-store',
    headers: { 'content-type': 'application/octet-stream' } });
  if (r.headers.get('content-type') && r.headers.get('content-type').startsWith('application/json') && !r.ok) {
    return plain(r.status, await r.text(), 'application/json');   // the gate's own refusal (e.g. clock, rejected)
  }
  const blob = new Uint8Array(await r.arrayBuffer());
  const opened = new Uint8Array(await ask({ t: 'open', nonce, blob }));
  const nl = opened.indexOf(10);
  const meta = JSON.parse(new TextDecoder().decode(opened.slice(0, nl)));
  const status = Number(meta.s) || 500;
  const noBody = [101, 204, 205, 304].includes(status);
  return new Response(noBody ? null : opened.slice(nl + 1), { status, headers: { 'content-type': meta.ct || 'application/json', 'cache-control': 'no-store' } });
}

async function route(req, url) {
  const p = url.pathname;
  if (p === '/' || p === '/ui' || p === '/ui/' || p === '/ui/app') return (await file('app.html')) || plain(404, 'The app is not on the dongle yet - set it up again from the Homelab app.');
  if (p.startsWith('/ui/api/')) {
    const body = ['GET', 'HEAD'].includes(req.method) ? new Uint8Array(0) : new Uint8Array(await req.arrayBuffer());
    return api(req.method, '/v1/' + p.slice('/ui/api/'.length) + url.search, body);
  }
  if (p === '/ui/caps') return api('GET', '/v1/dongle/usbkey/caps', new Uint8Array(0));
  if (p === '/ui/logout') { try { await ask({ t: 'lock' }); } catch (_) {} return plain(200, '{}', 'application/json'); }
  if (p.startsWith('/ui/lib/')) return (await file('lib/' + p.slice(8))) || fetch(req);
  const page = p.startsWith('/ui/') ? p.slice(4) : '';
  if (PAGES.has(page)) return (await file(page + '.html')) || plain(404, 'This page is not on the dongle.');
  return fetch(req);   // /ui/m/ (one-time media links), /ui/cc/, /ui/key itself, /x, anything else
}

self.addEventListener('fetch', (e) => {
  if (!on) return;
  const url = new URL(e.request.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith('/ui/key') || url.pathname === '/x') return;
  if (e.clientId && e.clientId === pageId) return;   // the key page itself talks to the network directly
  e.respondWith(route(e.request, url).catch((err) => plain(502, JSON.stringify({ detail: String(err.message || err) }), 'application/json')));
});
