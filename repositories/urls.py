from django.urls import path

from . import views

app_name = "repositories"

urlpatterns = [
    path("", views.UserRepositoryListView.as_view(), name="list"),
    path("new/", views.RepositoryCreateView.as_view(), name="create"),
    path("<int:pk>/", views.RepositoryDetailView.as_view(), name="detail"),
    path("<int:pk>/tags/", views.RepositoryTagListView.as_view(), name="tags"),
    path("<int:pk>/settings/", views.RepositorySettingsView.as_view(), name="settings"),
    path("<int:pk>/star/", views.RepositoryStarToggleView.as_view(), name="star"),
    path("<int:pk>/delete/", views.RepositoryDeleteView.as_view(), name="delete"),
]
