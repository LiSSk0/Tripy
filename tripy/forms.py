from datetime import datetime, timezone
from decimal import Decimal
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from babel.dates import get_timezone_location
from django import forms
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator
from django.db.models import Q
from PIL import Image, ImageOps, UnidentifiedImageError
from pillow_heif import register_heif_opener

from .geo import search_key
from .models import Asset, Country, Expense, Place, Step, Trip, clock_minute

register_heif_opener()
MAX_PHOTOS = 5
MAX_FILE_SIZE = 12 * 1024 * 1024
PHOTO_TYPES = ".jpg,.jpeg,.png,.webp,.heic,.heif"


class RestoreForm(forms.Form):
    snapshot = forms.FileField(
        label="Файл резервной копии",
        widget=forms.ClearableFileInput(attrs={"accept": ".sqlite3"}),
        validators=[FileExtensionValidator(["sqlite3"])],
    )
    confirmed = forms.BooleanField(label="Подтверждаю замену текущих данных")


class DateInput(forms.DateInput):
    input_type = "date"

    def __init__(self):
        super().__init__(format="%Y-%m-%d")


class TimeInput(forms.TimeInput):
    input_type = "time"

    def __init__(self):
        super().__init__(format="%H:%M")


def offset_choices():
    for offset in range(-720, 841, 15):
        hours, minutes = divmod(abs(offset), 60)
        sign = "−" if offset < 0 else "+"
        yield offset, f"UTC{sign}{hours:02}:{minutes:02}"



class PlaceInput(forms.HiddenInput):
    is_hidden = False
    template_name = "tripy/place_input.html"

    def id_for_label(self, id_):
        return f"{id_}_search"

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        place = Place.objects.select_related("country").filter(pk=value).first() if str(value).isdigit() else None
        context["widget"]["selected"] = place_label(place) if place else ""
        context["widget"]["missing"] = bool(value and not place)
        context["widget"]["invalid"] = context["widget"]["attrs"].get("aria-invalid")
        context["widget"]["timezone_name"] = place.timezone_name if place else ""
        return context


def place_label(place):
    return " · ".join(dict.fromkeys(filter(None, (place.name, place.region, place.country.name))))


@lru_cache(maxsize=1)
def timezone_choices():
    choices = [(key, f"{get_timezone_location(ZoneInfo(key), locale='ru', return_city=True)} · {key}")
               for key in available_timezones() if "/" in key and not key.startswith(("posix/", "right/"))]
    return [("", "Выберите часовой пояс"), ("UTC", "UTC"), *sorted(choices, key=lambda pair: pair[1])]


