import sqlite3
from contextlib import ExitStack, closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from django.db import DatabaseError, connection
from django.http import FileResponse


class BackupError(Exception):
    pass


def backup_filename():
    return f"tripy_{datetime.now():%Y-%m-%d_%H-%M-%S}.sqlite3"


def write_backup(destination):
    try:
        connection.ensure_connection()
        with closing(sqlite3.connect(destination)) as copy:
            connection.connection.backup(copy, pages=512)
            if copy.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise BackupError("Проверка резервной копии выявила ошибку.")
    except (DatabaseError, OSError, sqlite3.Error) as error:
        raise BackupError(f"Не удалось сохранить копию: {error}") from error


class BackupDownload(FileResponse):
    def __init__(self):
        with ExitStack() as resources:
            directory = resources.enter_context(TemporaryDirectory(prefix="tripy-backup-"))
            path = Path(directory) / backup_filename()
            write_backup(path)
            stream = resources.enter_context(path.open("rb"))
            super().__init__(stream, as_attachment=True, filename=path.name, content_type="application/octet-stream")
            self["Cache-Control"] = "private, no-store"
            self.resources = resources.pop_all()

    def close(self):
        try:
            super().close()
        finally:
            self.resources.close()
