"""
URL configuration for vendor_backend project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.db import connection
from django.http import JsonResponse
from django.urls import include, path
from django.views.generic import RedirectView

from licensing import views as licensing_views
from gym_core import views as gym_core_views
from gym_auto import views as gym_auto_views
from control_panel import views as control_panel_views
from gym_demo import views as gym_demo_views

def healthz(request):
    """Render's health check (Phase 1): the app is up AND can reach its
    database. Render only switches traffic to a new deploy once this
    answers 200, so a broken deploy never replaces a working one."""
    try:
        with connection.cursor() as c:
            c.execute("SELECT 1")
        return JsonResponse({"ok": True})
    except Exception:  # noqa: BLE001
        return JsonResponse({"ok": False}, status=503)


from gym_qr.urls import public_urlpatterns as qr_public_urls
from gym_trial import urls as trial_urls

urlpatterns = [
    # fitdesk.crestlinetechnologies.in (or any address) opens the app straight away.
    path('', RedirectView.as_view(url='/app/', permanent=False)),
    path('healthz/', healthz),
    path('admin/', admin.site.urls),
    # Crestline's own control panel (superuser only).
    path('control/trials/', include(trial_urls.control_urlpatterns)),
    path('control/', include('control_panel.urls')),
    path('api/', include('licensing.urls')),

    # Cloud Backup module (cloud_backup app) -- same /api/ prefix and
    # POST + license_key/machine_id convention as the licensing routes.
    path('api/backups/', include('cloud_backup.urls')),

    # New cross-platform apps: staff sign-in, roles, devices (gym_accounts).
    # Versioned so the legacy /api/ routes above never change shape.
    path('api/v1/', include('gym_accounts.urls')),
    # The FitDesk Pro web app for gyms (sign-in screens + the whole app).
    path('app/', gym_core_views.app_page, name='fitdesk_app'),
    path('app/manifest.webmanifest', gym_core_views.app_manifest, name='fitdesk_manifest'),
    path('app/sw.js', gym_core_views.app_service_worker, name='fitdesk_sw'),
    path('app/icons/<str:name>', gym_core_views.app_icon, name='fitdesk_icon'),
    path('favicon.ico', gym_core_views.app_icon, {'name': 'favicon.ico'}),
    # One-tap sign-in to the demo gym ("Try the demo").
    path('api/v1/auth/demo/', gym_demo_views.demo_sign_in),
    # Short links members get on WhatsApp (receipt / diet plan PDF).
    path('r/<str:code>', gym_auto_views.receipt_short),
    *trial_urls.public_urlpatterns,     # /s/<code> free-trial setup link
    *qr_public_urls,                    # /c/<token> QR check-in page, /p/<code> phone link
    path('d/<str:code>', gym_auto_views.diet_short),
    path('i/<str:code>', control_panel_views.invoice_short),
    path('api/v1/', include(trial_urls.api_urlpatterns)),
    path('api/v1/', include('gym_qr.urls')),
    path('api/v1/', include('gym_core.urls')),
    path('api/v1/', include('gym_ops.urls')),
    path('api/v1/', include('gym_auto.urls')),
    path('api/v1/', include('db_backup.urls')),

    # NOT under /api/ -- this is a browser-rendered HTML page (Meta's
    # Embedded Signup JS SDK needs a real web page context), opened by
    # the desktop app in the user's system browser, not called by the
    # desktop app itself. See licensing/views.py's whatsapp_connect_page.
    path('whatsapp/connect/<str:token>/', licensing_views.whatsapp_connect_page, name='whatsapp_connect_page'),
]
