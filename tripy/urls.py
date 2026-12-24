from django.contrib.staticfiles.views import serve as serve_static
from django.urls import path

from . import views

urlpatterns = [
    path("", views.index, name="index"),
    path("backup/download/", views.download_backup, name="backup_download"),
    path("backup/prepare/", views.prepare_backup, name="backup_prepare"),
    path("backup/status/<uuid:token>/", views.backup_status, name="backup_status"),
    path("backup/file/<uuid:token>/", views.backup_file, name="backup_file"),
    path("backup/restore/", views.restore_backup_view, name="backup_restore"),
    path("trips/new/", views.trip_edit, name="trip_add"),
    path("trips/<int:trip_id>/", views.trip_detail, name="trip"),
    path("trips/<int:trip_id>/edit/", views.trip_edit, name="trip_edit"),
    path("trips/<int:trip_id>/delete/", views.delete_entry, {"kind": "trip"}, name="trip_delete"),
    path("trips/<int:trip_id>/stops/new/", views.step_edit, name="step_add"),
    path("trips/<int:trip_id>/transfers/new/", views.step_edit, {"has_visit": False}, name="transfer_add"),
    path("trips/<int:trip_id>/steps/<int:step_id>/edit/", views.step_edit, name="step_edit"),
    path("trips/<int:trip_id>/steps/<int:entry_id>/delete/", views.delete_entry, {"kind": "step"}, name="step_delete"),
    path("trips/<int:trip_id>/expenses/new/", views.expense_edit, name="expense_add"),
    path("trips/<int:trip_id>/expenses/<int:expense_id>/edit/", views.expense_edit, name="expense_edit"),
    path("trips/<int:trip_id>/expenses/<int:entry_id>/delete/", views.delete_entry, {"kind": "expense"}, name="expense_delete"),
    path("trips/<int:trip_id>/assets/<int:entry_id>/delete/", views.delete_entry, {"kind": "asset"}, name="asset_delete"),
    path("assets/<int:asset_id>/", views.asset_content, name="asset"),
    path("places/", views.directory, name="directory"),
    path("places/new/", views.place_add, name="place_add"),
    path("places/<int:place_id>/edit/", views.place_add, name="place_edit"),
    path("places/search/", views.place_search, name="place_search"),
    path("places/home/", views.set_home_country, name="set_home_country"),
    path("statistics/", views.statistics, name="statistics"),
    path("static/<path:path>", serve_static, {"insecure": True}),
]
