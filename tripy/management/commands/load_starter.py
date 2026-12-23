import csv
import gzip

from django.core.management.base import BaseCommand

from tripy.geo import STARTER, store_catalog
from tripy.models import Country


class Command(BaseCommand):
    help = "Загружает встроенный справочник при первом запуске."

    def handle(self, *args, **options):
        if Country.objects.exists():
            return
        with (STARTER / "countries.tsv").open(encoding="utf-8", newline="") as countries:
            with gzip.open(STARTER / "places.tsv.gz", "rt", encoding="utf-8", newline="") as places:
                count = store_catalog(
                    list(csv.reader(countries, delimiter="\t")), csv.reader(places, delimiter="\t"),
                )
        if options["verbosity"]:
            self.stdout.write(f"Стартовый справочник готов. Мест: {count}.")
