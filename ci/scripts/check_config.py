"""Configuration safety and consistency of the committed env templates.

    <service venv>/bin/python ci/scripts/check_config.py settings <module> <source-dir> <template>…
        Every key a template sets (or shows commented out) must be a field of the service's
        pydantic Settings, or be read directly (os.environ) in its sources. A misspelled key is
        silently ignored and the setting keeps its default — `COOKIE_SECURE` typed wrong in
        production means insecure cookies with no error anywhere.

    python3 ci/scripts/check_config.py referenced <template> <source-dir>…
        Same for services that read os.environ directly (InSAR), for build-time VITE_* keys and for
        the dev launchers' env: every key must appear — quoted, as import.meta.env.KEY, as a shell
        variable, or as a pydantic field declaration — somewhere in the given sources.

    python3 ci/scripts/check_config.py production <template> KEY=VALUE…
        The production template must pin the safe value of each named key.

    <weespas venv>/bin/python ci/scripts/check_config.py weespas-boot-guard <template>
        Weespas' production boot guard, on the production template: REFUSED as shipped (placeholder
        secrets), ACCEPTED once every placeholder is replaced by a random value — and then running
        as production with secure cookies, no debug, and a real SMS provider.

Exit 0 = all checks passed; 1 = a finding (printed); 2 = usage.
"""
from __future__ import annotations

import os
import re
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

_ASSIGN = re.compile(r"^\s*(#\s*)?(?:export\s+)?([A-Z][A-Z0-9_]*)=(.*)$")


def parse(path: str, *, commented: bool = True) -> dict[str, tuple[str, bool]]:
    """KEY → (value, is_commented) for each assignment line (inline `# comment` stripped)."""
    out = {}
    for raw in Path(path).read_text().splitlines():
        m = _ASSIGN.match(raw)
        if not m or (m.group(1) and not commented):
            continue
        value = re.split(r"\s+#", m.group(3), maxsplit=1)[0].strip().strip("'\"")
        out[m.group(2)] = (value, bool(m.group(1)))
    return out


def _sources(sources: list[str]) -> list[str]:
    text = []
    for s in sources:
        p = Path(s)
        files = [p] if p.is_file() else [f for f in p.rglob("*") if f.suffix in {".py", ".ts", ".tsx", ".sh", ".mjs", ".js"}
                                          and "node_modules" not in f.parts and ".venv" not in f.parts]
        text += [f.read_text(errors="replace") for f in files]
    return text


def _referenced(blob: str, key: str) -> bool:
    return bool(re.search(rf"""(['"]){key}\1|import\.meta\.env\.{key}\b|\${{?{key}\b|\b{key}=""", blob)
                or re.search(rf"^\s*{key.lower()}\s*:", blob, re.M))      # a pydantic Settings field


def cmd_settings(module: str, source: str, templates: list[str]) -> int:
    import importlib
    os.environ.setdefault("DATABASE_URL", "sqlite://")
    os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(48))
    os.environ.setdefault("APP_ENV", "test")
    mod = importlib.import_module(module)
    fields = {name.upper() for name in type(mod.settings).model_fields}
    blob = "\n".join(_sources([source]))
    bad = 0
    for t in templates:
        for key, (_, commented) in parse(t).items():
            if key not in fields and not _referenced(blob, key):
                bad += 1
                print(f"  CONFIG: {t}: {key}{' (commented example)' if commented else ''} is not a setting of {module}")
        print(f"{t}: {len(parse(t))} keys checked against {module}.Settings ({len(fields)} fields)")
    return 1 if bad else 0


def cmd_referenced(template: str, sources: list[str]) -> int:
    text = _sources(sources)
    blob = "\n".join(text)
    bad = 0
    keys = parse(template)
    for key, (_, commented) in keys.items():
        if not _referenced(blob, key):
            bad += 1
            print(f"  CONFIG: {template}: {key}{' (commented example)' if commented else ''} is read nowhere in {sources}")
    print(f"{template}: {len(keys)} keys checked against {len(text)} source files")
    return 1 if bad else 0


def cmd_production(template: str, pins: list[str]) -> int:
    keys = parse(template, commented=False)
    bad = 0
    for pin in pins:
        key, want = pin.split("=", 1)
        have = keys.get(key, (None, False))[0]
        if have is None or have.lower() != want.lower():
            bad += 1
            print(f"  CONFIG: {template}: {key} must be {want!r} in production, is {have!r}")
    for key, (value, _) in keys.items():
        if re.search(r"(SECRET|PASSWORD|PASSKEY|API_KEY|TOKEN)$", key) and value and not re.fullmatch(r"__[a-z_]+__", value):
            bad += 1
            print(f"  CONFIG: {template}: {key} holds a value, not a __placeholder__ — secrets never live in a template")
    print(f"{template}: {len(pins)} production pins checked")
    return 1 if bad else 0


def _settings_in_subprocess(env: dict) -> subprocess.CompletedProcess:
    code = ("from PE.weespas.core.config import settings as s; "
            "print(s.app_env, s.cookie_secure, s.debug, s.sms_provider)")
    clean = {"PATH": os.environ["PATH"], "PYTHONPATH": os.environ.get("PYTHONPATH", ""), **env}
    with tempfile.TemporaryDirectory() as cwd:                 # no .env can be picked up
        return subprocess.run([sys.executable, "-c", code], env=clean, cwd=cwd, capture_output=True, text=True)


def cmd_weespas_boot_guard(template: str) -> int:
    values = {k: v for k, (v, _) in parse(template, commented=False).items()}
    bad = 0
    shipped = _settings_in_subprocess(values)
    # Refused = the settings did not construct (a ValidationError); which placeholder trips first
    # is the validator's business.
    if shipped.returncode == 0 or "ValidationError" not in shipped.stderr:
        bad += 1
        print(f"  CONFIG: {template} AS SHIPPED was not refused by the production boot guard:\n{shipped.stdout}{shipped.stderr[-600:]}")
    filled = {k: (secrets.token_urlsafe(48) if re.fullmatch(r"__[a-z_]+__", v) else v) for k, v in values.items()}
    ok = _settings_in_subprocess(filled)
    if ok.returncode != 0:
        bad += 1
        print(f"  CONFIG: {template} with every placeholder filled was REFUSED:\n{ok.stderr[-800:]}")
    elif ok.stdout.split() != ["production", "True", "False", "africastalking"]:
        bad += 1
        print(f"  CONFIG: {template} filled boots as {ok.stdout.strip()!r}, not production/secure/no-debug/real-SMS")
    print(f"{template}: boot guard refuses the shipped template, accepts it filled ({'ok' if not bad else 'FAILED'})")
    return 1 if bad else 0


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    cmd, args = sys.argv[1], sys.argv[2:]
    if cmd == "settings":
        return cmd_settings(args[0], args[1], args[2:])
    if cmd == "referenced":
        return cmd_referenced(args[0], args[1:])
    if cmd == "production":
        return cmd_production(args[0], args[1:])
    if cmd == "weespas-boot-guard":
        return cmd_weespas_boot_guard(args[0])
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
