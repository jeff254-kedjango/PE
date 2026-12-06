"""Copy models/property_document_security.py ROW_SECURITY_SQL verbatim into migration d2e3f4a5b6c7 (a migration must
not import application code; the PostgreSQL tests assert the two are equal). Run after changing the model's SQL
while d2e3f4a5b6c7 is unreleased; once released, a change needs a NEW revision instead."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "weespas/models/property_document_security.py"
MIGRATION = ROOT / "weespas/migrations/versions/d2e3f4a5b6c7_property_document_verified_principal.py"
MARK = "# ---- verbatim copy of models/property_document_security.py ROW_SECURITY_SQL"

src = MODEL.read_text()
block = src[src.index("ROW_SECURITY_SQL = ("):src.index("# The relations the policies read besides their own")].rstrip() + "\n"
mig = MIGRATION.read_text()
head, rest = mig.split(MARK, 1)
first_line, _ = rest.split("\n", 1)
tail = rest[rest.index("\n\ndef upgrade()"):]
MIGRATION.write_text(head + MARK + first_line + "\n" + block + tail)
print("synced", MIGRATION.relative_to(ROOT))
