from django.apps import AppConfig


class RepositoriesConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'repositories'
    
    def ready(self):
        from . import signals  # noqa: F401  (connects the auth event loggers)

