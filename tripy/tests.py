import sqlite3
from contextlib import closing
from datetime import date, timedelta
from functools import partial
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse
from PIL import Image

from .backups import write_backup
from .models import Asset, Country, Expense, Place, Step, Trip
from .restore import staged_connection


class BackupTests(TransactionTestCase):
    def test_download_copies_trip_and_attachments_and_cleans_up_temporary_file(self):
        country = Country.objects.create(code="RU", name="Россия", name_en="Russia")
        place = Place.objects.create(country=country, name="Казань", name_key="казань")
        trip = Trip.objects.create(title="Выходные")
        step = Step.objects.create(
            trip=trip, position=1, destination=place, origin=place, transport=Step.Transport.TRAIN,
        )
        attachments = [("photo", b"test-photo"), ("ticket", b"test-ticket")]
        Asset.objects.bulk_create([
            Asset(step=step, kind=kind, filename=kind, payload=payload) for kind, payload in attachments
        ])

        client = Client(enforce_csrf_checks=True)
        url = reverse("backup_download")
        self.assertEqual(client.get(url).status_code, 405)
        self.assertEqual(client.post(url).status_code, 403)
        self.assertContains(client.get(reverse("index")), "Экспорт бэкапа")
        with TemporaryDirectory() as folder:
            snapshots = Path(folder) / "snapshots"
            snapshots.mkdir()
            with patch("tripy.backups.TemporaryDirectory", partial(TemporaryDirectory, dir=snapshots)):
                response = client.post(url, {"csrfmiddlewaretoken": client.cookies["csrftoken"].value})
            copy = Path(folder) / "download.sqlite3"
            with closing(response), copy.open("wb") as file:
                self.assertEqual(response.status_code, 200)
                self.assertRegex(response["Content-Disposition"], r'^attachment; filename="tripy_.*\.sqlite3"$')
                self.assertEqual(response["Cache-Control"], "private, no-store")
                self.assertEqual(len(list(snapshots.iterdir())), 1)
                for chunk in response.streaming_content:
                    file.write(chunk)
            self.assertFalse(list(snapshots.iterdir()))
            with closing(sqlite3.connect(copy)) as database:
                self.assertEqual(database.execute("PRAGMA quick_check").fetchone()[0], "ok")
                self.assertEqual(database.execute("SELECT title FROM tripy_trip").fetchone()[0], trip.title)
                self.assertEqual(database.execute("SELECT kind, payload FROM tripy_asset ORDER BY id").fetchall(), attachments)

    def test_restore_replaces_trips_with_the_uploaded_snapshot(self):
        country = Country.objects.create(code="RU", name="Россия", name_en="Russia")
        place = Place.objects.create(country=country, name="Казань", name_key="казань")
        trip = Trip.objects.create(title="Из копии")
        step = Step.objects.create(
            trip=trip, position=1, destination=place, origin=place, transport=Step.Transport.TRAIN,
        )
        Asset.objects.bulk_create([
            Asset(step=step, kind="photo", filename="photo.jpg", payload=b"restored-photo"),
            Asset(step=step, kind="ticket", filename="ticket.pdf", payload=b"restored-ticket"),
        ])

        with TemporaryDirectory() as folder:
            archive = Path(folder) / "download.sqlite3"
            write_backup(archive)
            Trip.objects.all().delete()
            Trip.objects.create(title="До восстановления")
            with archive.open("rb") as upload:
                response = self.client.post(reverse("backup_restore"), {"snapshot": upload, "confirmed": "on"})

            self.assertRedirects(response, reverse("index"))
            self.assertEqual(list(Trip.objects.values_list("title", flat=True)), ["Из копии"])
            self.assertEqual(list(Asset.objects.values_list("payload", flat=True)), [b"restored-photo", b"restored-ticket"])

    def test_export_prepares_a_download_and_consumes_its_link(self):
        Trip.objects.create(title="Экспорт из браузера")
        prepare = reverse("backup_prepare")
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(client.post(prepare).status_code, 403)
        client.get(reverse("index"))
        started = client.post(prepare, {"csrfmiddlewaretoken": client.cookies["csrftoken"].value})
        self.assertEqual(started.status_code, 202)
        urls = started.json()
        deadline = monotonic() + 10
        while True:
            status = client.get(urls["status"]).json()
            if status["phase"] not in ("copy", "check") or monotonic() >= deadline:
                break
            sleep(0.05)
        self.assertEqual(status["phase"], "ready")

        with TemporaryDirectory() as folder:
            snapshot = Path(folder) / "download.sqlite3"
            with closing(client.get(urls["download"])) as response:
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response["Cache-Control"], "private, no-store")
                snapshot.write_bytes(b"".join(response.streaming_content))
            with closing(sqlite3.connect(snapshot)) as database:
                self.assertEqual(database.execute("SELECT title FROM tripy_trip").fetchone()[0], "Экспорт из браузера")
        self.assertEqual(client.get(urls["download"]).status_code, 404)

    def test_restore_rejects_an_unrelated_sqlite_file_without_touching_trips(self):
        Trip.objects.create(title="Оставить")
        with TemporaryDirectory() as folder:
            archive = Path(folder) / "other.sqlite3"
            with closing(sqlite3.connect(archive)) as other:
                other.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
            with archive.open("rb") as upload:
                response = self.client.post(reverse("backup_restore"), {"snapshot": upload, "confirmed": "on"})
            self.assertContains(response, "Выбранный файл не является резервной копией Tripy.")
            self.assertEqual(Trip.objects.get().title, "Оставить")

    def test_restore_migrates_an_older_tripy_backup(self):
        with TemporaryDirectory() as folder:
            archive = Path(folder) / "legacy.sqlite3"
            with staged_connection(archive) as database:
                MigrationExecutor(database).migrate([("tripy", "0002_place_place_popularity_idx")])
                with database.cursor() as cursor:
                    cursor.execute("INSERT INTO tripy_trip (title, description, created_at) VALUES (%s, '', %s)", [
                        "Старая поездка", "2024-01-01 00:00:00",
                    ])
            with archive.open("rb") as upload:
                response = self.client.post(reverse("backup_restore"), {"snapshot": upload, "confirmed": "on"})
            self.assertRedirects(response, reverse("index"))
            self.assertEqual(Trip.objects.get().title, "Старая поездка")


