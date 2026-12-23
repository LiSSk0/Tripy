from django.db import models
from django.db.models import Q


def clock_minute(day, time, offset):
    if day is not None and time is not None:
        return day.toordinal() * 1440 + time.hour * 60 + time.minute - offset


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
    timezone_name = models.CharField("Часовой пояс", max_length=64, null=True, blank=True)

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
    departure_time = models.TimeField("Время отправления", null=True, blank=True)
    transfer_arrival = models.DateField("Дата прибытия", null=True, blank=True)
    arrival_time = models.TimeField("Время прибытия", null=True, blank=True)
    departure_offset = models.SmallIntegerField(default=0)
    arrival_offset = models.SmallIntegerField(default=0)
    departure_offset_manual = models.BooleanField(default=True)
    arrival_offset_manual = models.BooleanField(default=True)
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
            models.CheckConstraint(
                condition=Q(departure_time__isnull=True, transfer_arrival__isnull=True, arrival_time__isnull=True)
                | (~Q(transport="") & Q(departure__isnull=False, departure_time__isnull=False,
                                         transfer_arrival__isnull=False, arrival_time__isnull=False)),
                name="complete_transfer_clock",
            ),
            models.CheckConstraint(
                condition=Q(transfer_arrival__isnull=True) | Q(has_visit=False)
                | Q(arrival__isnull=False, arrival=models.F("transfer_arrival")),
                name="stay_begins_at_transfer_arrival",
            ),
        ]

    @property
    def route_dates(self):
        return [day for day in (self.departure, self.transfer_arrival, self.arrival, self.leaving) if day]

    @property
    def departure_minute(self):
        return clock_minute(self.departure, self.departure_time, self.departure_offset)

    @property
    def arrival_minute(self):
        return clock_minute(self.transfer_arrival, self.arrival_time, self.arrival_offset)

    @property
    def travel_minutes(self):
        if self.departure_minute is not None and self.arrival_minute is not None:
            return self.arrival_minute - self.departure_minute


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
