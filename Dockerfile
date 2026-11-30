# Image of the Django application (Gunicorn on port 8000).
# Build: docker build -t dockerhub-app .
# See README, "Docker image".

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    # Installing as root is fine here: there is no system Python to break.
    PIP_ROOT_USER_ACTION=ignore \
    # Production defaults; override with -e / docker compose "environment".
    DJANGO_DEBUG=False \
    DJANGO_SQLITE_PATH=/app/data/db.sqlite3

WORKDIR /app

RUN groupadd --system app \
    && useradd --system --gid app --home-dir /app --no-create-home --shell /usr/sbin/nologin app

# Dependencies first, so code changes do not reinstall them.
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .

# The code stays owned by root (read-only for the app). Only these directories
# are writable; a named volume mounted on one of them takes over its owner.
#   data         SQLite database (UKS_TEST_DB=ON)
#   logs         app.log and app.json.log (ship_logs reads the JSON file)
#   secrets      super admin password file (setup_super_admin)
#   staticfiles  collectstatic output, shared with NGINX
RUN mkdir -p data logs secrets staticfiles \
    && chown app:app data logs secrets staticfiles

USER app

# Same port as gunicorn.conf.py and healthcheck.py.
EXPOSE 8000

# Only Gunicorn answers it: containers running other commands (e.g. ship_logs)
# need "docker run --no-healthcheck" or "healthcheck: disable: true" in compose.
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "/app/docker/app/healthcheck.py"]

# sh, so the script needs no executable bit (Windows checkouts lose it).
ENTRYPOINT ["/bin/sh", "/app/docker/app/entrypoint.sh"]
CMD ["gunicorn", "--config", "docker/app/gunicorn.conf.py", "dockerhub.wsgi:application"]
