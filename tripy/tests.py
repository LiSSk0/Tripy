from datetime import date, timedelta
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from PIL import Image

from .models import Asset, Country, Place, Step, Trip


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
        cls.city = Place.objects.create(country=country, name="Казань", name_key="казань")
        cls.origin = Place.objects.create(country=country, name="Москва", name_key="москва")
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
            "note": "Новое описание",
            "photos": SimpleUploadedFile("sixth.jpg", photo.getvalue(), content_type="image/jpeg"),
        })
        self.assertContains(response, "Можно сохранить до 5 фотографий")
        step.refresh_from_db()
        self.assertEqual(step.note, "")
        self.assertEqual(step.assets.count(), 5)

    def test_country_visits_ignore_future_stops_and_deduplicate_by_trip(self):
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
        self.assertEqual(response.context["visit_count"], 1)
        self.assertEqual(response.context["stop_count"], 2)
        self.assertEqual(len(response.context["cities"]), 1)

    def test_year_filter_includes_trips_that_cross_new_year(self):
        self.trip.start_date = date(2024, 12, 31)
        self.trip.end_date = date(2025, 1, 1)
        self.trip.save()
        for year in (2024, 2025):
            with self.subTest(year=year):
                response = self.client.get(reverse("index"), {"year": year})
                self.assertEqual(response.context["trips"], [self.trip])
