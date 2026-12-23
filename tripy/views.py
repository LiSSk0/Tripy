from collections import Counter
from datetime import date
from io import BytesIO
from urllib.parse import urlencode

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.db.models import Case, Count, Max, Min, OuterRef, Prefetch, Q, Subquery, Value, When
from django.db.models.functions import Coalesce
from django.http import FileResponse, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods

from .forms import MAX_PHOTOS, ExpenseForm, PlaceForm, StepForm, TripForm, file_asset, place_label, sorted_countries
from .geo import places_for_query, search_key
from .models import Asset, Expense, Place, Step, Trip

SORTS = {
    "new": "Сначала новые",
    "old": "Сначала старые",
    "name": "По названию",
}


def dated_trips():
    return Trip.objects.annotate(
        first_departure=Min("steps__departure"),
        first_arrival=Min("steps__arrival"),
        last_departure=Max("steps__departure"),
        last_arrival=Max("steps__arrival"),
        last_leaving=Max("steps__leaving"),
    )


def with_cover(queryset):
    cover = Asset.objects.filter(trip=OuterRef("pk"), kind=Asset.Kind.COVER).values("pk")[:1]
    route_photo = Asset.objects.filter(step__trip=OuterRef("pk"), kind=Asset.Kind.PHOTO).order_by(
        "step__position", "pk",
    ).values("pk")[:1]
    return queryset.annotate(own_cover=Subquery(cover), cover_id=Coalesce(Subquery(cover), Subquery(route_photo)))


def set_period(trip):
    starts = [day for day in (trip.first_departure, trip.first_arrival) if day]
    trip.start = trip.start_date or min(starts, default=None)
    ends = [day for day in (trip.start, trip.last_departure, trip.last_arrival, trip.last_leaving) if day]
    trip.end = trip.end_date or max(ends, default=None)
    return trip


@require_GET
def index(request):
    trips = [set_period(trip) for trip in with_cover(dated_trips()).order_by("-created_at")]
    years = sorted({year for trip in trips if trip.start for year in range(trip.start.year, trip.end.year + 1)}, reverse=True)
    sort = request.GET.get("sort", "new")
    sort = sort if sort in SORTS else "new"
    requested_year = request.GET.get("year", "")
    year = next((y for y in years if str(y) == requested_year), None)
    query = request.GET.get("q", "").strip()[:150]
    if year:
        trips = [trip for trip in trips if trip.start and trip.start.year <= year <= trip.end.year]
    if query:
        key = search_key(query)
        trips = [trip for trip in trips if key in search_key(trip.title)]
    if sort == "name":
        trips.sort(key=lambda t: search_key(t.title))
    elif sort == "old":
        trips.sort(key=lambda t: (t.start or date.max, t.created_at))
    else:
        trips.sort(key=lambda t: (t.start or date.min, t.created_at), reverse=True)
    return render(request, "tripy/index.html", {
        "trips": trips, "years": years, "year": year, "sort": sort, "sorts": SORTS, "query": query, "nav": "trips",
    })


@require_http_methods(["GET", "POST"])
def trip_edit(request, trip_id=None):
    trip = get_object_or_404(Trip, pk=trip_id) if trip_id else None
    form = TripForm(request.POST, request.FILES, instance=trip) if request.method == "POST" else TripForm(instance=trip)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            saved = form.save()
            if cover := form.cleaned_data["cover"]:
                Asset.objects.filter(trip=saved, kind=Asset.Kind.COVER).delete()
                cover.trip, cover.kind = saved, Asset.Kind.COVER
                cover.save()
        messages.success(request, "Поездка сохранена.")
        return redirect("trip", trip_id=saved.pk)
    return render(request, "tripy/trip_form.html", {"trip": trip, "form": form, "nav": "trips"})


@require_GET
def trip_detail(request, trip_id):
    trip = set_period(get_object_or_404(with_cover(dated_trips()), pk=trip_id))
    steps = list(trip.steps.select_related("origin__country", "destination__country").prefetch_related(
        Prefetch("assets", queryset=Asset.objects.defer("payload")),
    ))
    for step in steps:
        assets = list(step.assets.all())
        step.photos = [asset for asset in assets if asset.kind == Asset.Kind.PHOTO]
        step.documents = [asset for asset in assets if asset.kind == Asset.Kind.FILE]
        step.ticket = next((asset for asset in assets if asset.kind == Asset.Kind.TICKET), None)
    expenses = list(trip.expenses.order_by("pk"))
    return render(request, "tripy/trip.html", {
        "trip": trip, "steps": steps, "expenses": expenses, "total": sum(expense.kopecks for expense in expenses),
        "nav": "trips",
    })


