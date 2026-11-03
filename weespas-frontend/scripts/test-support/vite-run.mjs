// Test support for scripts/image-csp.test.mjs: run this repository's REAL vite.config.ts in a
// child process with an isolated environment directory, so a test neither reads a developer's
// own .env files nor inherits the test runner's NODE_ENV.
//
//   node vite-run.mjs build     <configFile> <envDir> <outDir>
//       `vite build` (JS API). Exit 0 and an artifact in <outDir>, or exit 1 and the reason
//       on stderr.
//   node vite-run.mjs dev-index <configFile> <envDir> <cacheDir>
//       Start the dev server on a random loopback port, request "/", print
//       {"header": <Content-Security-Policy header>, "html": <the page>} and stop.
import process from 'node:process';
import { build, createServer } from 'vite';

const [mode, configFile, envDir, dir] = process.argv.slice(2);

try {
  if (mode === 'build') {
    await build({ configFile, envDir, logLevel: 'silent', build: { outDir: dir, emptyOutDir: true } });
  } else if (mode === 'dev-index') {
    const server = await createServer({
      configFile,
      envDir,
      cacheDir: dir, // keep the dev server's cache out of node_modules/.vite
      logLevel: 'silent',
      server: { host: '127.0.0.1', port: 0, strictPort: false, open: false },
      optimizeDeps: { noDiscovery: true, include: [] },
    });
    try {
      await server.listen();
      const { port } = server.httpServer.address();
      const response = await fetch(`http://127.0.0.1:${port}/`);
      const html = await response.text();
      process.stdout.write(JSON.stringify({ header: response.headers.get('content-security-policy'), html }));
    } finally {
      await server.close();
    }
  } else {
    throw new Error(`unknown mode: ${mode}`);
  }
} catch (error) {
  process.stderr.write(`${error?.name ?? 'Error'}: ${error?.message ?? error}\n`);
  process.exitCode = 1;
}
