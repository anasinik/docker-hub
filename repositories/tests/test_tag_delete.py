import datetime
from unittest.mock import Mock, patch

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from repositories.models import Repository, Tag, Visibility
from repositories.services.registry.base import RegistryError
from repositories.views import can_manage_repository

PASSWORD = "Tr1cky-pass-2026"
VIEWS_CLIENT = "repositories.views.get_registry_client"
DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64
PUSHED_AT = timezone.make_aware(datetime.datetime(2026, 12, 1, 12, 0))


def create_users(cls):
    cls.alice = User.objects.create_user(username="alice", email="alice@example.com", password=PASSWORD)
    cls.bob = User.objects.create_user(username="bob1", email="bob@example.com", password=PASSWORD)
    cls.admin = User.objects.create_admin(username="admin1", email="admin1@example.com", password=PASSWORD)
    cls.other_admin = User.objects.create_admin(username="admin2", email="admin2@example.com", password=PASSWORD)
    cls.super_admin = User.objects.create_superuser(
        username="superadmin", email="superadmin@example.com", password=PASSWORD
    )


def create_tag(repository, name, digest=DIGEST_A, minutes_ago=0):
    return Tag.objects.create(
        repository=repository,
        name=name,
        digest=digest,
        size=1024,
        pushed_at=PUSHED_AT - datetime.timedelta(minutes=minutes_ago),
    )


class CanManageRepositoryTests(TestCase):
    """Unit tests for can_manage_repository."""

    @classmethod
    def setUpTestData(cls):
        create_users(cls)
        cls.public = Repository.objects.create(owner=cls.alice, name="web")
        cls.private = Repository.objects.create(owner=cls.alice, name="secret", visibility=Visibility.PRIVATE)
        cls.official = Repository.objects.create(owner=cls.admin, name="nginx", is_official=True)

    def test_owner_manages_own_repositories(self):
        for repository in (self.public, self.private):
            with self.subTest(repository=repository.name):
                self.assertTrue(can_manage_repository(self.alice, repository))

    def test_other_users_and_admins_do_not_manage_user_repositories(self):
        for user in (self.bob, self.admin, self.super_admin, AnonymousUser()):
            for repository in (self.public, self.private):
                with self.subTest(user=str(user), repository=repository.name):
                    self.assertFalse(can_manage_repository(user, repository))

    def test_every_admin_manages_official_repositories(self):
        for user in (self.admin, self.other_admin, self.super_admin):
            with self.subTest(user=user.username):
                self.assertTrue(can_manage_repository(user, self.official))

    def test_regular_and_anonymous_users_do_not_manage_official_repositories(self):
        for user in (self.alice, self.bob, AnonymousUser()):
            with self.subTest(user=str(user)):
                self.assertFalse(can_manage_repository(user, self.official))


class TagsWithSameDigestTests(TestCase):
    """Unit tests for Tag.tags_with_same_digest."""

    @classmethod
    def setUpTestData(cls):
        create_users(cls)
        cls.repository = Repository.objects.create(owner=cls.alice, name="web")
        cls.other_repository = Repository.objects.create(owner=cls.alice, name="api")

    def test_returns_other_tags_with_same_digest_sorted_by_name(self):
        tag = create_tag(self.repository, "latest")
        create_tag(self.repository, "1.0")
        create_tag(self.repository, "stable")
        create_tag(self.repository, "2.0", digest=DIGEST_B)
        create_tag(self.other_repository, "latest")

        names = [other.name for other in tag.tags_with_same_digest()]

        self.assertEqual(names, ["1.0", "stable"])

    def test_empty_when_no_other_tag_has_the_digest(self):
        tag = create_tag(self.repository, "latest")
        create_tag(self.repository, "2.0", digest=DIGEST_B)

        self.assertFalse(tag.tags_with_same_digest().exists())


class TagDeleteTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        create_users(cls)

    def setUp(self):
        self.repository = Repository.objects.create(owner=self.alice, name="web", visibility=Visibility.PRIVATE)
        self.public = Repository.objects.create(owner=self.alice, name="site")
        self.official = Repository.objects.create(owner=self.admin, name="nginx", is_official=True)

        self.latest = create_tag(self.repository, "latest")
        self.v1 = create_tag(self.repository, "1.0", minutes_ago=5)
        self.v2 = create_tag(self.repository, "2.0", digest=DIGEST_B, minutes_ago=10)
        self.public_tag = create_tag(self.public, "latest")
        self.official_tag = create_tag(self.official, "1.27")

        self.registry = Mock()
        self.registry.delete_manifest.return_value = True
        patcher = patch(VIEWS_CLIENT, return_value=self.registry)
        patcher.start()
        self.addCleanup(patcher.stop)

    def url(self, tag=None, repository=None):
        tag = tag or self.latest
        repository = repository or tag.repository
        return reverse("repositories:tag_delete", args=[repository.pk, tag.pk])

    def tags_url(self, repository=None):
        return reverse("repositories:tags", args=[(repository or self.repository).pk])

    def tag_names(self, repository=None):
        return set(Tag.objects.filter(repository=repository or self.repository).values_list("name", flat=True))


