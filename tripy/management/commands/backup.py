import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Создаёт целостную копию SQLite вместе с фотографиями и документами."

    def add_arguments(self, parser):
        parser.add_argument("destination", type=Path, nargs="?")

    def handle(self, *args, **options):
        source = Path(settings.DATABASES["default"]["NAME"]).resolve()
        if not source.is_file():
            raise CommandError("Сначала запустите Tripy, чтобы создать базу.")
        timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        target = options["destination"] or Path("backups") / f"tripy_{timestamp}.sqlite3"
        target = target.resolve()
        if target.exists():
            raise CommandError(f"Файл уже существует: {target}")
        temporary = None
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=target.parent, suffix=".sqlite3", delete=False) as file:
                temporary = Path(file.name)
            with closing(sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)) as src:
                with closing(sqlite3.connect(temporary)) as dst:
                    src.backup(dst, pages=512)
                    if dst.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                        raise CommandError("Проверка резервной копии выявила ошибку.")
            target.touch(exist_ok=False)
            try:
                temporary.replace(target)
            except OSError:
                target.unlink(missing_ok=True)
                raise
        except (OSError, sqlite3.Error) as error:
            raise CommandError(f"Не удалось сохранить копию: {error}") from error
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)
        self.stdout.write(f"Копия сохранена: {target}")
