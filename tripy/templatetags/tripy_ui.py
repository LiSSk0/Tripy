from datetime import date

from babel.dates import format_date
from django import template

register = template.Library()


@register.filter
def date_span(start: date | None, end: date | None = None):
    if not start:
        return "Без дат"
    if not end or start == end:
        return format_date(start, "d MMMM y", locale="ru")
    if start.year != end.year:
        return f'{format_date(start, "d MMMM y", locale="ru")} — {format_date(end, "d MMMM y", locale="ru")}'
    if start.month == end.month:
        return f'{start.day}–{format_date(end, "d MMMM y", locale="ru")}'
    return f'{format_date(start, "d MMMM", locale="ru")} — {format_date(end, "d MMMM y", locale="ru")}'


@register.filter
def travel_duration(minutes):
    if minutes is None:
        return ""
    hours, remainder = divmod(minutes, 60)
    if not hours:
        return f"{remainder} мин"
    return f"{hours} ч {remainder} мин" if remainder else f"{hours} ч"


@register.filter
def rubles(kopecks):
    whole, fraction = divmod(kopecks, 100)
    amount = f"{whole:,}".replace(",", " ")
    return f"{amount},{fraction:02d} ₽" if fraction else f"{amount} ₽"


@register.simple_tag
def icon(name, css_class=""):
    from django.utils.html import format_html

    return format_html(
        '<svg class="icon {}" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        '<use href="/static/tripy/icons.svg#{}"></use></svg>',
        css_class, name,
    )
