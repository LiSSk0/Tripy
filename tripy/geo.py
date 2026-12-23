import csv
import gzip
import io
import re
import shutil
import unicodedata
from itertools import islice
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZipFile

from babel import Locale
from django.db import transaction

from .models import Country, Place

BASE_URL = "https://download.geonames.org/export/dump/"
STARTER = Path(__file__).with_name("catalog")
SEPARATORS = re.compile(r"[\s\-‐‑‒–—―]+")


def search_key(value):
    normalized = unicodedata.normalize("NFKD", value.casefold())
    return SEPARATORS.sub(" ", "".join(c for c in normalized if not unicodedata.combining(c))).strip()


def places_for_query(query):
    from django.db.models import Q

    start = search_key(query)
    if not start:
        return Place.objects.none()
    end = start + chr(0x10FFFF)
    return Place.objects.filter(
        Q(name_key__gte=start, name_key__lt=end)
        | Q(local_key__gte=start, local_key__lt=end)
        | Q(ascii_key__gte=start, ascii_key__lt=end)
    )


def download_source(directory, dataset, report):
    directory.mkdir(parents=True, exist_ok=True)
    for subpath in ("countryInfo.txt", "admin1CodesASCII.txt", "alternateNamesV2.zip", f"{dataset}.zip"):
        target = directory / subpath
        if target.exists():
            continue
        report(f"Скачивается {target.name}…")
        partial = target.with_suffix(target.suffix + ".part")
        with urlopen(BASE_URL + subpath, timeout=60) as response, partial.open("wb") as file:
            shutil.copyfileobj(response, file, length=1024 * 1024)
        partial.replace(target)


def country_rows(directory):
    names = Locale("ru").territories
    with (directory / "countryInfo.txt").open(encoding="utf-8-sig") as file:
        for line in file:
            if line.startswith("#") or not line.strip():
                continue
            row = line.split("\t")
            english = row[4].strip()
            yield row[0], names.get(row[0], english), english


def russian_names(path):
    names = {}
    with ZipFile(path) as archive, archive.open("alternateNamesV2.txt") as file:
        for line in file:
            _, object_id, language, remainder = line.split(b"\t", 3)
            if language != b"ru":
                continue
            fields = remainder.rstrip(b"\r\n").split(b"\t")
            # GeoNames flags preferred, short, colloquial and historic.
            if len(fields) < 5 or fields[3] or fields[4]:
                continue
            place_id = int(object_id)
            rank = 2 if fields[1] else int(not fields[2])
            existing = names.get(place_id)
            if existing is None or rank > existing[0]:
                names[place_id] = (rank, fields[0].decode("utf-8"))
    return {place_id: entry[1] for place_id, entry in names.items()}


def geonames_rows(directory, dataset, countries):
    with (directory / "admin1CodesASCII.txt").open(encoding="utf-8") as file:
        regions = {code: name for code, name, *_ in csv.reader(file, delimiter="\t")}
    russian = russian_names(directory / "alternateNamesV2.zip")
    with ZipFile(directory / f"{dataset}.zip") as archive, archive.open(f"{dataset}.txt") as file:
        for line in file:
            # Skip non-settlements without decoding their long multilingual alias lists.
            fields = line.split(b"\t", 9)
            if fields[6] != b"P":
                continue
            code = fields[8].decode("ascii")
            if code not in countries:
                continue
            tail = fields[9].split(b"\t", 6)
            place_id = int(fields[0])
            native = fields[1].decode("utf-8")[:200]
            translated = russian.get(place_id, native)[:200]
            ascii_name = fields[2].decode("utf-8")[:200]
            region = regions.get(f'{code}.{tail[1].decode("utf-8")}', "")[:200]
            timezone = tail[6].rsplit(b"\t", 2)[1].decode("ascii") or None
            yield place_id, code, translated, native, ascii_name, region, int(tail[5] or b"0"), timezone


def geonames_timezones(path):
    with ZipFile(path) as archive, archive.open(f"{path.stem}.txt") as file:
        for line in file:
            fields = line.split(b"\t", 7)
            if fields[6] != b"P":
                continue
            timezone = fields[7].rsplit(b"\t", 2)[1]
            if timezone:
                yield int(fields[0]), timezone.decode("ascii")


def make_starter(directory):
    STARTER.mkdir(exist_ok=True)
    countries = list(country_rows(directory))
    with (STARTER / "countries.tsv").open("w", encoding="utf-8", newline="") as file:
        csv.writer(file, delimiter="\t", lineterminator="\n").writerows(countries)
    with (STARTER / "places.tsv.gz").open("wb") as output:
        with gzip.GzipFile(fileobj=output, mode="wb", mtime=0) as archive:
            with io.TextIOWrapper(archive, encoding="utf-8", newline="") as file:
                rows = geonames_rows(directory, "cities15000", {c[0] for c in countries})
                csv.writer(file, delimiter="\t", lineterminator="\n").writerows(rows)


@transaction.atomic
def store_catalog(countries, rows, report=None):
    Country.objects.bulk_create(
        [Country(code=code, name=name, name_en=english) for code, name, english in countries],
        update_conflicts=True, update_fields=["name", "name_en"], unique_fields=["code"],
    )
    pending = iter(rows)
    count = 0
    while batch := list(islice(pending, 5000)):
        places = []
        for place_id, code, name, native, ascii_name, region, population, timezone in batch:
            key = search_key(name)
            local = search_key(native) if native != name else key
            places.append(Place(
                geonames_id=int(place_id), country_id=code, name=name,
                local_name=native if native != name else "", region=region, population=int(population),
                name_key=key, local_key=local, ascii_key=search_key(ascii_name) if ascii_name != native else local,
                timezone_name=timezone or None,
            ))
        Place.objects.bulk_create(
            places, update_conflicts=True, unique_fields=["geonames_id"],
            update_fields=[
                "country", "name", "local_name", "region", "population", "name_key", "local_key", "ascii_key",
                "timezone_name",
            ],
        )
        count += len(places)
        if report and count % 250000 == 0:
            report(f"Обработано {count:,} мест…")
    return count
