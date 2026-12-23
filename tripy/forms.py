from decimal import Decimal
from io import BytesIO
from pathlib import Path

from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Q
from PIL import Image, ImageOps, UnidentifiedImageError
from pillow_heif import register_heif_opener

from .geo import search_key
from .models import Asset, Country, Expense, Place, Step, Trip

register_heif_opener()
MAX_PHOTOS = 5
MAX_FILE_SIZE = 12 * 1024 * 1024
PHOTO_TYPES = ".jpg,.jpeg,.png,.webp,.heic,.heif"


class DateInput(forms.DateInput):
    input_type = "date"

    def __init__(self):
        super().__init__(format="%Y-%m-%d")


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
        return context


def place_label(place):
    return " · ".join(dict.fromkeys(filter(None, (place.name, place.region, place.country.name))))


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
        fields = ["title", "description", "start_date", "end_date"]
        widgets = {
            "title": forms.TextInput(attrs={"placeholder": "Например, выходные в Казани"}),
            "description": forms.Textarea(attrs={"rows": 4, "placeholder": "Что хочется запомнить или запланировать?"}),
            "start_date": DateInput(),
            "end_date": DateInput(),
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
    ticket = LimitedFileField(label="Билет или бронирование", required=False, help_text="До 12 МБ.")
    photos = FilesField(
        label="Фото остановки", required=False,
        widget=FilesInput(attrs={"accept": PHOTO_TYPES}),
        help_text="До 5 фотографий на остановку. Один файл до 12 МБ.",
    )
    documents = FilesField(label="Дополнительные файлы", required=False, help_text="До 12 МБ на файл.")

    class Meta:
        model = Step
        fields = ["transport", "origin", "destination", "departure", "arrival", "leaving", "note"]
        widgets = {
            "origin": PlaceInput(), "destination": PlaceInput(),
            "departure": DateInput(), "arrival": DateInput(), "leaving": DateInput(),
            "note": forms.Textarea(attrs={"rows": 3, "maxlength": 2000, "placeholder": "Адрес, планы или впечатления"}),
        }

    def __init__(self, *args, has_visit=True, previous=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.has_visit = has_visit
        self.fields["destination"].error_messages["required"] = "Выберите место назначения из списка."
        self.fields["transport"].choices = [
            ("", "Без переезда" if has_visit else "Выберите транспорт"), *Step.Transport.choices,
        ]
        if not has_visit:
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
        if not transport:
            cleaned["origin"] = None
            cleaned["departure"] = None
            if cleaned.get("ticket"):
                self.add_error("ticket", "Для билета выберите транспорт.")
        start, end = cleaned.get("arrival"), cleaned.get("leaving")
        if end and (not start or end < start):
            self.add_error("leaving", "Конец пребывания должен быть в день прибытия или позже.")
        if start and cleaned.get("departure") and start < cleaned["departure"]:
            self.add_error("arrival", "Начало пребывания должно быть в день отправления или позже.")
        return cleaned


class ExpenseForm(forms.ModelForm):
    amount = forms.DecimalField(
        label="Стоимость, ₽", decimal_places=2, min_value=Decimal("0"), max_digits=12, localize=True,
        widget=forms.TextInput(attrs={"inputmode": "decimal", "placeholder": "0,00"}),
    )

    class Meta:
        model = Expense
        fields = ["title"]
        widgets = {"title": forms.TextInput(attrs={"placeholder": "Например, билеты на поезд"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.initial["amount"] = Decimal(self.instance.kopecks) / 100

    def save(self, commit=True):
        self.instance.kopecks = int(self.cleaned_data["amount"] * 100)
        return super().save(commit=commit)


class PlaceForm(forms.ModelForm):
    class Meta:
        model = Place
        fields = ["country", "name", "region"]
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
            if Place.objects.filter(country=country, name_key=self.instance.name_key).filter(
                Q(region__iexact=region or "") | Q(geonames_id__isnull=False, region=""),
            ).exists():
                self.add_error("name", "Такое место уже есть в справочнике. Поищите его по названию.")
        return cleaned


def sorted_countries():
    return Country.objects.order_by("name")