class DirectoryTests(TestCase):
    def test_starter_search_finds_common_places_in_russian_and_original_names(self):
        call_command("load_starter", verbosity=0)
        for query, place_name in [("Санкт-Петербург", "Санкт-Петербург"), ("London", "Лондон"), ("стамбул", "Стамбул")]:
            with self.subTest(query=query):
                result = self.client.get(reverse("place_search"), {"q": query}).json()
                self.assertIn(place_name, {place["name"] for place in result["places"]})


class TripTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        country = Country.objects.create(code="RU", name="Россия", name_en="Russia")
        cls.city = Place.objects.create(country=country, name="Казань", name_key="казань", timezone_name="Europe/Moscow")
        cls.origin = Place.objects.create(country=country, name="Москва", name_key="москва", timezone_name="Europe/Moscow")
        cls.trip = Trip.objects.create(title="Выходные")

    def test_sixth_photo_leaves_existing_attachments_and_step_intact(self):
        step = Step.objects.create(trip=self.trip, position=1, destination=self.city)
        Asset.objects.bulk_create([
            Asset(step=step, kind=Asset.Kind.PHOTO, filename=f"{i}.jpg", payload=b"existing") for i in range(5)
        ])
        photo = BytesIO()
        Image.new("RGB", (10, 10), "green").save(photo, "JPEG")
        response = self.client.post(reverse("step_edit", args=[self.trip.pk, step.pk]), {
            "destination": self.city.pk,
            "arrival": "2025-02-01",
            "leaving": "2025-02-01",
            "note": "Новое описание",
            "photos": SimpleUploadedFile("sixth.jpg", photo.getvalue(), content_type="image/jpeg"),
        })
        self.assertContains(response, "Можно сохранить до 5 фотографий")
        step.refresh_from_db()
        self.assertEqual(step.note, "")
        self.assertEqual(step.assets.count(), 5)

    def test_country_visits_include_future_stops_and_deduplicate_by_trip(self):
        past = date.today() - timedelta(days=1)
        future = date.today() + timedelta(days=1)
        Step.objects.bulk_create([
            Step(trip=self.trip, position=1, destination=self.city, arrival=past),
            Step(trip=self.trip, position=2, destination=self.city, arrival=past),
            Step(trip=self.trip, position=3, destination=self.origin, arrival=future),
            Step(trip=self.trip, position=4, destination=self.origin, origin=self.city,
                 has_visit=False, transport=Step.Transport.TRAIN, departure=past),
        ])
        response = self.client.get(reverse("statistics"))
        self.assertEqual(response.context["countries"][0]["count"], 1)
        self.assertEqual(response.context["country_count"], 1)
        self.assertEqual(response.context["city_count"], 2)
        regions = {item["code"]: item for item in response.context["map_regions"]}
        self.assertTrue(regions["RU"]["visited"])
        self.assertEqual(regions["RU"]["visits"], 1)
        self.assertFalse(regions["GB"]["visited"])
        self.assertEqual(regions["GB"]["visits"], 0)

    def test_year_filter_includes_trips_that_cross_new_year(self):
        self.trip.start_date = date(2024, 12, 31)
        self.trip.end_date = date(2025, 1, 1)
        self.trip.save()
        for year in (2024, 2025):
            with self.subTest(year=year):
                response = self.client.get(reverse("index"), {"year": year})
                self.assertEqual(response.context["trips"], [self.trip])

    def test_overnight_transfer_sets_stay_date_and_uses_both_utc_offsets(self):
        response = self.client.post(reverse("step_add", args=[self.trip.pk]), {
            "transport": "train", "origin": self.origin.pk, "destination": self.city.pk,
            "departure": "2025-02-01", "departure_time": "23:00", "departure_offset": "180",
            "transfer_arrival": "2025-02-02", "arrival_time": "03:30", "arrival_offset": "240",
            "arrival": "2025-02-01", "leaving": "2025-02-03",
        })
        self.assertEqual(response.status_code, 302)
        step = self.trip.steps.get()
        self.assertEqual(step.arrival, date(2025, 2, 2))
        self.assertEqual(step.travel_minutes, 210)
        self.assertContains(self.client.get(reverse("trip", args=[self.trip.pk])), "3 ч 30 мин")

    def test_transfer_allows_a_missing_time_and_rejects_an_earlier_arrival(self):
        data = {
            "transport": "bus", "origin": self.origin.pk, "destination": self.city.pk,
            "departure": "2025-02-01", "transfer_arrival": "2025-02-01", "departure_time": "10:00",
        }
        url = reverse("transfer_add", args=[self.trip.pk])
        self.assertEqual(self.client.post(url, data).status_code, 302)
        step = self.trip.steps.get()
        self.assertIsNone(step.travel_minutes)
        self.assertNotContains(self.client.get(reverse("trip", args=[self.trip.pk])), "transfer-duration")
        data["arrival_time"] = "09:00"
        edit = reverse("step_edit", args=[self.trip.pk, step.pk])
        self.assertContains(self.client.post(edit, data), "Прибытие должно быть в момент отправления или позже.")

    def test_gmt_offsets_stay_fixed_for_a_place_on_different_dates(self):
        country = Country.objects.create(code="GB", name="Великобритания", name_en="United Kingdom")
        london = Place.objects.create(country=country, name="Лондон", name_key="лондон", gmt_offset=0)
        for day in ("2026-01-19", "2026-07-19"):
            trip = Trip.objects.create(title="Лондон")
            response = self.client.post(reverse("transfer_add", args=[trip.pk]), {
                "transport": "plane", "origin": self.origin.pk, "destination": london.pk,
                "departure": day, "departure_time": "12:00", "transfer_arrival": day, "arrival_time": "15:00",
            })
            self.assertEqual(response.status_code, 302)
            step = trip.steps.get()
            self.assertEqual((step.departure_offset, step.arrival_offset), (180, 0))
            self.assertEqual(step.travel_minutes, 360)

    def test_manual_places_need_a_timezone(self):
        url = reverse("place_add")
        data = {"country": "RU", "name": "Пункт маршрута"}
        self.assertEqual(self.client.post(url, data).status_code, 200)
        self.assertFalse(Place.objects.filter(name=data["name"]).exists())
        response = self.client.post(url, {**data, "gmt_offset": "300"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Place.objects.get(name=data["name"]).gmt_offset, 300)

    def test_switching_new_stop_to_transfer_and_deriving_trip_dates(self):
        self.trip.start_date = self.trip.end_date = date(2024, 1, 1)
        self.trip.save()
        response = self.client.post(reverse("step_add", args=[self.trip.pk]), {
            "step_kind": "transfer", "transport": "train", "origin": self.origin.pk, "destination": self.city.pk,
            "departure": "2025-02-01", "transfer_arrival": "2025-02-02", "note": "Скрытая заметка",
        })
        self.assertEqual(response.status_code, 302)
        step = self.trip.steps.get()
        self.assertFalse(step.has_visit)
        self.assertEqual(step.note, "")
        shown = self.client.get(reverse("trip", args=[self.trip.pk])).context["trip"]
        self.assertEqual((shown.start, shown.end), (date(2025, 2, 1), date(2025, 2, 2)))

    def test_switching_new_transfer_to_stop_keeps_the_stay_dates(self):
        response = self.client.post(reverse("transfer_add", args=[self.trip.pk]), {
            "step_kind": "visit", "transport": "train", "origin": self.origin.pk, "destination": self.city.pk,
            "departure": "2025-02-01", "transfer_arrival": "2025-02-02", "leaving": "2025-02-03",
            "note": "Прогуляться после прибытия",
        })
        self.assertEqual(response.status_code, 302)
        step = self.trip.steps.get()
        self.assertTrue(step.has_visit)
        self.assertEqual((step.arrival, step.leaving), (date(2025, 2, 2), date(2025, 2, 3)))

    def test_several_home_countries_are_marked_even_without_visits(self):
        Country.objects.create(code="BY", name="Беларусь", name_en="Belarus")
        for code in ("RU", "BY"):
            self.assertEqual(self.client.post(reverse("set_home_country"), {"code": code}).status_code, 302)
        response = self.client.get(reverse("statistics"))
        homes = {item["code"] for item in response.context["map_regions"] if item["home"]}
        self.assertEqual(homes, {"RU", "BY"})
        self.assertEqual(response.context["countries"], [])

    def test_stay_dates_and_route_order_are_required(self):
        Step.objects.create(
            trip=self.trip, position=1, destination=self.origin,
            arrival=date(2025, 2, 3), leaving=date(2025, 2, 5),
        )
        url = reverse("step_add", args=[self.trip.pk])
        self.assertContains(self.client.post(url, {"destination": self.city.pk}), "Укажите начало пребывания.")
        response = self.client.post(url, {
            "destination": self.city.pk, "arrival": "2025-02-04", "leaving": "2025-02-06",
        })
        self.assertContains(response, "Этот этап начинается раньше, чем заканчивается предыдущий.")

    def test_budget_changes_only_the_requested_row(self):
        kept = Expense.objects.create(trip=self.trip, title="Билет", kopecks=50000)
        removed = Expense.objects.create(trip=self.trip, title="Отель", kopecks=100000)
        edit = reverse("expense_edit", args=[self.trip.pk, kept.pk])
        add = reverse("expense_add", args=[self.trip.pk])
        delete = reverse("expense_delete", args=[self.trip.pk, removed.pk])
        options = {"headers": {"Accept": "application/json"}}
        invalid = self.client.post(edit, {"title": "Билеты", "amount": "нет"}, **options)
        self.assertEqual(invalid.status_code, 400)
        response = self.client.post(edit, {"title": "Билеты", "amount": "500,30"}, **options)
        self.assertContains(response, "500,30")
        self.assertEqual(self.trip.expenses.get(pk=removed.pk).kopecks, 100000)
        self.assertEqual(self.client.post(add, {"title": "Кофе", "amount": "150,20"}, **options).status_code, 200)
        self.assertEqual(self.client.post(delete, **options).status_code, 200)
        self.assertEqual(
            list(self.trip.expenses.order_by("pk").values_list("title", "kopecks")),
            [("Билеты", 50030), ("Кофе", 15020)],
        )

    def test_month_chart_counts_each_trip_in_its_start_month(self):
        for day in (date(2080, 1, 3), date(2080, 1, 31), date(2080, 3, 5), date(2081, 1, 1)):
            Trip.objects.create(title="Поездка", start_date=day)
        response = self.client.get(reverse("statistics"), {"year": "2080"})
        self.assertEqual(response.context["trip_count"], 5)
        self.assertEqual([month["count"] for month in response.context["months"]], [2, 0, 1] + [0] * 9)
