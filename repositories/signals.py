from django.conf import settings
from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver

from .cache import bump_public_version
from .models import Repository

OWNER_FIELDS_ON_CARD = ("username", "badge")


@receiver([post_save, post_delete], sender=Repository)
def invalidate_public_listings(sender, **kwargs):
    bump_public_version()


@receiver(pre_save, sender=settings.AUTH_USER_MODEL)
def detect_owner_card_change(sender, instance, update_fields=None, raw=False, **kwargs):
    instance._owner_card_changed = False
    if raw or instance.pk is None:
        return
    if update_fields is not None and not set(OWNER_FIELDS_ON_CARD) & set(update_fields):
        return 

    stored = sender.objects.filter(pk=instance.pk).values_list(*OWNER_FIELDS_ON_CARD).first()
    current = tuple(getattr(instance, field) for field in OWNER_FIELDS_ON_CARD)
    instance._owner_card_changed = stored is not None and stored != current


@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def invalidate_public_listings_on_owner_change(sender, instance, **kwargs):
    if getattr(instance, "_owner_card_changed", False):
        instance._owner_card_changed = False
        bump_public_version()