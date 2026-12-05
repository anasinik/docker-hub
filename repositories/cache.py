import uuid
from django.core.cache import cache
from django.db import transaction

VERSION_KEY = "public-repos-version"

def public_version():
    return cache.get_or_set(VERSION_KEY, lambda: uuid.uuid4().hex, timeout=None)

def bump_public_version():
    transaction.on_commit(lambda: cache.set(VERSION_KEY, uuid.uuid4().hex, timeout=None))