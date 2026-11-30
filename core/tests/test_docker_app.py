"""Unit tests for the Python files of the app image (docker/app/).

docker/app/ is not a package, so the modules are loaded from their paths.
The image itself (build, entrypoint, Gunicorn) is checked by the "Docker
image" CI job.
"""

import importlib.util
import os
import urllib.error
from pathlib import Path
from unittest import TestCase
from unittest.mock import MagicMock, patch

from django.conf import settings

DOCKER_APP_DIR = Path(settings.BASE_DIR) / "docker" / "app"


def load_module(filename):
    """Execute docker/app/<filename> and return it as a fresh module."""
    path = DOCKER_APP_DIR / filename
    spec = importlib.util.spec_from_file_location(f"docker_app_{path.stem.replace('.', '_')}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def ok_response(status=200):
    response = MagicMock(status=status)
    response.__enter__.return_value = response
    return response


class HealthCheckAllowedHostTests(TestCase):
    def setUp(self):
        self.healthcheck = load_module("healthcheck.py")

    def allowed_host(self, value):
        with patch.dict(os.environ, {"DJANGO_ALLOWED_HOSTS": value}):
            return self.healthcheck.allowed_host()

    def test_first_host_is_used(self):
        self.assertEqual(self.allowed_host("hub.example.com,localhost"), "hub.example.com")

    def test_spaces_are_stripped(self):
        self.assertEqual(self.allowed_host("  hub.example.com , localhost"), "hub.example.com")

    def test_wildcard_and_empty_entries_are_skipped(self):
        self.assertEqual(self.allowed_host("*, ,hub.example.com"), "hub.example.com")

    def test_leading_dot_is_removed(self):
        # ".example.com" allows example.com and its subdomains.
        self.assertEqual(self.allowed_host(".example.com"), "example.com")

    def test_only_wildcard_falls_back_to_localhost(self):
        self.assertEqual(self.allowed_host("*"), "localhost")

    def test_empty_value_falls_back_to_localhost(self):
        self.assertEqual(self.allowed_host(""), "localhost")

    def test_unset_value_falls_back_to_localhost(self):
        with patch.dict(os.environ):
            os.environ.pop("DJANGO_ALLOWED_HOSTS", None)
            self.assertEqual(self.healthcheck.allowed_host(), "localhost")


class HealthCheckMainTests(TestCase):
    def setUp(self):
        self.healthcheck = load_module("healthcheck.py")
        env = patch.dict(os.environ, {"DJANGO_ALLOWED_HOSTS": "hub.example.com"})
        env.start()
        self.addCleanup(env.stop)

    def run_main(self, **urlopen_kwargs):
        with patch.object(self.healthcheck.urllib.request, "urlopen", **urlopen_kwargs) as urlopen:
            result = self.healthcheck.main()
        return result, urlopen

    def test_healthy_when_health_returns_200(self):
        result, urlopen = self.run_main(return_value=ok_response())

        self.assertEqual(result, 0)
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "http://127.0.0.1:8000/health/")
        self.assertEqual(request.get_header("Host"), "hub.example.com")
        self.assertLess(urlopen.call_args.kwargs["timeout"], 5)  # HEALTHCHECK --timeout=5s

    def test_unhealthy_when_status_is_not_200(self):
        result, _ = self.run_main(return_value=ok_response(status=204))

        self.assertEqual(result, 1)

    def test_unhealthy_on_http_error(self):
        # urlopen raises for 4xx/5xx, e.g. 503 when the database is down.
        error = urllib.error.HTTPError("http://127.0.0.1:8000/health/", 503, "Service Unavailable", {}, None)

        with patch("sys.stderr"):
            result, _ = self.run_main(side_effect=error)

        self.assertEqual(result, 1)

    def test_unhealthy_when_nothing_listens(self):
        with patch("sys.stderr"):
            result, _ = self.run_main(side_effect=urllib.error.URLError(ConnectionRefusedError()))

        self.assertEqual(result, 1)


class GunicornConfigTests(TestCase):
    def load_config(self, **env):
        with patch.dict(os.environ, env):
            for name in ("GUNICORN_WORKERS", "GUNICORN_TIMEOUT"):
                if name not in env:
                    os.environ.pop(name, None)
            return load_module("gunicorn.conf.py")

    def test_defaults(self):
        config = self.load_config()

        self.assertEqual(config.bind, "0.0.0.0:8000")
        self.assertEqual(config.workers, 3)
        self.assertEqual(config.timeout, 60)

    def test_values_from_environment(self):
        config = self.load_config(GUNICORN_WORKERS="5", GUNICORN_TIMEOUT="120")

        self.assertEqual(config.workers, 5)
        self.assertEqual(config.timeout, 120)

    def test_empty_values_use_defaults(self):
        # GUNICORN_WORKERS= in an env file must not crash the container.
        config = self.load_config(GUNICORN_WORKERS="", GUNICORN_TIMEOUT="")

        self.assertEqual(config.workers, 3)
        self.assertEqual(config.timeout, 60)

    def test_invalid_value_fails_loudly(self):
        with self.assertRaises(ValueError):
            self.load_config(GUNICORN_WORKERS="many")

    def test_health_check_uses_gunicorn_port(self):
        config = self.load_config()
        healthcheck = load_module("healthcheck.py")

        port = config.bind.rsplit(":", 1)[1]
        self.assertIn(f":{port}/", healthcheck.URL)
