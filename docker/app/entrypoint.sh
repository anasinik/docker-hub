#!/bin/sh
# Entrypoint of the app image (Dockerfile).
#
# Before the web server starts: apply migrations, copy static files to
# STATIC_ROOT (shared with NGINX) and create the super admin on the first start
# (a no-op once one exists). Other commands, such as
# "python manage.py ship_logs", run as given, without these steps.
set -eu

if [ "${1:-}" = "gunicorn" ]; then
    python manage.py migrate --noinput
    python manage.py collectstatic --noinput
    python manage.py setup_super_admin
fi

exec "$@"
