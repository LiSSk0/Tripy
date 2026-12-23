import sqlite3
from contextlib import ExitStack, closing
from dataclasses import dataclass
from datetime import datetime
from logging import getLogger
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock, Thread, Timer
from time import monotonic
from uuid import uuid4

from django.db import DatabaseError, connection, connections
from django.http import FileResponse


class BackupError(Exception):
    pass


def backup_filename():
    return f"tripy_{datetime.now():%Y-%m-%d_%H-%M-%S}.sqlite3"


def write_backup(destination, on_progress=None):
    last_progress = monotonic()

    def report(status, remaining, total):
        nonlocal last_progress
        if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            if monotonic() - last_progress >= 30:
                raise BackupError("База занята. Попробуйте экспортировать копию чуть позже.")
        elif total:
            last_progress = monotonic()
            if on_progress:
                on_progress("copy", (total - remaining) * 100 // total)

    try:
        connection.ensure_connection()
        with closing(sqlite3.connect(destination)) as copy:
            connection.connection.backup(copy, pages=512, progress=report)
            if on_progress:
                on_progress("check", 100)
            if copy.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise BackupError("Проверка резервной копии выявила ошибку.")
    except (DatabaseError, OSError, sqlite3.Error) as error:
        raise BackupError(f"Не удалось сохранить копию: {error}") from error


class BackupDownload(FileResponse):
    def __init__(self, snapshot=None):
        with ExitStack() as resources:
            if snapshot is None:
                directory = resources.enter_context(TemporaryDirectory(prefix="tripy-backup-"))
                path = Path(directory) / backup_filename()
                write_backup(path)
            else:
                directory, path = snapshot
                resources.callback(directory.cleanup)
            stream = resources.enter_context(path.open("rb"))
            super().__init__(stream, as_attachment=True, filename=path.name, content_type="application/octet-stream")
            self["Cache-Control"] = "private, no-store"
            self.resources = resources.pop_all()

    def close(self):
        try:
            super().close()
        finally:
            self.resources.close()


@dataclass
class ExportJob:
    phase: str = "copy"
    percent: int = 0
    snapshot: tuple[TemporaryDirectory, Path] | None = None


_jobs = {}
_jobs_lock = Lock()
_logger = getLogger(__name__)


def _expire_export(token):
    with _jobs_lock:
        job = _jobs.pop(token, None)
    if job and job.snapshot:
        job.snapshot[0].cleanup()


def _prepare_export(token, job):
    def update(phase, percent):
        with _jobs_lock:
            job.phase, job.percent = phase, percent

    try:
        with ExitStack() as resources:
            directory = TemporaryDirectory(prefix="tripy-backup-")
            resources.callback(directory.cleanup)
            path = Path(directory.name) / backup_filename()
            write_backup(path, update)
            with _jobs_lock:
                resources.pop_all()
                job.snapshot = (directory, path)
                job.phase = "ready"
    except (BackupError, OSError):
        _logger.exception("Could not prepare Tripy backup")
        update("error", 0)
    finally:
        connections.close_all()
        expiry = Timer(600, _expire_export, args=(token,))
        expiry.daemon = True
        expiry.start()


def start_export():
    with _jobs_lock:
        if any(job.phase in ("copy", "check") for job in _jobs.values()):
            raise BackupError("Резервная копия уже готовится. Дождитесь окончания экспорта.")
        token = uuid4()
        job = _jobs[token] = ExportJob()
    Thread(target=_prepare_export, args=(token, job), daemon=True).start()
    return token


def export_status(token):
    with _jobs_lock:
        job = _jobs.get(token)
        if job:
            return {"phase": job.phase, "percent": job.percent}


def take_export(token):
    with _jobs_lock:
        job = _jobs.get(token)
        if job and job.phase == "ready":
            del _jobs[token]
            return job.snapshot
