// ESLint for the Weespas frontend. `npm run lint` has always named ESLint (and these plugins are in
// devDependencies), but no configuration was ever committed, so the command could not run at all.
// This is the standard Vite React + TypeScript configuration for exactly the installed plugin
// versions. The code carries findings from before lint ran: CI holds them to a ratchet (no file may
// gain a finding of any rule — ci/test-frontend.sh, ci/baselines/eslint-weespas-frontend.json)
// rather than rewriting working code wholesale.
module.exports = {
  root: true,
  env: { browser: true, es2020: true },
  extends: [
    'eslint:recommended',
    'plugin:@typescript-eslint/recommended',
    'plugin:react-hooks/recommended',
  ],
  ignorePatterns: ['dist'],
  parser: '@typescript-eslint/parser',
  plugins: ['react-refresh'],
  rules: {
    'react-refresh/only-export-components': 'warn',
  },
};
