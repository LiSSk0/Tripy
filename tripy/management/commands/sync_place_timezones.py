from itertools import islice
from pathlib import Path
from zipfile import BadZipFile

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from tripy.geo import geonames_timezones
from tripy.models import Place


class Command(BaseCommand):
    help = "Заполняет часовые пояса в уже загруженном справочнике GeoNames."

    def add_arguments(self, parser):
        parser.add_argument("--source", type=Path, default=Path("data/geo-source/allCountries.zip"))

    def handle(self, *args, **options):
        try:
            with connection.cursor() as cursor:
                cursor.execute("CREATE TEMP TABLE place_zone_import (id INTEGER PRIMARY KEY, zone TEXT NOT NULL)")
                rows = geonames_timezones(options["source"])
                while batch := list(islice(rows, 20000)):
                    cursor.executemany("INSERT INTO place_zone_import (id, zone) VALUES (%s, %s)", batch)
                self.stdout.write("Часовые пояса прочитаны. Обновляется справочник…")
                table = connection.ops.quote_name(Place._meta.db_table)
                with transaction.atomic():
                    cursor.execute(f"""
                        UPDATE {table}
                        SET timezone_name = (SELECT zone FROM place_zone_import WHERE id = geonames_id)
                        WHERE timezone_name IS NULL AND geonames_id IN (SELECT id FROM place_zone_import)
                    """)
                self.stdout.write(self.style.SUCCESS(f"Обновлено мест: {cursor.rowcount:,}."))
        except (OSError, BadZipFile, ValueError) as error:
            raise CommandError(f"Не удалось прочитать выгрузку GeoNames: {error}") from error
        finally:
            with connection.cursor() as cursor:
                cursor.execute("DROP TABLE IF EXISTS place_zone_import")
