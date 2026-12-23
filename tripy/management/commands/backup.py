from pathlib import Path
from tempfile import NamedTemporaryFile

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from tripy.backups import BackupError, backup_filename, write_backup


class Command(BaseCommand):
    help = "Создаёт целостную копию SQLite вместе с фотографиями и документами."

    def add_arguments(self, parser):
        parser.add_argument("destination", type=Path, nargs="?")

    def handle(self, *args, **options):
        source = Path(settings.DATABASES["default"]["NAME"]).resolve()
        if not source.is_file():
            raise CommandError("Сначала запустите Tripy, чтобы создать базу.")
        target = options["destination"] or Path("backups") / backup_filename()
        target = target.resolve()
        if target.exists():
            raise CommandError(f"Файл уже существует: {target}")
        temporary = None
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=target.parent, suffix=".sqlite3", delete=False) as file:
                temporary = Path(file.name)
            write_backup(temporary)
            target.touch(exist_ok=False)
            try:
                temporary.replace(target)
            except OSError:
                target.unlink(missing_ok=True)
                raise
        except BackupError as error:
            raise CommandError(str(error)) from error
        except OSError as error:
            raise CommandError(f"Не удалось сохранить копию: {error}") from error
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)
        self.stdout.write(f"Копия сохранена: {target}")
