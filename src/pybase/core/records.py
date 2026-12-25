"""Record persistence: queries, the save and delete pipelines, and their system hooks.

Ports ``core/db.go`` (save/delete), ``record_model.go`` (system record hooks,
``onRecordValidate``, ``onRecordSaveExecute``, ``cascadeRecordDelete``) and the field
interceptors. The hook order:

    create:  record_create (system -99: ids) → record_validate (user, then system 99)
             → record_create_execute (user, then system 99: autodate, auth checks, INSERT)
             → record_after_create_success, after the outermost transaction commits
"""

from __future__ import annotations

import copy
import logging
import sqlite3
from collections.abc import Iterator
from typing import Any

from pybase.core import collection as C
from pybase.core.events import RecordErrorEvent, RecordEvent
from pybase.core.fields import DEFAULT_ID_PATTERN, is_multiple, prepare_value, to_files, to_string, to_unique_strings, validate_files, validate_value
from pybase.core.record import PasswordValue, Record, random_from_pattern
from pybase.tools.dbutils import find_single_column_unique_index
from pybase.tools.dbx import Expr, SelectQuery
from pybase.tools.filesystem import MIN_FREE, DiskFull, File, file_name
from pybase.tools.hook import Handler
from pybase.tools.types import datetime_now
from pybase.tools.validation import ValidationError, ValidationErrors, required

__all__ = ["delete", "find_by_id", "find_many", "register_system_hooks", "save", "validate"]

log = logging.getLogger("pybase.records")

SYSTEM_HOOK_ID = "__pbRecordSystemHook__"
_AUTH_REF_TABLES = ("_mfas", "_otps", "_authOrigins", "_externalAuths")
# the most common ones of at least 8 characters, which guessing starts with
_COMMON_PASSWORDS = set("""
    password password1 password12 password123 password1234 password! password1! passw0rd p@ssw0rd p@ssword pa$$word pa$$w0rd mypassword
    12345678 123456789 1234567890 12345678910 123123123 123456123 1234512345 11111111 111111111 1111111111 00000000 0000000000
    22222222 55555555 66666666 77777777 88888888 99999999 87654321 987654321 9876543210 0123456789 01234567 12341234 11223344 1122334455
    11112222 12121212 10203040 147258369 159357159 789456123 741852963 123654789 123321123
    abcd1234 abc12345 abc123456 abcdefgh abcdefg1 a1b2c3d4 a1234567 a12345678 a123456789 aa123456 aa12345678 1234abcd 12345abc 123456ab 12345678a
    qwerty12 qwerty123 qwerty1234 qwerty12345 qwerty123456 qwertyui qwertyuiop qwer1234 qwe12345 qweasdzxc qazwsxedc qazwsx123 1qaz2wsx 1q2w3e4r
    1q2w3e4r5t 1q2w3e4r5t6y q1w2e3r4 q1w2e3r4t5 zaq12wsx zaq1zaq1 asdfghjk asdfghjkl asdf1234 zxcvbnm1 zxcvbnm123 !qaz2wsx 1qazxsw2
    admin123 admin1234 admin12345 admin123456 adminadmin administrator superuser superadmin rootroot root1234 toor1234 changeme changeme1
    changeme123 changeit letmein1 letmein123 welcome1 welcome12 welcome123 default1 secret123 test1234 testtest test12345 testing123 temp1234
    guest1234 user1234 login123 iloveyou iloveyou1 iloveyou2 sunshine sunshine1 princess princess1 football football1 baseball baseball1
    superman superman1 batman123 pokemon1 starwars starwars1 trustno1 whatever whatever1 computer internet michelle jennifer jessica1
    michael1 charlie1 jordan23 liverpool liverpool1 chelsea1 samantha victoria danielle elizabeth corvette mustang1 mercedes ferrari1
    dragon123 monkey123 shadow123 master123 freedom1 cheese123 summer123 google123 facebook linkedin minecraft fuckyou1 asdfasdf qweqweqwe
""".split())
_LAST_AUTODATE = "@pbInternal_last_autodate_"


class RecordError(ValueError):
    """A save or delete was refused for a reason that isn't a field validation error."""


