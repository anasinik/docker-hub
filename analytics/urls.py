from django.urls import path

from . import views

app_name = "analytics"

urlpatterns = [
    path("", views.LogSearchView.as_view(), name="log_search"),
    path("query/", views.LogQueryView.as_view(), name="log_query"),
]
