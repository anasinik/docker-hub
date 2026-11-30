"""Gunicorn settings for the app image (see Dockerfile)."""

import os

# NGINX proxies to django:8000 (docker/nginx/nginx.conf).
bind = "0.0.0.0:8000"
workers = int(os.environ.get("GUNICORN_WORKERS", "3"))
# The registry webhook syncs tags with a few registry calls (REGISTRY_TIMEOUT each).
timeout = int(os.environ.get("GUNICORN_TIMEOUT", "60"))

# Gunicorn's own messages go to stderr (docker logs). No access log:
# RequestLoggingMiddleware already logs every request.
errorlog = "-"
accesslog = None

# Worker heartbeat files in memory; /tmp may be slow on container overlay storage.
worker_tmp_dir = "/dev/shm"

# Gunicorn 25+ opens a control socket in the working directory, which is
# read-only for the app user. It is not used. (Older versions ignore this.)
control_socket_disable = True
