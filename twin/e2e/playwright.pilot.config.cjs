// Playwright configuration of the M6 PILOT browser check: the 3D view against a bounded REAL M4-derived tile output
// and the real terrain tiles, served by the same throwaway stack:
//
//   python -m PE.twin.e2e.stack --config playwright.pilot.config.cjs --tiles3d-root <PILOT_OUTPUT> --terrain-root <TERRAIN>
//
// It is not part of CI (CI has no M4 inventory): tests are named *.pilot.cjs and the CI configuration does not
// match them. Its measurements are DEV-machine, software-rendered, exploratory — never acceptance evidence (05 §1.2).
const base = require('./playwright.config.cjs');

module.exports = { ...base, testMatch: /.*\.pilot\.cjs$/, timeout: 900_000,
                   projects: [{ name: 'lc-viewport', use: { ...base.projects[0].use, viewport: { width: 1366, height: 768 }, deviceScaleFactor: 1 } }] };
