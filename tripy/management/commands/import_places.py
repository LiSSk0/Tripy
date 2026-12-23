from pathlib import Path
from zipfile import BadZipFile

from django.core.management.base import BaseCommand, CommandError

from tripy.geo import country_rows, download_source, geonames_rows, make_starter, store_catalog


class Command(BaseCommand):
    help = "Загружает населённые пункты GeoNames из полной мировой выгрузки."

    def add_arguments(self, parser):
        parser.add_argument("--source", type=Path, default=Path("data/geo-source"))
        parser.add_argument("--download", action="store_true")
        parser.add_argument("--make-starter", action="store_true", help="Собрать встроенный компактный справочник.")

    def handle(self, *args, **options):
        directory = options["source"]
        dataset = "cities15000" if options["make_starter"] else "allCountries"
        try:
            if options["download"]:
                download_source(directory, dataset, self.stdout.write)
            if options["make_starter"]:
                make_starter(directory)
                return
            countries = list(country_rows(directory))
            rows = geonames_rows(directory, dataset, {c[0] for c in countries})
            count = store_catalog(countries, rows, self.stdout.write)
        except (OSError, BadZipFile, ValueError) as error:
            raise CommandError(f"Импорт прерван: {error}") from error
        self.stdout.write(self.style.SUCCESS(f"Импортировано мест: {count:,}."))
