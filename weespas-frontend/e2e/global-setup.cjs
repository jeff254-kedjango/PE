// Creates the one administrator the scenarios need — through the REAL procedure:
// sign up + verify like anyone else, then the operator-run bootstrap script. No account is
// inserted with a role, and there is no default password.
const fs = require('fs');
const path = require('path');
const { newPerson, signUpViaApi, runPython, ADMIN_FILE } = require('./helpers.cjs');

module.exports = async () => {
  fs.mkdirSync(path.dirname(ADMIN_FILE), { recursive: true });
  const admin = await signUpViaApi(newPerson('admin'));

  const result = runPython([
    '-m', 'PE.weespas.scripts.bootstrap_admin',
    '--email', admin.email, '--phone-last4', admin.phone.slice(-4), '--yes',
  ]);
  if (result.status !== 0) {
    throw new Error(`bootstrap_admin failed (${result.status}): ${result.stderr || result.stdout}`);
  }
  fs.writeFileSync(ADMIN_FILE, JSON.stringify({ email: admin.email, password: admin.password, id: admin.id, local: admin.local }));
};
