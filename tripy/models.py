from django.db import models
from django.db.models import Q


class Country(models.Model):
    code = models.CharField(max_length=2, primary_key=True)
    name = models.CharField(max_length=150)
    name_en = models.CharField(max_length=150)

    def __str__(self):
        return self.name


class Place(models.Model):
    country = models.ForeignKey(Country, on_delete=models.PROTECT, related_name="places")
    name = models.CharField(max_length=200)
    local_name = models.CharField(max_length=200, blank=True)
    region = models.CharField(max_length=200, blank=True)
    name_key = models.CharField(max_length=250, db_index=True)
    local_key = models.CharField(max_length=250, db_index=True)
    ascii_key = models.CharField(max_length=250, db_index=True)
    geonames_id = models.PositiveIntegerField(unique=True, null=True, blank=True)
    population = models.PositiveBigIntegerField(default=0)

    class Meta:
        indexes = [models.Index(fields=["-population", "id"], name="place_popularity_idx")]
        constraints = [
            models.UniqueConstraint(
                fields=["country", "name_key", "region"],
                condition=Q(geonames_id__isnull=True),
                name="unique_manual_place",
            ),
        ]

    def __str__(self):
        return self.name


class Trip(models.Model):
    title = models.CharField("Название поездки", max_length=150)
    description = models.TextField("Описание", blank=True)
    start_date = models.DateField("Начало поездки", null=True, blank=True)
    end_date = models.DateField("Конец поездки", null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(end_date__isnull=True) | Q(start_date__isnull=False, end_date__gte=models.F("start_date")),
                name="trip_dates_in_order",
            ),
        ]


class Step(models.Model):
    class Transport(models.TextChoices):
        PLANE = "plane", "Самолёт"
        TRAIN = "train", "Поезд"
        CAR = "car", "Авто"
        SHIP = "ship", "Корабль"
        BUS = "bus", "Автобус"
        BIKE = "bike", "Велосипед"

    trip = models.ForeignKey(Trip, on_delete=models.CASCADE, related_name="steps")
    position = models.PositiveIntegerField()
    has_visit = models.BooleanField(default=True)
    transport = models.CharField("Транспорт", max_length=10, choices=Transport.choices, blank=True)
    origin = models.ForeignKey(
        Place, on_delete=models.PROTECT, related_name="+", null=True, blank=True, verbose_name="Откуда",
    )
    destination = models.ForeignKey(Place, on_delete=models.PROTECT, related_name="+", verbose_name="Место назначения")
    departure = models.DateField("Дата отправления", null=True, blank=True)
    arrival = models.DateField("Начало пребывания", null=True, blank=True)
    leaving = models.DateField("Конец пребывания", null=True, blank=True)
    note = models.TextField("Заметка", blank=True)

    class Meta:
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(fields=["trip", "position"], name="unique_step_position"),
            models.CheckConstraint(
                condition=Q(leaving__isnull=True) | Q(arrival__isnull=False, leaving__gte=models.F("arrival")),
                name="stay_dates_in_order",
            ),
            models.CheckConstraint(
                condition=Q(transport="", origin__isnull=True, departure__isnull=True, has_visit=True)
                | (~Q(transport="") & Q(origin__isnull=False)),
                name="step_transport_needs_origin",
            ),
            models.CheckConstraint(
                condition=Q(has_visit=True) | Q(arrival__isnull=True, leaving__isnull=True, note=""),
                name="transit_without_a_stay",
            ),
        ]


class Expense(models.Model):
    trip = models.ForeignKey(Trip, on_delete=models.CASCADE, related_name="expenses")
    title = models.CharField("Название траты", max_length=120)
    kopecks = models.PositiveBigIntegerField()


class Asset(models.Model):
    class Kind(models.TextChoices):
        COVER = "cover"
        TICKET = "ticket"
        PHOTO = "photo"
        FILE = "file"

    trip = models.ForeignKey(Trip, on_delete=models.CASCADE, related_name="assets", null=True, blank=True)
    step = models.ForeignKey(Step, on_delete=models.CASCADE, related_name="assets", null=True, blank=True)
    kind = models.CharField(max_length=8, choices=Kind.choices)
    filename = models.CharField(max_length=255)
    payload = models.BinaryField()

    class Meta:
        ordering = ["id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(kind="cover", trip__isnull=False, step__isnull=True)
                | Q(kind__in=["ticket", "photo", "file"], trip__isnull=True, step__isnull=False),
                name="asset_parent_matches_kind",
            ),
            models.UniqueConstraint(fields=["trip"], condition=Q(kind="cover"), name="one_trip_cover"),
            models.UniqueConstraint(fields=["step"], condition=Q(kind="ticket"), name="one_step_ticket"),
        ]