# --- queries -------------------------------------------------------------------------------


def find_by_id(app: Any, collection: dict[str, Any] | str, record_id: str, conn: sqlite3.Connection | None = None) -> Record:
    """Load one record. Raises ``LookupError`` if it doesn't exist."""
    col = C.find(conn or app.db.conn(), collection) if isinstance(collection, str) else collection
    if col is None:
        raise LookupError("missing collection")
    conn = conn or app.db.conn()
    row = conn.execute(f"SELECT * FROM `{col['name']}` WHERE `id` = ? LIMIT 1", (record_id,)).fetchone()  # pyright: ignore[reportOptionalMemberAccess]
    if row is None:
        raise LookupError(f"record {record_id!r} not found")
    return Record.from_row(col, row)


def find_by_unique_field(app: Any, collection: dict[str, Any], field: str, value: Any) -> Record | None:
    """``findRecordByIdentityField``: needs a single-column unique index; honours its ``COLLATE NOCASE``."""
    index = find_single_column_unique_index(collection["indexes"], field)
    if index is None:
        return None
    nocase = index.columns[0].collate.lower() == "nocase"
    q = record_query(collection)
    q.and_where(Expr(f"[[{field}]] = {{:value}}" + (" COLLATE NOCASE" if nocase else ""), {"value": value}))
    q.limit = 1
    found = find_many(app, collection, q)
    return found[0] if found else None


def find_many(app: Any, collection: dict[str, Any], q: SelectQuery, conn: sqlite3.Connection | None = None) -> list[Record]:
    return [Record.from_row(collection, row) for row in q.all(conn or app.db.conn())]


def record_query(collection: dict[str, Any]) -> SelectQuery:
    name = collection["name"]
    return SelectQuery(name, select=[f"[[{name}.*]]"])


# --- validation ------------------------------------------------------------------------------


def _autogenerate(rec: Record) -> None:
    """Text fields with an autogenerate pattern get a value on create (the id and tokenKey)."""
    if not rec.is_new:
        return
    for f in rec.collection["fields"]:
        if f["type"] == "text" and f.get("autogeneratePattern") and not rec.get_raw(f["name"]):
            rec.set_raw(f["name"], random_from_pattern(f["autogeneratePattern"]))


def _file_fields(rec: Record) -> list[dict[str, Any]]:
    return [f for f in rec.collection["fields"] if f["type"] == "file"]


def _stored_files(app: Any, rec: Record) -> dict[str, set[str]]:
    """The file names the database holds for ``rec`` right now, by field."""
    if rec.is_new or not _file_fields(rec):
        return {}
    saved = find_by_id(app, rec.collection, rec.last_saved_pk)
    return {f["name"]: {file_name(v) for v in to_files(saved.get_raw(f["name"]))} for f in _file_fields(rec)}


def _validate_fields(app: Any, rec: Record) -> ValidationErrors:
    conn = app.db.conn()
    stored = _stored_files(app, rec)
    errors: dict[str, ValidationError | ValidationErrors] = {}
    changed = None if rec.is_new else _changed(rec)
    for f in rec.collection["fields"]:
        name = f["name"]
        value = rec.get_raw(name)
        try:
            if f["type"] == "password":
                pv = value if isinstance(value, PasswordValue) else PasswordValue(hash=str(value or ""))
                if f.get("required"):
                    required(pv.hash)
                if pv.plain:
                    validate_value(f | {"required": False}, pv.plain)
                    if rec.collection["name"] == "_superusers" and pv.plain.lower() in _COMMON_PASSWORDS:
                        raise ValidationError("validation_common_password", "This is one of the most common passwords. Choose another one.")
                continue
            if f["type"] == "text" and f.get("primaryKey"):
                if not rec.is_new:
                    if value != rec.last_saved_pk:
                        raise ValidationError("validation_pk_change", "The record primary key cannot be changed.")
                    continue
                if f.get("pattern") != DEFAULT_ID_PATTERN and value:
                    sql = f"SELECT (1) FROM `{rec.collection['name']}` WHERE `id` = ? COLLATE NOCASE LIMIT 1"
                    if conn.execute(sql, (value,)).fetchone():
                        raise ValidationError("validation_pk_invalid", "The record primary key is invalid or already exists.")
            if f["type"] == "file":
                validate_files(f, value, stored.get(name, set()))
                continue
            validate_value(f, value, changed=changed is None or name in changed)
            if f["type"] == "relation":
                ids = to_unique_strings(value)
                if ids:
                    rel = C.find(conn, f.get("collectionId", ""))
                    if rel is None:
                        raise ValidationError("validation_missing_rel_collection", "Relation connection is missing or cannot be accessed")
                    marks = ", ".join("?" * len(ids))
                    total = conn.execute(f"SELECT count(*) FROM `{rel['name']}` WHERE `id` IN ({marks})", ids).fetchone()[0]
                    if total != len(ids):
                        raise ValidationError("validation_missing_rel_records", "Failed to find all relation records with the provided ids")
        except (ValidationError, ValidationErrors) as e:
            errors[name] = e
    return ValidationErrors(errors)