class TagDeleteTests(TagDeleteTestCase):
    """Integration tests for deleting a tag, using the test client."""

    def test_owner_deletes_tag(self):
        self.client.force_login(self.alice)

        response = self.client.post(self.url(self.v2), follow=True)

        self.assertRedirects(response, self.tags_url())
        self.registry.delete_manifest.assert_called_once_with("alice/web", DIGEST_B)
        self.assertEqual(self.tag_names(), {"latest", "1.0"})
        self.assertContains(response, "Tag alice/web:2.0 has been deleted.")

    def test_tags_with_same_digest_are_deleted_together(self):
        self.client.force_login(self.alice)

        with self.assertLogs("repositories.views", "INFO") as logs:
            response = self.client.post(self.url(self.latest), follow=True)

        self.registry.delete_manifest.assert_called_once_with("alice/web", DIGEST_A)
        self.assertEqual(self.tag_names(), {"2.0"})
        self.assertEqual(self.tag_names(self.public), {"latest"})
        self.assertContains(response, "Tag alice/web:latest has been deleted. Also deleted (same image): 1.0.")
        self.assertIn(f"Tag deleted: path=alice/web tags=1.0,latest digest={DIGEST_A}", logs.output[-1])
        self.assertEqual(logs.records[-1].repo_id, self.repository.pk)

    def test_confirmation_page_lists_tags_with_same_digest(self):
        self.client.force_login(self.alice)

        response = self.client.get(self.url(self.latest))

        self.assertTemplateUsed(response, "repositories/tag_confirm_delete.html")
        self.assertContains(response, "alice/web:latest")
        self.assertContains(response, DIGEST_A)
        self.assertContains(response, "These tags point to the same image and will be deleted too:")
        self.assertContains(response, "<code>alice/web:1.0</code>", html=True)
        self.assertNotContains(response, "alice/web:2.0")
        self.assertContains(response, "This cannot be undone.")
        self.assertContains(response, f'href="{self.tags_url()}"')
        self.assertEqual([tag.name for tag in response.context["same_digest_tags"]], ["1.0"])

    def test_confirmation_page_without_other_tags(self):
        self.client.force_login(self.alice)

        response = self.client.get(self.url(self.v2))

        self.assertNotContains(response, "will be deleted too")
        self.assertEqual(response.context["same_digest_tags"], [])

    def test_get_deletes_nothing(self):
        self.client.force_login(self.alice)

        self.client.get(self.url())

        self.registry.delete_manifest.assert_not_called()
        self.assertEqual(self.tag_names(), {"latest", "1.0", "2.0"})

    def test_tag_is_kept_when_registry_is_unavailable(self):
        self.registry.delete_manifest.side_effect = RegistryError("Connection refused")
        self.client.force_login(self.alice)

        with self.assertLogs("repositories.views", "WARNING") as logs:
            response = self.client.post(self.url(self.latest))

        self.assertEqual(response.status_code, 503)
        self.assertContains(response, "The tag was kept", status_code=503)
        self.assertEqual(self.tag_names(), {"latest", "1.0", "2.0"})
        self.assertIn("Registry unavailable, tag not deleted: path=alice/web tag=latest", logs.output[0])
        self.assertEqual(logs.records[0].repo_id, self.repository.pk)

    def test_unavailable_registry_page_still_lists_tags_with_same_digest(self):
        self.registry.delete_manifest.side_effect = RegistryError("Connection refused")
        self.client.force_login(self.alice)

        with self.assertLogs("repositories.views", "WARNING"):
            response = self.client.post(self.url(self.latest))

        self.assertTemplateUsed(response, "repositories/tag_confirm_delete.html")
        self.assertEqual(response.context["tag"], self.latest)
        self.assertEqual([tag.name for tag in response.context["same_digest_tags"]], ["1.0"])
        self.assertContains(response, "will be deleted too", status_code=503)
        self.assertContains(response, "<code>alice/web:1.0</code>", html=True, status_code=503)

    def test_tags_are_deleted_when_registry_no_longer_has_the_manifest(self):
        self.registry.delete_manifest.return_value = False
        self.client.force_login(self.alice)

        with self.assertLogs("repositories.views", "INFO") as logs:
            response = self.client.post(self.url(self.latest))

        self.assertRedirects(response, self.tags_url(), fetch_redirect_response=False)
        self.assertEqual(self.tag_names(), {"2.0"})
        self.assertIn("registry_deleted=False", logs.output[-1])


