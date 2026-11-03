// Two throwaway image servers for image-privacy.e2e.cjs, on the private ports chosen by
// run-auth-e2e.sh. Both bind to 127.0.0.1 only and live for one spec run.
//
//   MEDIA      an APPROVED media origin: the frontend under test was built with
//              VITE_MEDIA_ORIGINS=<this origin>, so the page-side check trusts it and the
//              img-src policy lists it.
//                GET /ok/<name>         → a real 1×1 PNG
//                GET /redirect/<name>   → 302 to UNTRUSTED/landed/<name>
//   UNTRUSTED  an image host nobody approved. It answers every request with the same PNG and
//              RECORDS it. "Did a viewer's browser contact a host the listing chose?" is
//              answered here, on the receiving side — not inferred from the page.
const http = require('http');

// A real 1×1 PNG, so "the image loaded" can be asserted (naturalWidth === 1).
const PIXEL_PNG = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==',
  'base64',
);

function listen(server, url) {
  return new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(Number(url.port), url.hostname, resolve);
  });
}

function close(server) {
  return new Promise((resolve) => {
    server.closeAllConnections?.();
    server.close(() => resolve());
  });
}

function sendPng(res) {
  res.writeHead(200, {
    'content-type': 'image/png',
    'content-length': PIXEL_PNG.length,
    'cache-control': 'no-store',
    'access-control-allow-origin': '*',
  });
  res.end(PIXEL_PNG);
}

/** Start both servers. `hits` arrays hold `{ path, referer }` for every request received. */
async function startMediaServers() {
  for (const name of ['E2E_MEDIA_URL', 'E2E_UNTRUSTED_URL']) {
    if (!process.env[name]) throw new Error(`${name} is not set — run these tests through run-auth-e2e.sh`);
  }
  const mediaUrl = new URL(process.env.E2E_MEDIA_URL);
  const untrustedUrl = new URL(process.env.E2E_UNTRUSTED_URL);
  const media = { origin: mediaUrl.origin, hits: [] };
  const untrusted = { origin: untrustedUrl.origin, hits: [] };

  const untrustedServer = http.createServer((req, res) => {
    untrusted.hits.push({ path: req.url, referer: req.headers.referer });
    sendPng(res);
  });

  const mediaServer = http.createServer((req, res) => {
    media.hits.push({ path: req.url, referer: req.headers.referer });
    const { pathname } = new URL(req.url, mediaUrl);
    if (pathname.startsWith('/redirect/')) {
      res.writeHead(302, {
        location: `${untrusted.origin}/landed/${pathname.slice('/redirect/'.length)}`,
        'cache-control': 'no-store',
      });
      res.end();
    } else if (pathname.startsWith('/ok/')) {
      sendPng(res);
    } else {
      res.writeHead(404, { 'cache-control': 'no-store' });
      res.end();
    }
  });

  await listen(untrustedServer, untrustedUrl);
  await listen(mediaServer, mediaUrl);

  return {
    media,
    untrusted,
    /** Paths the untrusted server has received (optionally only those containing `needle`). */
    untrustedPaths: (needle = '') => untrusted.hits.map((hit) => hit.path).filter((p) => p.includes(needle)),
    mediaPaths: (needle = '') => media.hits.map((hit) => hit.path).filter((p) => p.includes(needle)),
    reset() {
      media.hits.length = 0;
      untrusted.hits.length = 0;
    },
    async close() {
      await Promise.all([close(mediaServer), close(untrustedServer)]);
    },
  };
}

module.exports = { PIXEL_PNG, startMediaServers };
