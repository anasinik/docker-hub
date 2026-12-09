from django.urls import path

from . import views

app_name = "repositories"

urlpatterns = [
    path("", views.UserRepositoryListView.as_view(), name="list"),
    path("new/", views.RepositoryCreateView.as_view(), name="create"),
    path("official/", views.OfficialRepositoryListView.as_view(), name="official_list"),
    path("official/new/", views.OfficialRepositoryCreateView.as_view(), name="official_create"),
    path(
        "official/<int:pk>/settings/",
        views.OfficialRepositorySettingsView.as_view(),
        name="official_settings",
    ),
    path("official/<int:pk>/delete/", views.OfficialRepositoryDeleteView.as_view(), name="official_delete"),
    path("<int:pk>/", views.RepositoryDetailView.as_view(), name="detail"),
    path("<int:pk>/tags/", views.RepositoryTagListView.as_view(), name="tags"),
    path("<int:pk>/tags/<int:tag_pk>/delete/", views.TagDeleteView.as_view(), name="tag_delete"),
    path("<int:pk>/settings/", views.RepositorySettingsView.as_view(), name="settings"),
    path("<int:pk>/star/", views.RepositoryStarToggleView.as_view(), name="star"),
    path("<int:pk>/delete/", views.RepositoryDeleteView.as_view(), name="delete"),
]