def validate(app: Any, rec: Record) -> None:
    """Fire ``record_validate``; the system handler raises ``ValidationErrors`` for bad fields."""
    app.hooks.record_validate.trigger(RecordEvent(app, rec, "validate"))


# --- save ------------------------------------------------------------------------------------


def _unique_error(err: sqlite3.IntegrityError, rec: Record) -> BaseException:
    """``NormalizeUniqueIndexError``: a UNIQUE failure becomes ``validation_not_unique`` per field."""
    message = str(err).lower()
    if "unique constraint failed" not in message:
        return err
    table = rec.collection["name"].lower()
    columns = message.partition("failed:")[2].replace(" ", "").split(",")
    errors = {
        f["name"]: ValidationError("validation_not_unique", "Value must be unique")
        for f in rec.collection["fields"]
        if f"{table}.{f['name'].lower()}" in columns
    }
    return ValidationErrors(errors) if errors else err  # pyright: ignore[reportArgumentType]


def _changed(rec: Record) -> set[str]:
    """The columns whose value differs from what the record was loaded with (or last saved)."""
    now, then = rec.db_export(), rec.original_copy().db_export()
    return {k for k, v in now.items() if k != "id" and then.get(k) != v}


def _remember_saved(app: Any, rec: Record) -> None:
    """Once committed, the saved values become the new ``original``, so the next save compares with them."""
    saved: dict[str, Any] = {}
    for f in rec.collection["fields"]:
        value = rec.get_raw(f["name"])
        if f["type"] == "password":
            value = PasswordValue(hash=value.hash if isinstance(value, PasswordValue) else to_string(value))
        elif f["type"] == "file":
            value = prepare_value(f, [file_name(v) for v in to_files(value)])
        else:
            value = copy.deepcopy(value)  # lists and dicts edited in place later must still count as changes
        saved[f["name"]] = value
    app.db.after_commit(lambda: rec.original.update(saved))  # a rollback keeps the old ones, so a retry writes again


def _write(app: Any, rec: Record, kind: str) -> None:
    conn = app.db.conn()
    export = rec.db_export()
    if not export.get("id"):
        raise RecordError("empty primary key is not allowed when using the DBExporter interface")
    table = rec.collection["name"]
    cols = list(export)
    try:
        if kind == "create":
            marks = ", ".join("?" * len(cols))
            conn.execute(f"INSERT INTO `{table}` ({', '.join(f'`{c}`' for c in cols)}) VALUES ({marks})", [export[c] for c in cols])
        else:
            if export["id"] != rec.last_saved_pk:
                raise RecordError("primary key change is not allowed")
            stored = rec.original_copy().db_export() | rec.uncommitted
            cols = [c for c in cols if c != "id" and export[c] != stored.get(c)]  # a stale copy must not write back what others changed since
            if cols:
                sets = ", ".join(f"`{c}` = ?" for c in cols)
                conn.execute(f"UPDATE `{table}` SET {sets} WHERE `id` = ?", [export[c] for c in cols] + [rec.last_saved_pk])
    except sqlite3.IntegrityError as err:
        raise _unique_error(err, rec) from err
    rec.uncommitted |= {c: export[c] for c in cols}
    app.db.after_commit(rec.uncommitted.clear, lambda _: rec.uncommitted.clear())
    rec.mark_as_not_new()


