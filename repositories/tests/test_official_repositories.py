import datetime
from unittest.mock import Mock, patch

from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from repositories.forms import OfficialRepositoryForm
from repositories.models import Repository, Tag, Visibility
from repositories.services.registry.base import RegistryError
from repositories.tests.registry_keys import SERVICE, decode, token_settings
from repositories.tests.test_registry_auth import basic_auth

PASSWORD = "Tr1cky-pass-2026"
VIEWS_CLIENT = "repositories.views.get_registry_client"
LOCMEM_CACHE = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "official-repository-tests",
    }
}


def create_users(cls):
    cls.alice = User.objects.create_user(username="alice", email="alice@example.com", password=PASSWORD)
    cls.admin = User.objects.create_admin(username="admin1", email="admin1@example.com", password=PASSWORD)
    cls.other_admin = User.objects.create_admin(username="admin2", email="admin2@example.com", password=PASSWORD)
    cls.super_admin = User.objects.create_superuser(
        username="superadmin", email="superadmin@example.com", password=PASSWORD
    )


class OfficialRepositoryFormTests(TestCase):
    """Unit tests for OfficialRepositoryForm."""

    @classmethod
    def setUpTestData(cls):
        create_users(cls)

    def form(self, owner=None, **data):
        values = {"name": "nginx", "description": "", "visibility": Visibility.PUBLIC}
        values.update(data)
        return OfficialRepositoryForm(data=values, owner=owner or self.admin)

    def test_creates_official_repository_owned_by_admin(self):
        form = self.form(name="NGINX", description="Web server")

        self.assertTrue(form.is_valid(), form.errors)
        repository = form.save()

        self.assertTrue(repository.is_official)
        self.assertEqual(repository.owner, self.admin)
        self.assertEqual(repository.name, "nginx")
        self.assertEqual(repository.registry_path, "nginx")

    def test_duplicate_official_name_has_exactly_one_error(self):
        Repository.objects.create(owner=self.other_admin, name="nginx", is_official=True)

        form = self.form()

        self.assertFalse(form.is_valid())
        self.assertEqual(form.errors["name"], ["An official repository with this name already exists."])
        self.assertEqual(len(form.errors["name"]), 1)
        self.assertNotIn("__all__", form.errors)

    def test_duplicate_of_own_official_name_has_exactly_one_error(self):
        Repository.objects.create(owner=self.admin, name="nginx", is_official=True)

        form = self.form()

        self.assertFalse(form.is_valid())
        self.assertEqual(len(form.errors["name"]), 1)
        self.assertNotIn("__all__", form.errors)

    def test_same_name_as_user_repository_is_allowed(self):
        Repository.objects.create(owner=self.alice, name="nginx")

        self.assertTrue(self.form().is_valid())

    def test_invalid_name_is_rejected(self):
        form = self.form(name="-bad")

        self.assertFalse(form.is_valid())
        self.assertIn("name", form.errors)

    def test_owner_and_is_official_in_data_are_ignored(self):
        form = OfficialRepositoryForm(
            data={"name": "redis", "visibility": Visibility.PUBLIC, "owner": self.alice.pk, "is_official": "false"},
            owner=self.admin,
        )

        self.assertTrue(form.is_valid(), form.errors)
        repository = form.save()
        self.assertEqual(repository.owner, self.admin)
        self.assertTrue(repository.is_official)


class OfficialRepositoryModelTests(TestCase):
    """Unit tests for the unique_official_repository_name constraint and registry_path."""

    @classmethod
    def setUpTestData(cls):
        create_users(cls)

    def test_official_names_are_unique_across_admins(self):
        Repository.objects.create(owner=self.admin, name="nginx", is_official=True)

        with self.assertRaises(IntegrityError), transaction.atomic():
            Repository.objects.create(owner=self.other_admin, name="nginx", is_official=True)

    def test_official_and_user_repository_can_share_a_name(self):
        Repository.objects.create(owner=self.admin, name="nginx", is_official=True)
        Repository.objects.create(owner=self.alice, name="nginx")

        self.assertEqual(Repository.objects.filter(name="nginx").count(), 2)

    def test_registry_path_has_no_owner_prefix(self):
        official = Repository.objects.create(owner=self.admin, name="nginx", is_official=True)
        regular = Repository.objects.create(owner=self.alice, name="nginx")

        self.assertEqual(official.registry_path, "nginx")
        self.assertEqual(str(official), "nginx")
        self.assertEqual(regular.registry_path, "alice/nginx")


class OfficialRepositoryTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        create_users(cls)

    def setUp(self):
        self.repository = Repository.objects.create(
            owner=self.admin, name="nginx", description="Web server", is_official=True
        )

    def official_urls(self, repository=None):
        pk = (repository or self.repository).pk
        return [
            reverse("repositories:official_list"),
            reverse("repositories:official_create"),
            reverse("repositories:official_settings", args=[pk]),
            reverse("repositories:official_delete", args=[pk]),
        ]


class OfficialRepositoryAccessTests(OfficialRepositoryTestCase):
    """Only admins may open the official repository pages."""

    def test_anonymous_user_is_redirected_to_login(self):
        login_url = reverse(settings.LOGIN_URL)
        for url in self.official_urls():
            for method in (self.client.get, self.client.post):
                with self.subTest(url=url, method=method.__name__):
                    response = method(url)
                    self.assertRedirects(response, f"{login_url}?next={url}", fetch_redirect_response=False)

        self.assertTrue(Repository.objects.filter(pk=self.repository.pk).exists())

    def test_regular_user_is_forbidden(self):
        self.client.force_login(self.alice)
        for url in self.official_urls():
            for method in (self.client.get, self.client.post):
                with self.subTest(url=url, method=method.__name__):
                    self.assertEqual(method(url).status_code, 403)

        self.assertTrue(Repository.objects.filter(pk=self.repository.pk).exists())

    def test_admins_can_open_all_pages(self):
        for user in (self.admin, self.other_admin, self.super_admin):
            self.client.force_login(user)
            for url in self.official_urls():
                with self.subTest(user=user.username, url=url):
                    self.assertEqual(self.client.get(url).status_code, 200)

    def test_user_repository_is_not_found_on_official_urls(self):
        regular = Repository.objects.create(owner=self.alice, name="web")
        self.client.force_login(self.admin)

        for url in self.official_urls(regular)[2:]:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)

    def test_regular_urls_return_404_for_official_repository_to_regular_user(self):
        self.client.force_login(self.alice)

        for name in ("repositories:settings", "repositories:delete"):
            url = reverse(name, args=[self.repository.pk])
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)
                self.assertEqual(self.client.post(url, {"confirm_name": "nginx"}).status_code, 404)

        self.assertTrue(Repository.objects.filter(pk=self.repository.pk).exists())


class OfficialRepositoryListTests(OfficialRepositoryTestCase):
    url = reverse("repositories:official_list")

    def test_lists_all_official_repositories(self):
        private = Repository.objects.create(
            owner=self.other_admin, name="internal", is_official=True, visibility=Visibility.PRIVATE
        )
        Repository.objects.create(owner=self.alice, name="web")
        now = timezone.now()
        Repository.objects.filter(pk=self.repository.pk).update(updated_at=now - datetime.timedelta(hours=1))
        Repository.objects.filter(pk=private.pk).update(updated_at=now)
        self.client.force_login(self.admin)

        response = self.client.get(self.url)

        self.assertTemplateUsed(response, "repositories/official_repository_list.html")
        self.assertEqual(list(response.context["repositories"]), [private, self.repository])
        self.assertContains(response, "Docker Official Image")
        self.assertNotContains(response, "alice/web")

    def test_empty_list_message(self):
        Repository.objects.all().delete()
        self.client.force_login(self.admin)

        self.assertContains(self.client.get(self.url), "There are no official repositories yet.")

    def test_htmx_request_returns_only_the_list(self):
        for i in range(12):
            Repository.objects.create(owner=self.admin, name=f"image-{i:02d}", is_official=True)
        self.client.force_login(self.admin)

        response = self.client.get(self.url, {"page": 2}, headers={"HX-Request": "true"})

        self.assertTemplateUsed(response, "repositories/partials/official_repository_content.html")
        self.assertTemplateNotUsed(response, "repositories/official_repository_list.html")
        self.assertEqual(len(response.context["repositories"]), 1)

    def test_header_links_to_official_list_only_for_admins(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("core:home")), f'href="{self.url}"')

        self.client.force_login(self.alice)
        self.assertNotContains(self.client.get(reverse("core:home")), f'href="{self.url}"')


