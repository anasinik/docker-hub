"""Gunicorn settings for the app image (see Dockerfile)."""

import os


def env_int(name, default):
    """Integer from the environment; unset or empty (``NAME=``) means ``default``."""
    return int(os.environ.get(name) or default)


# NGINX proxies to django:8000 (docker/nginx/nginx.conf). The port is also in
# docker/app/healthcheck.py and the Dockerfile (EXPOSE); change them together.
bind = "0.0.0.0:8000"
workers = env_int("GUNICORN_WORKERS", 3)
# The registry webhook syncs tags with a few registry calls (REGISTRY_TIMEOUT each).
timeout = env_int("GUNICORN_TIMEOUT", 60)

# Gunicorn's own messages go to stderr (docker logs). No access log:
# RequestLoggingMiddleware already logs every request.
errorlog = "-"
accesslog = None

# Worker heartbeat files in memory; /tmp may be slow on container overlay storage.
worker_tmp_dir = "/dev/shm"

# Gunicorn 25+ opens a control socket in the working directory, which is
# read-only for the app user. It is not used. (Older versions ignore this.)
control_socket_disable = True