@require_http_methods(["GET", "POST"])
def step_edit(request, trip_id, step_id=None, *, has_visit=True):
    trip = get_object_or_404(Trip, pk=trip_id)
    step = get_object_or_404(trip.steps, pk=step_id) if step_id else None
    if step:
        has_visit = step.has_visit
    kwargs = {"instance": step, "has_visit": has_visit}
    if request.method == "POST":
        form = StepForm(request.POST, request.FILES, **kwargs)
        if form.is_valid():
            with transaction.atomic():
                get_object_or_404(Trip.objects.select_for_update(), pk=trip_id)
                step_saved = form.save(commit=False)
                photos = form.cleaned_data.get("photos", [])
                existing = Asset.objects.filter(step=step_saved) if step else Asset.objects.none()
                if len(photos) + existing.filter(kind=Asset.Kind.PHOTO).count() > MAX_PHOTOS:
                    form.add_error("photos", "Можно сохранить до 5 фотографий. Удалите лишние в карточке остановки.")
                elif not step_saved.transport and existing.filter(kind=Asset.Kind.TICKET).exists():
                    form.add_error("transport", "Удалите прикреплённый билет перед удалением переезда.")
                else:
                    if not step:
                        step_saved.trip = trip
                        step_saved.position = (trip.steps.aggregate(last=Max("position"))["last"] or 0) + 1
                    step_saved.save()
                    for photo in photos:
                        photo.kind = Asset.Kind.PHOTO
                    documents = [file_asset(upload, Asset.Kind.FILE) for upload in form.cleaned_data.get("documents", [])]
                    assets = photos + documents
                    if ticket := form.cleaned_data.get("ticket"):
                        existing.filter(kind=Asset.Kind.TICKET).delete()
                        assets.append(file_asset(ticket, Asset.Kind.TICKET))
                    for asset in assets:
                        asset.step = step_saved
                    Asset.objects.bulk_create(assets)
                    messages.success(request, "Остановка сохранена." if has_visit else "Переезд сохранён.")
                    return redirect(f'{reverse("trip", args=[trip_id])}#step-{step_saved.pk}')
    else:
        form = StepForm(previous=trip.steps.last(), **kwargs)
    return render(request, "tripy/step_form.html", {
        "trip": trip, "step": step, "form": form, "has_visit": has_visit, "nav": "trips",
    })


@require_http_methods(["GET", "POST"])
def expense_edit(request, trip_id, expense_id=None):
    trip = get_object_or_404(Trip, pk=trip_id)
    expense = get_object_or_404(trip.expenses, pk=expense_id) if expense_id else Expense(trip=trip)
    form = ExpenseForm(request.POST, instance=expense) if request.method == "POST" else ExpenseForm(instance=expense)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Трата сохранена.")
        return redirect(f'{reverse("trip", args=[trip_id])}#budget')
    return render(request, "tripy/expense_form.html", {
        "trip": trip, "editing": bool(expense_id), "form": form, "nav": "trips",
    })


@require_http_methods(["GET", "POST"])
def delete_entry(request, trip_id, *, kind, entry_id=None):
    trip = get_object_or_404(Trip, pk=trip_id)
    if kind == "trip":
        entry, item, anchor = trip, f'поездку «{trip.title}» со всеми данными', ""
    elif kind == "step":
        entry = get_object_or_404(trip.steps.select_related("destination"), pk=entry_id)
        item = f'остановку «{entry.destination.name}»' if entry.has_visit else f'переезд в «{entry.destination.name}»'
        anchor = "#route"
    elif kind == "expense":
        entry = get_object_or_404(trip.expenses, pk=entry_id)
        item, anchor = f'трату «{entry.title}»', "#budget"
    else:
        entry = get_object_or_404(
            Asset.objects.defer("payload").filter(Q(trip=trip) | Q(step__trip=trip)), pk=entry_id,
        )
        item = f'файл «{entry.filename}»'
        anchor = f"#step-{entry.step_id}" if entry.step_id else ""
    if request.method == "POST":
        entry.delete()
        messages.success(request, "Удалено.")
        return redirect("index") if kind == "trip" else redirect(reverse("trip", args=[trip_id]) + anchor)
    return render(request, "tripy/confirm.html", {"trip": trip, "item": item, "nav": "trips"})