def _check_new_id(app: Any, rec: Record) -> None:
    """Refuse a new record's id that is empty, invalid or taken, before any file is written for it."""
    field = next(f for f in rec.collection["fields"] if f["name"] == "id")
    try:
        validate_value(field | {"required": True}, rec.id)
    except ValidationError as err:
        raise ValidationErrors({"id": err}) from None
    sql = f"SELECT 1 FROM `{rec.collection['name']}` WHERE `id` = ? COLLATE NOCASE LIMIT 1"
    if app.db.conn().execute(sql, (rec.id,)).fetchone():
        raise ValidationErrors({"id": ValidationError("validation_invalid_or_existing_id", "The model id is invalid or already exists.")})


def _with_files(app: Any, rec: Record, write: Any) -> Any:
    """Store new files before the row is written, and delete the replaced ones once it's committed.

    If the write or its transaction fails, the new files are removed and the old ones are still there.
    """
    fields = _file_fields(rec)
    if not fields:
        return write()
    if rec.is_new:
        _check_new_id(app, rec)  # the files folder is named after the id; validation may have been skipped
    old = {file_name(v) for f in fields for v in to_files(rec.original.get(f["name"]))}  # never another request's files
    base, storage = rec.files_path, app.storage
    new = [v for f in fields for v in to_files(rec.get_raw(f["name"])) if isinstance(v, File)]

    def discard(_: BaseException | None = None) -> None:
        for f in new:
            storage.delete(f"{base}/{f.name}")
        uploads = {f.name: f for f in new}  # the record gets them back instead of their names, so it can be saved again
        for f in fields:
            values = to_files(rec.get_raw(f["name"]))
            if any(file_name(v) in uploads for v in values):
                rec.set_raw(f["name"], prepare_value(f, [uploads.get(file_name(v), v) for v in values]))

    try:
        for f in new:
            storage.write(f"{base}/{f.name}", f.stream, f.content_type, f.original_name)
        result = write()
    except DiskFull:
        discard()
        from pybase.apis.errors import ApiError

        if app.limiter.allow("disk full", 1, 3600):
            log.error("uploads are refused, because the disk has less than %d MB left", MIN_FREE >> 20)
        raise ApiError(507, "The server has no room left for files.") from None
    except BaseException:
        discard()
        raise
    for f in fields:
        rec.set_raw(f["name"], prepare_value(f, [file_name(v) for v in to_files(rec.get_raw(f["name"]))]))
    removed = old - {name for f in fields for name in to_files(rec.get_raw(f["name"]))}
    app.db.after_commit(lambda: [storage.delete(f"{base}/{name}") for name in removed], discard)
    return result


def save(app: Any, rec: Record, *, validate_fields: bool = True) -> None:
    """Create or update a record with the full hook pipeline (``app.Save``)."""
    kind = "create" if rec.is_new else "update"
    hooks = app.hooks

    def run(e: RecordEvent) -> None:
        if validate_fields:
            validate(app, rec)
        written = []
        hooks[f"record_{kind}_execute"].trigger(RecordEvent(app, rec, kind), lambda _: (_write(app, rec, kind), written.append(True)))
        if written:  # after the execute chain, so file fields hold their stored names
            _remember_saved(app, rec)

    def on_error(err: BaseException) -> None:
        if kind == "create":
            rec.mark_as_new()
        hooks[f"record_after_{kind}_error"].trigger(RecordErrorEvent(app, rec, kind, err))

    deferred = False  # once set, after_commit decides between the success and error hooks
    try:
        with app.db.write():
            hooks[f"record_{kind}"].trigger(RecordEvent(app, rec, kind), run)
            app.db.after_commit(lambda: hooks[f"record_after_{kind}_success"].trigger(RecordEvent(app, rec, kind)), on_error)
            deferred = True
    except BaseException as err:
        if not deferred:
            on_error(err)
        raise


# --- delete ----------------------------------------------------------------------------------