class TagDeleteAccessTests(TagDeleteTestCase):
    """Only the owner (any admin for official repositories) may delete tags; others get 404."""

    def assert_not_found(self, url):
        for method in (self.client.get, self.client.post):
            with self.subTest(url=url, method=method.__name__):
                self.assertEqual(method(url).status_code, 404)

    def test_anonymous_user_is_redirected_to_login(self):
        login_url = reverse(settings.LOGIN_URL)
        for url in (self.url(), self.url(self.official_tag)):
            for method in (self.client.get, self.client.post):
                with self.subTest(url=url, method=method.__name__):
                    response = method(url)
                    self.assertRedirects(response, f"{login_url}?next={url}", fetch_redirect_response=False)

        self.registry.delete_manifest.assert_not_called()

    def test_other_user_gets_404_for_private_repository(self):
        self.client.force_login(self.bob)

        self.assert_not_found(self.url())

        self.assertEqual(self.tag_names(), {"latest", "1.0", "2.0"})

    def test_other_user_gets_404_for_public_repository(self):
        self.client.force_login(self.bob)

        self.assert_not_found(self.url(self.public_tag))

        self.registry.delete_manifest.assert_not_called()
        self.assertEqual(self.tag_names(self.public), {"latest"})

    def test_admins_get_404_for_user_repositories(self):
        for admin in (self.admin, self.super_admin):
            self.client.force_login(admin)
            self.assert_not_found(self.url())
            self.assert_not_found(self.url(self.public_tag))

        self.registry.delete_manifest.assert_not_called()

    def test_regular_user_gets_404_for_official_repository(self):
        self.client.force_login(self.alice)

        self.assert_not_found(self.url(self.official_tag))

        self.assertTrue(Tag.objects.filter(pk=self.official_tag.pk).exists())

    def test_tag_of_another_repository_is_not_found(self):
        self.client.force_login(self.alice)

        self.assert_not_found(self.url(self.public_tag, repository=self.repository))

        self.assertTrue(Tag.objects.filter(pk=self.public_tag.pk).exists())

    def test_missing_tag_and_repository_are_not_found(self):
        self.client.force_login(self.alice)

        self.assert_not_found(reverse("repositories:tag_delete", args=[self.repository.pk, 9999]))
        self.assert_not_found(reverse("repositories:tag_delete", args=[9999, self.latest.pk]))

    def test_other_admins_delete_official_repository_tags(self):
        for user, digest_char in ((self.other_admin, "c"), (self.super_admin, "d")):
            tag = create_tag(self.official, f"by-{user.username}", digest="sha256:" + digest_char * 64)
            self.client.force_login(user)
            with self.subTest(user=user.username):
                response = self.client.post(self.url(tag))

                self.assertRedirects(response, self.tags_url(self.official), fetch_redirect_response=False)
                self.registry.delete_manifest.assert_called_with("nginx", tag.digest)
                self.assertFalse(Tag.objects.filter(pk=tag.pk).exists())

        self.assertTrue(Tag.objects.filter(pk=self.official_tag.pk).exists())

    def test_official_repository_path_has_no_owner_prefix(self):
        self.client.force_login(self.admin)

        confirm = self.client.get(self.url(self.official_tag))
        response = self.client.post(self.url(self.official_tag), follow=True)

        self.assertContains(confirm, "<code>nginx:1.27</code>", html=True)
        self.registry.delete_manifest.assert_called_once_with("nginx", DIGEST_A)
        self.assertContains(response, "Tag nginx:1.27 has been deleted.")


class TagListDeleteButtonTests(TagDeleteTestCase):
    """The Delete button on the tag list is shown only to users who may delete tags."""

    def delete_link(self, tag):
        return f'href="{self.url(tag)}"'

    def test_owner_sees_delete_buttons(self):
        self.client.force_login(self.alice)

        response = self.client.get(self.tags_url())

        self.assertTrue(response.context["can_delete_tags"])
        for tag in (self.latest, self.v1, self.v2):
            self.assertContains(response, self.delete_link(tag))
        self.assertContains(response, 'hx-boost="false"')

    def test_htmx_partial_has_delete_buttons(self):
        self.client.force_login(self.alice)

        response = self.client.get(self.tags_url(), headers={"HX-Request": "true"})

        self.assertTemplateUsed(response, "repositories/partials/tag_content.html")
        self.assertContains(response, self.delete_link(self.latest))

    def test_others_do_not_see_delete_buttons(self):
        for user in (self.bob, self.admin, None):
            if user is None:
                self.client.logout()
            else:
                self.client.force_login(user)
            with self.subTest(user=user and user.username):
                response = self.client.get(self.tags_url(self.public))

                self.assertFalse(response.context["can_delete_tags"])
                self.assertNotContains(response, self.delete_link(self.public_tag))
                self.assertNotContains(response, "tag-actions")

    def test_admins_see_delete_buttons_on_official_repository(self):
        for user in (self.admin, self.other_admin, self.super_admin):
            self.client.force_login(user)
            with self.subTest(user=user.username):
                self.assertContains(self.client.get(self.tags_url(self.official)), self.delete_link(self.official_tag))

    def test_regular_user_does_not_see_delete_buttons_on_official_repository(self):
        self.client.force_login(self.alice)

        response = self.client.get(self.tags_url(self.official))

        self.assertNotContains(response, self.delete_link(self.official_tag))

    def test_repository_page_has_no_delete_button(self):
        self.client.force_login(self.alice)

        response = self.client.get(reverse("repositories:detail", args=[self.repository.pk]))

        self.assertNotContains(response, self.delete_link(self.latest))
