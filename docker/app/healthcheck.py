"""Docker HEALTHCHECK of the app image: GET /health/ (database check) must return 200.

The request uses a host name from DJANGO_ALLOWED_HOSTS, so Django does not
reject it with 400 when "localhost" is not allowed (production settings).
Only the standard library is used; the image has no curl.

Only containers that run Gunicorn answer it. Disable the check for containers
that run other commands: "docker run --no-healthcheck" or, in compose,
"healthcheck: disable: true".
"""

import os
import sys
import urllib.request

# Port of Gunicorn's bind in docker/app/gunicorn.conf.py; change them together.
URL = "http://127.0.0.1:8000/health/"


def allowed_host():
    for host in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost").split(","):
        host = host.strip().lstrip(".")
        if host and host != "*":
            return host
    return "localhost"


def main():
    request = urllib.request.Request(URL, headers={"Host": allowed_host()})
    try:
        with urllib.request.urlopen(request, timeout=4) as response:
            return 0 if response.status == 200 else 1
    except Exception as error:
        print(f"Health check failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
