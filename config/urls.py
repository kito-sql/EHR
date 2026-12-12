from django.conf import settings
from django.conf.urls.i18n import i18n_patterns
from django.contrib import admin
from django.urls import include, path

from booking.views import short_link
from core.views import healthz
from messaging.views import delivery_report

urlpatterns = [
    path(settings.ADMIN_URL, admin.site.urls),
    path("healthz", healthz, name="healthz"),
    path("i18n/", include("django.conf.urls.i18n")),
    # Short patient link used in SMS: /m/<token> -> /<lang>/m/<token>/
    path("m/<str:token>", short_link, name="short_link"),
    # Delivery reports from the SMS gateway (secret in the URL).
    path("hooks/sms-status/<str:secret>/", delivery_report, name="sms_delivery_report"),
]

# Public booking pages: /fr/..., /ar/..., /en/...  ("/" redirects to the browser's language)
urlpatterns += i18n_patterns(path("", include("booking.urls")))