class OfficialRepositoryCreateTests(OfficialRepositoryTestCase):
    url = reverse("repositories:official_create")

    def test_form_shows_path_without_prefix(self):
        self.client.force_login(self.admin)

        response = self.client.get(self.url)

        self.assertContains(response, "Create official repository")
        self.assertContains(response, f'action="{self.url}"')
        self.assertNotContains(response, "admin1/&lt;name&gt;")

    def test_admin_creates_official_repository(self):
        self.client.force_login(self.admin)

        with self.assertLogs("repositories.views", "INFO") as logs:
            response = self.client.post(
                self.url,
                {"name": "Redis", "description": "Cache", "visibility": Visibility.PRIVATE},
                follow=True,
            )

        repository = Repository.objects.get(name="redis")
        self.assertTrue(repository.is_official)
        self.assertEqual(repository.owner, self.admin)
        self.assertEqual(repository.visibility, Visibility.PRIVATE)
        self.assertRedirects(response, reverse("repositories:official_list"))
        self.assertContains(response, "Official repository redis has been created.")
        self.assertIn("Official repository created: path=redis", logs.output[-1])
        self.assertEqual(logs.records[-1].repo_id, repository.pk)

    def test_super_admin_creates_official_repository(self):
        self.client.force_login(self.super_admin)

        self.client.post(self.url, {"name": "redis", "visibility": Visibility.PUBLIC})

        self.assertTrue(Repository.objects.filter(name="redis", is_official=True, owner=self.super_admin).exists())

    def test_duplicate_name_from_another_admin_shows_one_error(self):
        self.client.force_login(self.other_admin)

        response = self.client.post(self.url, {"name": "nginx", "visibility": Visibility.PUBLIC})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["form"].errors["name"], ["An official repository with this name already exists."])
        self.assertEqual(Repository.objects.filter(name="nginx").count(), 1)


class OfficialRepositorySettingsTests(OfficialRepositoryTestCase):
    def url(self):
        return reverse("repositories:official_settings", args=[self.repository.pk])

    def test_page_uses_official_urls(self):
        self.client.force_login(self.other_admin)

        response = self.client.get(self.url())

        self.assertContains(response, f'action="{self.url()}"')
        self.assertContains(response, reverse("repositories:official_delete", args=[self.repository.pk]))
        self.assertNotContains(response, reverse("repositories:settings", args=[self.repository.pk]))

    def test_another_admin_updates_official_repository(self):
        self.client.force_login(self.other_admin)

        with self.assertLogs("repositories.views", "INFO") as logs:
            response = self.client.post(
                self.url(), {"description": "Updated", "visibility": Visibility.PRIVATE}, follow=True
            )

        self.repository.refresh_from_db()
        self.assertEqual(self.repository.description, "Updated")
        self.assertEqual(self.repository.visibility, Visibility.PRIVATE)
        self.assertTrue(self.repository.is_official)
        self.assertEqual(self.repository.owner, self.admin)
        self.assertRedirects(response, reverse("repositories:detail", args=[self.repository.pk]))
        self.assertIn("Official repository settings updated: path=nginx", logs.output[-1])
        self.assertEqual(logs.records[-1].repo_id, self.repository.pk)

    def test_name_cannot_be_changed(self):
        self.client.force_login(self.admin)

        self.client.post(self.url(), {"name": "other", "description": "", "visibility": Visibility.PUBLIC})

        self.repository.refresh_from_db()
        self.assertEqual(self.repository.name, "nginx")