@require_GET
def asset_content(request, asset_id):
    asset = get_object_or_404(Asset, pk=asset_id)
    if asset.kind in (Asset.Kind.COVER, Asset.Kind.PHOTO):
        response = HttpResponse(asset.payload, content_type="image/jpeg")
    else:
        response = FileResponse(
            BytesIO(asset.payload), as_attachment=True, filename=asset.filename,
            content_type="application/octet-stream",
        )
    response["Cache-Control"] = "private, no-store"
    return response


def ranked_places(query):
    key = search_key(query)
    return places_for_query(query).select_related("country").annotate(
        priority=Case(
            When(Q(name_key=key) | Q(local_key=key) | Q(ascii_key=key), then=Value(0)),
            default=Value(1),
        ),
    ).order_by("priority", "-population", "name_key", "pk")


@require_GET
def place_search(request):
    query = request.GET.get("q", "").strip()[:150]
    results = ranked_places(query)[:12] if len(search_key(query)) >= 2 else []
    return JsonResponse({"places": [{"id": item.pk, "label": place_label(item), "name": item.name} for item in results]})


@require_GET
def directory(request):
    query = request.GET.get("q", "").strip()[:150]
    country = request.GET.get("country", "")[:2].upper()
    custom = request.GET.get("custom") == "1"
    try:
        page = max(1, min(500000, int(request.GET.get("page", 1))))
    except ValueError:
        page = 1
    results = ranked_places(query) if query else Place.objects.select_related("country").order_by("-population", "pk")
    if country:
        results = results.filter(country_id=country)
    if custom:
        results = results.filter(geonames_id__isnull=True)
    limit = 24
    offset = (page - 1) * limit
    rows = list(results[offset:offset + limit + 1])
    filters = {name: value for name, value in (("q", query), ("country", country), ("custom", "1" if custom else "")) if value}
    return render(request, "tripy/directory.html", {
        "places": rows[:limit], "countries": sorted_countries(), "country": country, "query": query, "custom": custom,
        "page": page, "next_url": urlencode({**filters, "page": page + 1}) if len(rows) > limit else "",
        "previous_url": urlencode({**filters, "page": page - 1}) if page > 1 else "", "nav": "directory",
    })


@require_http_methods(["GET", "POST"])
def place_add(request):
    form = PlaceForm(request.POST) if request.method == "POST" else PlaceForm(initial={"country": request.GET.get("country")})
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                place = form.save()
        except IntegrityError:
            form.add_error("name", "Такое место уже есть в справочнике.")
        else:
            messages.success(request, "Место добавлено в справочник.")
            return redirect(f'{reverse("directory")}?{urlencode({"q": place.name, "country": place.country_id, "custom": 1})}')
    return render(request, "tripy/place_form.html", {"form": form, "nav": "directory"})


@require_GET
def statistics(request):
    trips = [set_period(trip) for trip in dated_trips()]
    visits = Step.objects.filter(has_visit=True).annotate(
        visit_date=Coalesce("arrival", "departure", "trip__end_date", "trip__start_date"),
    ).filter(visit_date__lte=date.today()).order_by()
    countries = list(visits.values("destination__country_id", "destination__country__name").annotate(
        count=Count("trip_id", distinct=True),
    ).order_by("-count", "destination__country__name"))
    cities = list(visits.values("destination_id", "destination__name", "destination__region", "destination__country__name").annotate(
        count=Count("pk"),
    ).order_by("-count", "destination__name"))
    years = sorted(Counter(trip.start.year for trip in trips if trip.start).items(), reverse=True)
    year_max = max((count for _, count in years), default=1)
    bars = [{"year": year, "count": count, "percent": 100 * count // year_max} for year, count in years]
    return render(request, "tripy/statistics.html", {
        "trip_count": len(trips), "countries": countries, "cities": cities,
        "visit_count": sum(country["count"] for country in countries),
        "stop_count": sum(city["count"] for city in cities), "years": bars, "nav": "statistics",
    })
