from django.urls import path

from . import views

# Mounted at /api/v1/
urlpatterns = [
    path("gym/settings/qr/", views.qr_settings),
    path("gym/settings/qr/new-code/", views.qr_new_code),
    path("qr/code.svg", views.code_svg),
    path("qr/poster.pdf", views.poster_pdf),
    path("qr/desk/", views.desk),
    path("qr/phones/<uuid:phone_id>/approve/", views.phone_approve),
    path("qr/phones/<uuid:phone_id>/reject/", views.phone_reject),
    path("qr/phones/<uuid:phone_id>/remove/", views.phone_remove),
    path("members/<uuid:member_id>/qr-phones/", views.member_phones),
    path("members/<uuid:member_id>/qr-link/", views.member_link),
]

# Public pages for the member's phone (mounted at the site root).
public_urlpatterns = [
    path("c/<str:token>", views.scan_page, name="qr_scan_page"),
    path("c/<str:token>/scan/", views.scan),
    path("c/<str:token>/identify/", views.identify),
    path("c/<str:token>/link/", views.link),
    path("c/<str:token>/logo.png", views.public_logo),
    path("p/<str:code>", views.phone_link),
]
