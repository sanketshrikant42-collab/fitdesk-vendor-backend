from django.urls import path

from . import views

api_urlpatterns = [path("trial/request/", views.request_trial)]            # /api/v1/
control_urlpatterns = [path("", views.trials_view), path("<int:req_id>/act/", views.trial_action)]   # /control/trials/
public_urlpatterns = [path("s/<str:code>", views.setup_short)]               # site root