class OfficialRepositoryDeleteTests(OfficialRepositoryTestCase):
    def setUp(self):
        super().setUp()
        Tag.objects.create(repository=self.repository, name="latest", digest="sha256:a", pushed_at=timezone.now())
        self.registry = Mock()
        self.registry.delete_repository.return_value = 1
        patcher = patch(VIEWS_CLIENT, return_value=self.registry)
        patcher.start()
        self.addCleanup(patcher.stop)

    def url(self):
        return reverse("repositories:official_delete", args=[self.repository.pk])

    def delete(self, confirm_name="nginx"):
        return self.client.post(self.url(), {"confirm_name": confirm_name}, follow=True)

    def test_page_uses_official_urls(self):
        self.client.force_login(self.admin)

        response = self.client.get(self.url())

        self.assertContains(response, f'action="{self.url()}"')
        self.assertContains(response, reverse("repositories:official_settings", args=[self.repository.pk]))

    def test_another_admin_deletes_official_repository(self):
        self.client.force_login(self.other_admin)

        with self.assertLogs("repositories.views", "INFO") as logs:
            response = self.delete()

        self.registry.delete_repository.assert_called_once_with("nginx")
        self.assertRedirects(response, reverse("repositories:official_list"))
        self.assertContains(response, "Repository nginx has been deleted.")
        self.assertFalse(Repository.objects.filter(pk=self.repository.pk).exists())
        self.assertFalse(Tag.objects.exists())
        self.assertIn("Official repository deleted: path=nginx", logs.output[-1])
        self.assertEqual(logs.records[-1].repo_id, self.repository.pk)

    def test_wrong_name_deletes_nothing(self):
        self.client.force_login(self.admin)

        response = self.delete(confirm_name="nginx2")

        self.assertEqual(response.status_code, 200)
        self.registry.delete_repository.assert_not_called()
        self.assertTrue(Repository.objects.filter(pk=self.repository.pk).exists())

    def test_repository_is_kept_when_registry_is_unavailable(self):
        self.registry.delete_repository.side_effect = RegistryError("Connection refused")
        self.client.force_login(self.admin)

        with self.assertLogs("repositories.views", "WARNING") as logs:
            response = self.delete()

        self.assertEqual(response.status_code, 503)
        self.assertContains(response, "The repository was kept", status_code=503)
        self.assertTrue(Repository.objects.filter(pk=self.repository.pk).exists())
        self.assertTrue(Tag.objects.exists())
        self.assertIn("Registry unavailable, official repository not deleted: path=nginx", logs.output[0])
        self.assertEqual(logs.records[0].repo_id, self.repository.pk)


class OfficialRepositoryVisibilityTests(OfficialRepositoryTestCase):
    """Private official repositories are visible only to admins."""

    def setUp(self):
        super().setUp()
        self.private = Repository.objects.create(
            owner=self.admin, name="internal", is_official=True, visibility=Visibility.PRIVATE
        )
        Tag.objects.create(repository=self.private, name="1.0", digest="sha256:b", pushed_at=timezone.now())

    def page_urls(self, repository):
        return [
            reverse("repositories:detail", args=[repository.pk]),
            reverse("repositories:tags", args=[repository.pk]),
        ]

    def test_admins_see_private_official_repository(self):
        for user in (self.admin, self.other_admin, self.super_admin):
            self.client.force_login(user)
            for url in self.page_urls(self.private):
                with self.subTest(user=user.username, url=url):
                    response = self.client.get(url)
                    self.assertEqual(response.status_code, 200)
                    self.assertContains(response, "internal")
                    self.assertNotContains(response, "admin1/internal")

    def test_regular_user_gets_404(self):
        self.client.force_login(self.alice)
        for url in self.page_urls(self.private):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)

    def test_anonymous_user_gets_404(self):
        for url in self.page_urls(self.private):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)

    def test_everyone_sees_public_official_repository(self):
        self.client.force_login(self.alice)
        detail_url, tags_url = self.page_urls(self.repository)

        detail = self.client.get(detail_url)
        self.assertContains(detail, "Docker Official Image")
        self.assertNotContains(detail, "admin1/nginx")

        tags = self.client.get(tags_url)
        self.assertContains(tags, "registry.example.com/nginx:&lt;tag&gt;")
        self.assertNotContains(tags, "admin1/nginx")

    def test_admin_does_not_see_other_users_private_repository(self):
        private = Repository.objects.create(owner=self.alice, name="secret", visibility=Visibility.PRIVATE)
        self.client.force_login(self.admin)

        for url in self.page_urls(private):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)


class OfficialRepositoryDetailSettingsButtonTests(OfficialRepositoryTestCase):
    """The Settings button of an official repository always leads to official_settings."""

    def detail(self, repository):
        return self.client.get(reverse("repositories:detail", args=[repository.pk]))

    def test_owner_admin_gets_official_settings_link(self):
        self.client.force_login(self.admin)

        response = self.detail(self.repository)

        self.assertContains(response, reverse("repositories:official_settings", args=[self.repository.pk]))
        self.assertNotContains(response, reverse("repositories:settings", args=[self.repository.pk]))

    def test_other_admins_get_official_settings_link(self):
        for user in (self.other_admin, self.super_admin):
            self.client.force_login(user)
            with self.subTest(user=user.username):
                self.assertContains(
                    self.detail(self.repository),
                    reverse("repositories:official_settings", args=[self.repository.pk]),
                )

    def test_regular_user_gets_no_settings_link(self):
        self.client.force_login(self.alice)

        response = self.detail(self.repository)

        self.assertNotContains(response, reverse("repositories:official_settings", args=[self.repository.pk]))
        self.assertNotContains(response, reverse("repositories:settings", args=[self.repository.pk]))

    def test_owner_of_user_repository_still_gets_regular_settings_link(self):
        regular = Repository.objects.create(owner=self.alice, name="web")
        self.client.force_login(self.alice)

        response = self.detail(regular)

        self.assertContains(response, reverse("repositories:settings", args=[regular.pk]))
        self.assertNotContains(response, reverse("repositories:official_settings", args=[regular.pk]))