def delete(app: Any, rec: Record, pending: list[Iterator[Record]] | None = None) -> None:
    """Delete a record, cascading to records that reference it (``app.Delete``).

    ``pending`` is for ``_cascade`` only: the references to ``rec`` are added to it instead of being handled here.
    """
    hooks = app.hooks
    execute = RecordEvent(app, rec, "delete")
    execute.extra["pending"] = pending

    def run(e: RecordEvent) -> None:
        if not rec.last_saved_pk:
            raise RecordError("the model can be deleted only if it is existing and has a non-empty primary key")
        hooks.record_delete_execute.trigger(execute, lambda _: _delete_row(app, rec))

    def on_error(err: BaseException) -> None:
        hooks.record_after_delete_error.trigger(RecordErrorEvent(app, rec, "delete", err))

    deferred = False  # once set, after_commit decides between the success and error hooks
    try:
        with app.db.write():
            hooks.record_delete.trigger(RecordEvent(app, rec, "delete"), run)
            app.db.after_commit(lambda: hooks.record_after_delete_success.trigger(RecordEvent(app, rec, "delete")), on_error)
            deferred = True
    except BaseException as err:
        if not deferred:
            on_error(err)
        raise


def _delete_row(app: Any, rec: Record) -> None:
    app.db.conn().execute(f"DELETE FROM `{rec.collection['name']}` WHERE `id` = ?", (rec.last_saved_pk,))


def _cascade(app: Any, rec: Record) -> None:
    """``cascadeRecordDelete``, with a stack of its own: a long chain of records would exceed Python's recursion limit."""
    pending = [_references(app, rec)]
    while pending:
        ref = next(pending[-1], None)
        if ref is None:
            pending.pop()
        else:
            delete(app, ref, pending)


def _references(app: Any, rec: Record) -> Iterator[Record]:
    """Clear ``rec`` from the records that reference it, and yield those that must be deleted instead."""
    conn = app.db.conn()
    refs = [c for c in C.find_all(conn) if c["type"] != "view"]
    for col in sorted(refs, key=lambda c: c["name"]):
        for f in col["fields"]:
            if f["type"] != "relation" or f.get("collectionId") != rec.collection["id"]:
                continue
            table, name = col["name"], f["name"]
            if is_multiple(f):
                cond = f"EXISTS (SELECT 1 FROM json_each(`{table}`.`{name}`) je WHERE je.value = ?)"
            else:
                cond = f"`{table}`.`{name}` = ?"
            if col["id"] == rec.collection["id"]:
                cond += f" AND `{table}`.`id` != ?"
            args = [rec.id, rec.id] if col["id"] == rec.collection["id"] else [rec.id]
            ids = [r[0] for r in conn.execute(f"SELECT `{table}`.`id` FROM `{table}` WHERE {cond}", args)]
            for ref_id in ids:
                try:
                    ref = find_by_id(app, col, ref_id, conn)
                except LookupError:
                    continue
                remaining = to_unique_strings(ref.get(name))
                if rec.id in remaining:
                    remaining.remove(rec.id)
                if f.get("cascadeDelete") and not remaining:
                    yield ref
                elif f.get("required") and not remaining:
                    raise RecordError(
                        f"the record cannot be deleted because it is part of a required reference in record {ref.id} ({table} collection)"
                    )
                else:
                    ref.set(name, remaining)
                    save(app, ref, validate_fields=False)


# --- system hooks ----------------------------------------------------------------------------