def local_utc_offset(place, day, time):
    try:
        zone = ZoneInfo(place.timezone_name) if place.timezone_name else None
    except ZoneInfoNotFoundError:
        zone = None
    if zone is None:
        raise ValidationError("Для этого места часовой пояс неизвестен. Выберите смещение UTC вручную.")
    wall_time = datetime.combine(day, time)
    offsets = set()
    for fold in (0, 1):
        candidate = wall_time.replace(tzinfo=zone, fold=fold)
        try:
            local = candidate.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None)
        except OverflowError as error:
            raise ValidationError("Для этой даты выберите смещение UTC вручную.") from error
        if local == wall_time:
            offsets.add(int(candidate.utcoffset().total_seconds() // 60))
    if not offsets:
        raise ValidationError("Этого местного времени нет из-за перевода часов. Проверьте указанное время.")
    if len(offsets) != 1:
        raise ValidationError("Это местное время повторяется при переводе часов. Выберите смещение UTC вручную.")
    return offsets.pop()


class LimitedFileField(forms.FileField):
    def clean(self, data, initial=None):
        uploaded = super().clean(data, initial)
        if uploaded and uploaded.size > MAX_FILE_SIZE:
            raise ValidationError("Размер одного файла должен быть не больше 12 МБ.")
        return uploaded


class FilesInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class FilesField(LimitedFileField):
    widget = FilesInput

    def clean(self, data, initial=None):
        clean_file = super().clean
        return [clean_file(file, initial) for file in data or []]


def photo_asset(uploaded):
    try:
        with Image.open(uploaded, formats=("JPEG", "PNG", "WEBP", "HEIF")) as original:
            if original.width * original.height > 60_000_000:
                raise ValidationError("Допустимое разрешение фотографии — до 60 мегапикселей.")
            if original.format == "HEIF":
                # libheif already applies the container's orientation.
                picture = original.copy()
            else:
                picture = ImageOps.exif_transpose(original)
            picture.thumbnail((2000, 2000), Image.Resampling.LANCZOS)
            if "A" in picture.getbands() or "transparency" in picture.info:
                layer = picture.convert("RGBA")
                picture = Image.new("RGB", layer.size, "#f7f6f1")
                picture.paste(layer, mask=layer.getchannel("A"))
            output = BytesIO()
            picture.convert("RGB").save(output, "JPEG", quality=88, optimize=True)
    except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError) as error:
        raise ValidationError("Не удалось открыть фото. Загрузите файл JPEG, PNG, WebP или HEIC.") from error
    return Asset(filename=f"{Path(uploaded.name).stem[:245]}.jpg", payload=output.getvalue())


def file_asset(uploaded, kind):
    return Asset(filename=uploaded.name[:255], payload=uploaded.read(), kind=kind)


class TripForm(forms.ModelForm):
    start_date = forms.DateField(label="Начало поездки", widget=DateInput())
    end_date = forms.DateField(label="Конец поездки", widget=DateInput())
    cover = LimitedFileField(
        label="Обложка", required=False,
        widget=forms.ClearableFileInput(attrs={"accept": PHOTO_TYPES}),
        help_text="JPEG, PNG, WebP или HEIC, до 12 МБ. Можно использовать первое фото из маршрута.",
    )

    class Meta:
        model = Trip
        fields = ["title", "description", "start_date", "end_date"]
        widgets = {
            "title": forms.TextInput(attrs={"placeholder": "Например, выходные в Казани"}),
            "description": forms.Textarea(attrs={"rows": 4, "placeholder": "Что хочется запомнить или запланировать?"}),
        }

    def clean_end_date(self):
        end = self.cleaned_data["end_date"]
        start = self.cleaned_data.get("start_date")
        if end and (not start or end < start):
            raise ValidationError("Конец поездки должен быть в день её начала или позже.")
        return end

    def clean_cover(self):
        uploaded = self.cleaned_data["cover"]
        return photo_asset(uploaded) if uploaded else None


class StepForm(forms.ModelForm):
    departure_offset = forms.TypedChoiceField(
        label="Часовой пояс отправления", choices=[("", "Авто по месту"), *offset_choices()],
        coerce=int, empty_value=None, required=False,
    )
    arrival_offset = forms.TypedChoiceField(
        label="Часовой пояс прибытия", choices=[("", "Авто по месту"), *offset_choices()],
        coerce=int, empty_value=None, required=False,
    )
    ticket = LimitedFileField(label="Билет или бронирование", required=False, help_text="До 12 МБ.")
    photos = FilesField(
        label="Фото", required=False,
        widget=FilesInput(attrs={"accept": PHOTO_TYPES}),
        help_text="До 5 фотографий на остановку. Один файл до 12 МБ.",
    )
    documents = FilesField(label="Дополнительные файлы", required=False, help_text="До 12 МБ на файл.")

    class Meta:
        model = Step
        fields = [
            "transport", "origin", "destination", "departure", "departure_time", "transfer_arrival", "arrival_time",
            "departure_offset", "arrival_offset", "arrival", "leaving", "note",
        ]
        widgets = {
            "origin": PlaceInput(), "destination": PlaceInput(),
            "transport": forms.RadioSelect(),
            "departure": DateInput(), "arrival": DateInput(), "leaving": DateInput(),
            "transfer_arrival": DateInput(), "departure_time": TimeInput(), "arrival_time": TimeInput(),
            "note": forms.Textarea(attrs={"rows": 3, "maxlength": 2000, "placeholder": "Адрес, планы или впечатления"}),
        }

    def __init__(self, *args, has_visit=True, previous=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.has_visit = has_visit
        for field in ("departure_offset", "arrival_offset"):
            if not self.instance.pk or not getattr(self.instance, f"{field}_manual"):
                self.initial[field] = ""
        self.fields["destination"].error_messages["required"] = "Выберите место назначения из списка."
        optional_choice = [("", "Без переезда")] if has_visit else []
        self.fields["transport"].choices = [*optional_choice, *Step.Transport.choices]
        if has_visit:
            self.fields["leaving"].required = True
            if self.instance.transport and not self.instance.transfer_arrival:
                self.initial["transfer_arrival"] = self.instance.arrival
        else:
            self.fields["transport"].required = True
            for name in ("arrival", "leaving", "note", "photos", "documents"):
                self.fields.pop(name)
        if previous and not self.instance.pk:
            self.initial.setdefault("origin", previous.destination_id)

    def clean_note(self):
        note = self.cleaned_data["note"]
        if len(note) > 2000:
            raise ValidationError("Заметка может содержать до 2 000 символов.")
        return note

    def clean_photos(self):
        uploads = self.cleaned_data["photos"]
        if len(uploads) > MAX_PHOTOS:
            raise ValidationError("На одной остановке можно сохранить до 5 фотографий.")
        return [photo_asset(uploaded) for uploaded in uploads]

    def clean(self):
        cleaned = super().clean()
        transport = cleaned.get("transport")
        if transport and not cleaned.get("origin") and "origin" not in self.errors:
            self.add_error("origin", "Выберите место отправления из списка.")
        if transport:
            for name in ("departure", "departure_time", "transfer_arrival", "arrival_time"):
                if cleaned.get(name) is None and name not in self.errors:
                    self.add_error(name, "Заполните это поле.")
            for offset, day, time, place in (
                ("departure_offset", "departure", "departure_time", "origin"),
                ("arrival_offset", "transfer_arrival", "arrival_time", "destination"),
            ):
                if self.errors.keys() & {offset, day, time, place}:
                    continue
                manual = cleaned[offset] is not None
                setattr(self.instance, f"{offset}_manual", manual)
                if not manual:
                    try:
                        cleaned[offset] = local_utc_offset(cleaned[place], cleaned[day], cleaned[time])
                    except ValidationError as error:
                        self.add_error(offset, error)
            if not (self.errors.keys() & {"departure", "departure_time", "transfer_arrival", "arrival_time",
                                         "departure_offset", "arrival_offset", "origin", "destination"}):
                departure = clock_minute(cleaned["departure"], cleaned["departure_time"], cleaned["departure_offset"])
                arrival = clock_minute(cleaned["transfer_arrival"], cleaned["arrival_time"], cleaned["arrival_offset"])
                if arrival < departure:
                    self.add_error("arrival_time", "Прибытие должно быть в момент отправления или позже.")
            if self.instance.has_visit:
                cleaned["arrival"] = cleaned.get("transfer_arrival")
        else:
            for name in ("origin", "departure", "departure_time", "transfer_arrival", "arrival_time"):
                cleaned[name] = None
            cleaned["departure_offset"] = cleaned["arrival_offset"] = 0
            self.instance.departure_offset_manual = self.instance.arrival_offset_manual = False
            if cleaned.get("ticket"):
                self.add_error("ticket", "Для билета выберите транспорт.")
            if self.instance.has_visit and not cleaned.get("arrival") and "arrival" not in self.errors:
                self.add_error("arrival", "Укажите начало пребывания.")
        start, end = cleaned.get("arrival"), cleaned.get("leaving")
        if start and end and end < start:
            self.add_error("leaving", "Конец пребывания должен быть в день прибытия или позже.")
        return cleaned


class ExpenseForm(forms.ModelForm):
    amount = forms.DecimalField(
        label="Стоимость, ₽", decimal_places=2, min_value=Decimal("0"), max_digits=12, localize=True,
        widget=forms.TextInput(attrs={"inputmode": "decimal", "placeholder": "0,00", "aria-label": "Стоимость, ₽"}),
    )

    class Meta:
        model = Expense
        fields = ["title"]
        widgets = {"title": forms.TextInput(attrs={"placeholder": "Название траты", "aria-label": "Название траты"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.initial["amount"] = Decimal(self.instance.kopecks) / 100

    def save(self, commit=True):
        self.instance.kopecks = int(self.cleaned_data["amount"] * 100)
        return super().save(commit=commit)


class PlaceForm(forms.ModelForm):
    timezone_name = forms.ChoiceField(
        label="Часовой пояс", choices=timezone_choices,
        help_text="Выберите пояс по ближайшему городу с тем же местным временем.",
    )

    class Meta:
        model = Place
        fields = ["country", "name", "region", "timezone_name"]
        labels = {"country": "Страна", "name": "Название места", "region": "Регион"}
        help_texts = {"region": "Необязательно. Поможет отличать места с одинаковыми названиями."}
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": "Город, деревня или другое место"}),
            "region": forms.TextInput(attrs={"placeholder": "Область, край или район"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["country"].queryset = sorted_countries()

    def clean(self):
        cleaned = super().clean()
        country, name, region = (cleaned.get(field) for field in ("country", "name", "region"))
        if country and name:
            self.instance.name_key = search_key(name)
            if Place.objects.filter(country=country, name_key=self.instance.name_key).exclude(pk=self.instance.pk).filter(
                Q(region__iexact=region or "") | Q(geonames_id__isnull=False, region=""),
            ).exists():
                self.add_error("name", "Такое место уже есть в справочнике. Поищите его по названию.")
        return cleaned


def sorted_countries():
    return Country.objects.order_by("name")
