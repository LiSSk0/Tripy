import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Lock

from django.conf import settings
from django.db import DatabaseError, connection, connections
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse

from .backups import BackupError, backup_filename, write_backup

write_lock = Lock()


def serialize_writes(get_response):
    def middleware(request):
        if request.method == "POST" and request.path_info != reverse("backup_download"):
            with write_lock:
                return get_response(request)
        return get_response(request)

    return middleware


@contextmanager
def open_snapshot(path):
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as database:
        database.execute("PRAGMA trusted_schema = OFF")
        yield database


def schema(database):
    rows = database.execute("SELECT type, name, sql FROM sqlite_master")
    return {(kind, name): " ".join(sql.split()) if sql else None for kind, name, sql in rows}


@contextmanager
def staged_connection(path):
    alias = "tripy_restore_stage"
    database = connection.copy(alias=alias)
    database.settings_dict["NAME"] = path
    connections[alias] = database
    try:
        yield database
    finally:
        database.close()
        del connections[alias]


def prepare_snapshot(path):
    executor = MigrationExecutor(connection)
    targets = executor.loader.graph.leaf_nodes()
    migrations = [(migration.app_label, migration.name) for migration, _ in executor.migration_plan(
        targets, clean_start=True,
    )]
    current_schema = schema(connection.connection)

    try:
        with open_snapshot(path) as incoming:
            incoming_schema = schema(incoming)
            migration_table = ("table", "django_migrations")
            if incoming_schema.get(migration_table) != current_schema[migration_table]:
                raise BackupError("Выбранный файл не является резервной копией Tripy.")
            applied = list(incoming.execute("SELECT app, name FROM django_migrations"))
            if not applied or len(set(applied)) != len(applied) or set(applied) != set(migrations[:len(applied)]):
                raise BackupError("Резервная копия создана в несовместимой версии Tripy.")
            upgrade = len(applied) < len(migrations)
            expected_schema = current_schema
            if upgrade:
                with staged_connection(path.with_name("reference.sqlite3")) as reference:
                    MigrationExecutor(reference).migrate([migrations[len(applied) - 1]])
                    expected_schema = schema(reference.connection)
            if incoming_schema != expected_schema:
                raise BackupError("Структура выбранного файла не соответствует базе Tripy.")
            if incoming.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
                raise BackupError("Резервная копия повреждена.")
            if incoming.execute("PRAGMA foreign_key_check").fetchone():
                raise BackupError("В резервной копии есть неполные записи.")
    except sqlite3.Error as error:
        raise BackupError("Не удалось прочитать файл как резервную копию Tripy.") from error

    if upgrade:
        with staged_connection(path) as staged:
            MigrationExecutor(staged).migrate(targets)


def save_recovery_copy():
    directory = settings.BACKUP_DIR
    directory.mkdir(parents=True, exist_ok=True)
    prefix = f"before_restore_{Path(backup_filename()).stem}_"
    with NamedTemporaryFile(dir=directory, prefix=prefix, suffix=".part", delete=False) as file:
        temporary = Path(file.name)
    try:
        write_backup(temporary)
        return temporary.replace(temporary.with_suffix(".sqlite3"))
    finally:
        temporary.unlink(missing_ok=True)


def restore_backup(upload):
    try:
        with TemporaryDirectory(prefix="tripy-restore-") as directory:
            path = Path(directory) / "uploaded.sqlite3"
            with path.open("wb") as file:
                for chunk in upload.chunks():
                    file.write(chunk)
            prepare_snapshot(path)
            recovery = save_recovery_copy()
            with open_snapshot(path) as source:
                source.backup(connection.connection, pages=512)
            return recovery
    except (DatabaseError, OSError, sqlite3.Error) as error:
        raise BackupError("Не удалось восстановить базу. Проверьте свободное место и попробуйте ещё раз.") from error