@override_settings(CACHES=LOCMEM_CACHE)
class OfficialRepositoryExploreTests(TestCase):
    """Official repositories in Explore, with the Redis fragment cache in place."""

    url = reverse("repository_search")

    @classmethod
    def setUpTestData(cls):
        create_users(cls)
        Repository.objects.create(owner=cls.alice, name="web")

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def create_official(self, name, visibility=Visibility.PUBLIC):
        self.client.force_login(self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                reverse("repositories:official_create"), {"name": name, "visibility": visibility}
            )
        return Repository.objects.get(name=name, is_official=True)

    def search(self, user=None, **params):
        if user is None:
            self.client.logout()
        else:
            self.client.force_login(user)
        return self.client.get(self.url, params)

    def test_new_official_repository_appears_in_official_filter(self):
        # Warm up the cache before the repository exists.
        self.assertNotContains(self.search(official="1"), "nginx")

        repository = self.create_official("nginx")

        response = self.search(official="1")
        self.assertEqual([item.pk for item in response.context["repositories"]], [repository.pk])
        self.assertContains(response, "Docker Official Image")
        self.assertNotContains(response, "admin1/nginx")
        self.assertNotIn(repository, self.search(official="0").context["repositories"])

    def test_private_official_repository_is_not_in_explore_even_for_admins(self):
        self.create_official("internal", visibility=Visibility.PRIVATE)

        for user in (None, self.alice, self.admin, self.super_admin):
            for params in ({}, {"official": "1"}, {"q": "internal"}):
                with self.subTest(user=user and user.username, params=params):
                    response = self.search(user, **params)
                    self.assertNotIn(
                        "internal", [item.name for item in response.context["repositories"]]
                    )

    def test_official_repository_made_private_disappears_from_explore(self):
        repository = self.create_official("nginx")
        self.assertContains(self.search(official="1"), "nginx")

        self.client.force_login(self.other_admin)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                reverse("repositories:official_settings", args=[repository.pk]),
                {"description": "", "visibility": Visibility.PRIVATE},
            )

        self.assertNotContains(self.search(official="1"), "nginx")


@token_settings()
class OfficialRepositoryTokenTests(TestCase):
    """Registry tokens for an official repository created through the admin page."""

    @classmethod
    def setUpTestData(cls):
        create_users(cls)

    def setUp(self):
        self.client.force_login(self.admin)
        self.client.post(reverse("repositories:official_create"), {"name": "nginx", "visibility": Visibility.PUBLIC})
        self.client.logout()

    def access(self, user=None):
        headers = basic_auth(user, PASSWORD) if user else {}
        response = self.client.get(
            reverse("registry_token"), {"service": SERVICE, "scope": "repository:nginx:pull,push"}, **headers
        )
        self.assertEqual(response.status_code, 200)
        return decode(response.json()["token"])["access"]

    def test_admins_can_push_and_pull(self):
        for username in ("admin1", "admin2", "superadmin"):
            with self.subTest(user=username):
                self.assertEqual(
                    self.access(username), [{"type": "repository", "name": "nginx", "actions": ["pull", "push"]}]
                )

    def test_regular_user_can_only_pull(self):
        self.assertEqual(self.access("alice"), [{"type": "repository", "name": "nginx", "actions": ["pull"]}])

    def test_anonymous_user_can_only_pull(self):
        self.assertEqual(self.access(), [{"type": "repository", "name": "nginx", "actions": ["pull"]}])

    def test_owner_prefixed_path_gets_no_access(self):
        response = self.client.get(
            reverse("registry_token"),
            {"service": SERVICE, "scope": "repository:admin1/nginx:pull,push"},
            **basic_auth("admin1", PASSWORD),
        )

        self.assertEqual(decode(response.json()["token"])["access"], [])
