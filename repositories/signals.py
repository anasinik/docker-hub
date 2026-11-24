from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from .cache import bump_public_version
from .models import Repository

@receiver([post_save, post_delete], sender=Repository)
def invalidate_public_listings(sender, **kwargs):
    bump_public_version()