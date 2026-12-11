#!/usr/bin/env bash
# Rebuilds tests/fixtures/pb_data_v0406 with the reference server binary (v0.40.6).
# Usage: scripts/make_fixture.sh /path/to/reference-server
# The fixture holds no accounts or keys: the throwaway superuser the server needs is deleted,
# every token secret is blanked, and the file is vacuumed so nothing survives in free pages.
set -euo pipefail
cd "$(dirname "$0")/.."

PB="${1:?usage: scripts/make_fixture.sh /path/to/reference-server}"
OUT=tests/fixtures/pb_data_v0406
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

throwaway="$(openssl rand -hex 16)"
"$PB" superuser upsert "fixture-$throwaway@example.com" "$throwaway" --dir "$work" >/dev/null

python3 - "$work/data.db" <<'PY'
import json, sqlite3, sys

db = sqlite3.connect(sys.argv[1])
db.execute("DELETE FROM _superusers")
db.execute("DELETE FROM users")
for cid, raw in db.execute("SELECT id, options FROM _collections").fetchall():
    options = json.loads(raw)
    for value in options.values():
        if isinstance(value, dict) and "secret" in value:
            value["secret"] = ""
    db.execute("UPDATE _collections SET options = ? WHERE id = ?", (json.dumps(options, separators=(",", ":")), cid))
db.commit()
db.execute("PRAGMA journal_mode = DELETE")
db.execute("VACUUM")
db.close()
PY

rm -rf "$OUT"; mkdir -p "$OUT"
cp "$work/data.db" "$OUT/"
echo "Wrote $OUT/data.db"