def register_system_hooks(app: Any) -> None:
    """Bind the system record handlers at their priorities."""
    hooks = app.hooks

    def bind(hook_name: str, priority: int, func: Any) -> None:
        hooks[hook_name].bind(Handler(func, id=SYSTEM_HOOK_ID, priority=priority))

    def on_create(e: RecordEvent) -> Any:
        _autogenerate(e.record)
        return e.next()

    def on_validate(e: RecordEvent) -> Any:
        _autogenerate(e.record)
        errors = _validate_fields(app, e.record)
        if errors:
            raise errors
        return e.next()

    def on_execute(e: RecordEvent) -> Any:
        rec, kind = e.record, e.type
        now = datetime_now()  # once, so all dates of one save are the same
        for f in rec.collection["fields"]:
            if f["type"] == "autodate" and f.get("onCreate" if kind == "create" else "onUpdate"):
                key = _LAST_AUTODATE + f["name"]
                last = rec.get_raw(key) or rec.original.get(f["name"], "")
                if rec.get_raw(f["name"]) == last or (kind == "create" and not rec.get_raw(f["name"])):
                    rec.set_raw(f["name"], now)
                    rec.set_raw(key, now)
        col = rec.collection
        if col["name"] == "_superusers":
            rec.set_raw("verified", True)
        if col["type"] == "auth":
            conn = app.db.conn()
            if kind == "update":
                changed = _changed(rec)
                if "tokenKey" not in changed and (rec.get("password") or "email" in changed):
                    rec.refresh_token_key()
                end = "WHERE `collectionRef` = ? AND `recordRef` = ?", (col["id"], rec.id)
                if "verified" in changed and rec.get_raw("verified"):
                    # links made before the owner proved the address may be someone else's
                    if conn.execute(f"DELETE FROM `_externalAuths` {end[0]}", end[1]).rowcount and "tokenKey" not in _changed(rec):
                        rec.refresh_token_key()
                if rec.get("password"):  # the devices and half-finished logins so far may be an intruder's
                    conn.execute(f"DELETE FROM `_authOrigins` {end[0]}", end[1])
                    conn.execute(f"DELETE FROM `_mfas` {end[0]}", end[1])
                if "tokenKey" in _changed(rec):
                    conn.execute(f"DELETE FROM `_otps` {end[0]}", end[1])
            for other in C.find_all(conn):
                if other["type"] == "auth" and other["id"] != col["id"]:
                    if conn.execute(f"SELECT 1 FROM `{other['name']}` WHERE `id` = ?", (rec.id,)).fetchone():
                        raise ValidationErrors({"id": ValidationError("validation_invalid_auth_id", "Invalid or duplicated auth record id.")})
        return _with_files(app, rec, e.next)

    def on_after_success(e: RecordEvent) -> Any:
        for f in e.record.collection["fields"]:
            value = e.record.get_raw(f["name"])
            if f["type"] == "password" and isinstance(value, PasswordValue):
                value.plain = ""  # the plain password is only kept until the save completes
        return e.next()

    def on_delete(e: RecordEvent) -> Any:
        col = e.record.collection
        if col["type"] == "view":
            raise RecordError("view records cannot be deleted")
        if col["name"] == "_superusers":
            if app.db.conn().execute("SELECT count(*) FROM `_superusers`").fetchone()[0] == 1:
                from pybase.apis.errors import bad_request

                raise bad_request("You can't delete the only existing superuser")
        return e.next()

    def on_delete_execute(e: RecordEvent) -> Any:
        own = set().union(*_stored_files(app, e.record).values())  # read while the row still exists
        result = e.next()
        pending = e.extra.get("pending")
        if pending is None:
            _cascade(app, e.record)
        else:
            pending.append(_references(app, e.record))
        files, table, rid = e.record.files_path, e.record.collection["name"], e.record.id

        def cleanup() -> None:
            # a later request in the same transaction (a batch) may have created the same id with its own files
            if app.db.conn().execute(f"SELECT 1 FROM `{table}` WHERE `id` = ?", (rid,)).fetchone():
                for name in own:
                    app.storage.delete(f"{files}/{name}")
            else:
                app.storage.delete_dir(files)

        app.db.after_commit(cleanup)
        if e.record.collection["type"] == "auth":
            conn = app.db.conn()
            for ref_table in _AUTH_REF_TABLES:  # not `table`: cleanup still reads that one
                conn.execute(
                    f"DELETE FROM `{ref_table}` WHERE `collectionRef` = ? AND `recordRef` = ?", (e.record.collection["id"], e.record.id)
                )
        return result

    bind("record_create", -99, on_create)
    bind("record_validate", 99, on_validate)
    bind("record_create_execute", 99, on_execute)
    bind("record_update_execute", 99, on_execute)
    bind("record_after_create_success", -99, on_after_success)
    bind("record_after_update_success", -99, on_after_success)
    bind("record_delete", -99, on_delete)
    bind("record_delete_execute", 99, on_delete_execute)

