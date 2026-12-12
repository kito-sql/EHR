from django.urls import path

from booking import views

app_name = "booking"

urlpatterns = [
    path("", views.choose_service, name="start"),
    path("s/<int:service_id>/", views.choose_provider, name="provider"),
    path("s/<int:service_id>/d/<str:provider_key>/", views.choose_slot, name="slots"),
    path("s/<int:service_id>/d/<str:provider_key>/t/<str:when>/", views.enter_details, name="details"),
    path("m/<str:token>/", views.manage, name="manage"),
    path("m/<str:token>/cancel/", views.cancel, name="cancel"),
    path("m/<str:token>/reschedule/", views.reschedule, name="reschedule"),
]
