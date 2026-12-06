"""The secret scan's false-positive allowlists (.gitleaks.toml) stay content-bound.

An allowlist is an exception to a security gate, so its SHAPE is a contract (the header of .gitleaks.toml): one rule
AND one file AND the exact matched text — never a rule switched off, a directory excluded or a loose pattern. This
test reads the file as text (stdlib only; the system python3 has no tomllib) and, when the pinned gitleaks binary is
present (ci/security.sh fetches it), proves the behaviour on throwaway copies: the allowlisted text passes in its own
file, and the same rule still fires on a changed value, and on the same text in another file.
"""
import glob
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / ".gitleaks.toml"

# The two fixtures allowlisted on 2026-12-06 (M7 release-gate closure): file → the exact line fragment. Written in
# pieces: spelled out here they would be findings of the scan in THIS file, which no allowlist covers (as intended).
M7_FIXTURES = {
    "twin/tests/test_tiles3d_withdrawal.py": "idempotency_" + 'key="after-withdrawal-' + '3d-0001"',
    "twin/tests/test_contribution_contract_rules.py": "dataset_" + 'key="synthetic-' + 'bom-16"',
}


def allowlists() -> list[dict]:
    """Each [[allowlists]] table as {key: raw value text} (the file uses one `key = value` line per key)."""
    out, current = [], None
    for line in CONFIG.read_text().splitlines():
        if line.strip() == "[[allowlists]]":
            current = {}
            out.append(current)
        elif line.startswith("[") and line.strip() != "[[allowlists]]":
            current = None
        elif current is not None and "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            current[key.strip()] = value.strip()
    return out


def literals(value: str) -> list[str]:
    return re.findall(r"'''(.*?)'''", value)


def gitleaks() -> str | None:
    found = shutil.which("gitleaks")
    if found:
        return found
    roots = [os.environ.get("PE_WORK", ""), str(ROOT / ".ci-work"), os.path.expanduser("~/.local/share/pe-ci-work")]
    for root in filter(None, roots):
        hits = sorted(glob.glob(os.path.join(root, "tools", "gitleaks-*", "gitleaks")))
        if hits:
            return hits[-1]
    return None


class AllowlistShape(unittest.TestCase):
    def test_the_default_rules_are_kept_and_nothing_is_excluded_globally(self):
        text = CONFIG.read_text()
        self.assertRegex(text, r"(?m)^\[extend\]\s*\nuseDefault = true$")
        self.assertNotRegex(text, r"(?m)^\[allowlist\]")              # the global (rule-less) allowlist table
        self.assertNotRegex(text, r"(?m)^disabledRules")
        self.assertNotRegex(text, r"(?m)^\[\[rules\]\]")              # no rule added, replaced or loosened

    def test_every_allowlist_names_one_rule_one_file_and_the_exact_text(self):
        entries = allowlists()
        self.assertGreaterEqual(len(entries), 2)
        for e in entries:
            where = e.get("description", "?")[:60]
            self.assertEqual(set(e), {"description", "targetRules", "condition", "regexTarget", "paths", "regexes"}, where)
            self.assertEqual(len(re.findall(r'"([^"]+)"', e["targetRules"])), 1, where)        # one rule
            self.assertEqual(e["condition"], '"AND"', where)                                    # path AND text
            self.assertEqual(e["regexTarget"], '"match"', where)
            paths, regexes = literals(e["paths"]), literals(e["regexes"])
            self.assertEqual((len(paths), len(regexes)), (1, 1), where)
            path, regex = paths[0], regexes[0]
            # one file: anchored, no wildcard, an existing file of the repository
            self.assertTrue(path.startswith("^") and path.endswith("$"), where)
            self.assertNotRegex(path[1:-1].replace(r"\.", ""), r"[.*+?\[\]()|{}]", where)
            self.assertTrue((ROOT / path[1:-1].replace(r"\.", ".")).is_file(), f"{where}: {path} is not a file")
            # the exact text: anchored at both ends, and no wildcard that could match another value
            self.assertTrue(regex.startswith("^") and regex.endswith("$"), where)
            self.assertNotRegex(regex, r"\.\*|\.\+|\\w|\\S|\[\^", where)
            self.assertRegex(e["description"], r"Not a credential|not a secret", where)     # says why it is not one

    def test_the_m7_fixtures_are_allowlisted_by_content_and_still_present(self):
        entries = {literals(e["paths"])[0]: literals(e["regexes"])[0] for e in allowlists()}
        for file, fragment in M7_FIXTURES.items():
            key = "^" + file.replace(".", r"\.") + "$"
            self.assertIn(key, entries, file)
            self.assertEqual(entries[key], "^" + fragment + "$", file)
            self.assertIn(fragment, (ROOT / file).read_text(), f"{file}: the allowlisted fixture text is gone — remove its entry")


class AllowlistBehaviour(unittest.TestCase):
    def scan(self, files: dict) -> list[tuple[str, str]]:
        binary = gitleaks()
        if binary is None:
            self.skipTest("the pinned gitleaks binary is not on this machine (ci/security.sh secrets fetches it)")
        with tempfile.TemporaryDirectory() as tmp:
            for name, body in files.items():
                target = Path(tmp, name)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(body)
            report = Path(tmp, "report.json")
            subprocess.run([binary, "dir", ".", "-c", str(CONFIG), "--redact", "--no-banner", "--log-level", "error",
                            "-f", "json", "-r", str(report)], cwd=tmp, capture_output=True, text=True, timeout=120)
            found = json.loads(report.read_text() or "[]")
        return sorted((f["File"], f["RuleID"]) for f in found)

    def test_the_exact_text_passes_in_its_file_and_anything_else_is_still_found(self):
        for file, fragment in M7_FIXTURES.items():
            line = f"    call({fragment}, actor=ACTOR)\n"
            self.assertEqual(self.scan({file: line}), [], file)                                   # the fixture: allowed
            changed = line.replace('"', '"x', 1)                                                   # another value
            self.assertEqual(self.scan({file: changed}), [(file, "generic-api-key")], file)
            elsewhere = "twin/tests/test_somewhere_else.py"                                        # another file
            self.assertEqual(self.scan({elsewhere: line}), [(elsewhere, "generic-api-key")], file)

    def test_a_real_looking_credential_in_an_allowlisted_file_is_still_found(self):
        file = next(iter(M7_FIXTURES))
        invented = "9f8e7d6c5b4a" + "39281706f5e4" + "d3c2b1a0"        # looks like one; assembled here, never a literal
        body = f'    call({M7_FIXTURES[file]})\n    api_' + f'key = "{invented}"\n'
        self.assertIn(file, [f for f, _rule in self.scan({file: body})])


if __name__ == "__main__":
    unittest.main()
