from datetime import datetime, timezone
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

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
        suffix = f":{minutes:02}" if minutes else ""
        yield offset, f"GMT{sign}{hours}{suffix}"


class PlaceInput(forms.HiddenInput):
    is_hidden = False
    template_name = "tripy/place_input.html"

    def id_for_label(self, id_):
        return f"{id_}_search"

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        place = Place.objects.select_related("country").filter(pk=value).first() if str(value).isdigit() else None
        context["widget"]["selected"] = place.name if place else ""
        context["widget"]["full_label"] = place_label(place) if place else ""
        context["widget"]["missing"] = bool(value and not place)
        context["widget"]["invalid"] = context["widget"]["attrs"].get("aria-invalid")
        context["widget"]["gmt_offset"] = place_offset(place)
        return context


def place_label(place):
    return " · ".join(dict.fromkeys(filter(None, (place.name, place.region, place.country.name))))


def place_offset(place):
    if not place:
        return None
    if place.gmt_offset is not None:
        return place.gmt_offset
    try:
        if place.timezone_name:
            current = datetime.now(timezone.utc).astimezone(ZoneInfo(place.timezone_name))
            return int(current.utcoffset().total_seconds() // 60)
    except ZoneInfoNotFoundError:
        return None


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
    cover = LimitedFileField(
        label="Обложка", required=False,
        widget=forms.ClearableFileInput(attrs={"accept": PHOTO_TYPES}),
        help_text="JPEG, PNG, WebP или HEIC, до 12 МБ. Можно использовать первое фото из маршрута.",
    )

    class Meta:
        model = Trip
        fields = ["title", "description"]
        widgets = {
            "title": forms.TextInput(attrs={"placeholder": "Например, выходные в Казани"}),
            "description": forms.Textarea(attrs={"rows": 4, "placeholder": "Что хочется запомнить или запланировать?"}),
        }

    def clean_cover(self):
        uploaded = self.cleaned_data["cover"]
        return photo_asset(uploaded) if uploaded else None


class StepForm(forms.ModelForm):
    step_kind = forms.ChoiceField(
        label="Тип этапа", choices=[("visit", "С остановкой"), ("transfer", "Только переезд")],
        required=False, widget=forms.RadioSelect(),
    )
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
        if self.instance.pk:
            self.fields.pop("step_kind")
        else:
            selected = self.data.get("step_kind")
            has_visit = selected == "visit" if selected in ("visit", "transfer") else has_visit
            self.initial["step_kind"] = "visit" if has_visit else "transfer"
        self.instance.has_visit = has_visit
        for field in ("departure_offset", "arrival_offset"):
            if not self.instance.pk or not self.instance.transfer_arrival:
                self.initial[field] = ""
        self.fields["destination"].error_messages["required"] = "Выберите место назначения из списка."
        optional_choice = [("", "Без переезда")] if has_visit or not self.instance.pk else []
        self.fields["transport"].choices = [*optional_choice, *Step.Transport.choices]
        if has_visit:
            if self.instance.transport and not self.instance.transfer_arrival:
                self.initial["transfer_arrival"] = self.instance.arrival
        else:
            self.fields["transport"].required = True
        if previous and not self.instance.pk:
            self.initial.setdefault("origin", previous.destination_id)

    def clean_note(self):
        if not self.instance.has_visit:
            return ""
        note = self.cleaned_data["note"]
        if len(note) > 2000:
            raise ValidationError("Заметка может содержать до 2 000 символов.")
        return note

    def clean_photos(self):
        if not self.instance.has_visit:
            return []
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
            for name in ("departure", "transfer_arrival"):
                if cleaned.get(name) is None and name not in self.errors:
                    self.add_error(name, "Заполните это поле.")
            has_both_times = cleaned.get("departure_time") is not None and cleaned.get("arrival_time") is not None
            for offset, place in (
                ("departure_offset", "origin"),
                ("arrival_offset", "destination"),
            ):
                if self.errors.keys() & {offset, place}:
                    continue
                if cleaned[offset] is None:
                    value = place_offset(cleaned[place])
                    if value is None and has_both_times:
                        self.add_error(offset, "Укажите смещение GMT для этого места.")
                    else:
                        cleaned[offset] = value if value is not None else 0
            if not (self.errors.keys() & {"departure", "departure_time", "transfer_arrival", "arrival_time",
                                         "departure_offset", "arrival_offset", "origin", "destination"}):
                departure = clock_minute(cleaned["departure"], cleaned["departure_time"], cleaned["departure_offset"])
                arrival = clock_minute(cleaned["transfer_arrival"], cleaned["arrival_time"], cleaned["arrival_offset"])
                if has_both_times and arrival < departure:
                    self.add_error("arrival_time", "Прибытие должно быть в момент отправления или позже.")
                elif not has_both_times and cleaned["transfer_arrival"] < cleaned["departure"]:
                    self.add_error("transfer_arrival", "Дата прибытия должна быть в день отправления или позже.")
            if self.instance.has_visit:
                cleaned["arrival"] = cleaned.get("transfer_arrival")
        else:
            for name in ("origin", "departure", "departure_time", "transfer_arrival", "arrival_time"):
                cleaned[name] = None
            cleaned["departure_offset"] = cleaned["arrival_offset"] = 0
            if cleaned.get("ticket"):
                self.add_error("ticket", "Для билета выберите транспорт.")
            if self.instance.has_visit and not cleaned.get("arrival") and "arrival" not in self.errors:
                self.add_error("arrival", "Укажите начало пребывания.")
        if self.instance.has_visit:
            start, end = cleaned.get("arrival"), cleaned.get("leaving")
            if not end and "leaving" not in self.errors:
                self.add_error("leaving", "Укажите конец пребывания.")
            if start and end and end < start:
                self.add_error("leaving", "Конец пребывания должен быть в день прибытия или позже.")
        else:
            cleaned.update(arrival=None, leaving=None, note="", documents=[])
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
    gmt_offset = forms.TypedChoiceField(
        label="Часовой пояс", choices=[("", "Выберите смещение GMT"), *offset_choices()], coerce=int,
    )

    class Meta:
        model = Place
        fields = ["country", "name", "region", "gmt_offset"]
        labels = {"country": "Страна", "name": "Название места", "region": "Регион"}
        help_texts = {"region": "Необязательно. Поможет отличать места с одинаковыми названиями."}
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": "Город, деревня или другое место"}),
            "region": forms.TextInput(attrs={"placeholder": "Область, край или район"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["country"].queryset = sorted_countries()
        if self.instance.pk:
            self.initial["gmt_offset"] = place_offset(self.instance)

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
