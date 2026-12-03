from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.shortcuts import resolve_url
from django.test import TestCase
from django.urls import reverse

from accounts.models import ADMIN_ROLES, Role
from repositories.models import Repository, RepositoryStar, Visibility

User = get_user_model()


def make_user(username, role=Role.REGULAR_USER):
    return User.objects.create_user(username=username, email=f"{username}@example.com", password="test-pass-123", role=role)

def make_repository(owner, name, visibility=Visibility.PUBLIC):
    return Repository.objects.create(owner=owner, name=name, visibility=visibility)


class StarTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = make_user("owner")
        cls.alice = make_user("alice")
        cls.bob = make_user("bob")
        cls.public_repo = make_repository(cls.owner, "public-app")
        cls.private_repo = make_repository(cls.owner, "secret-app", Visibility.PRIVATE)

    @staticmethod
    def star_url(repository):
        return reverse("repositories:star", args=[repository.pk])

    @staticmethod
    def detail_url(repository):
        return reverse("repositories:detail", args=[repository.pk])

    @staticmethod
    def star_records(repository):
        return RepositoryStar.objects.filter(repository=repository)


class RepositoryStarToggleViewTests(StarTestCase):
    def test_anonymous_user_is_redirected_to_login(self):
        url = self.star_url(self.public_repo)

        response = self.client.post(url)

        self.assertRedirects(response, f"{resolve_url(settings.LOGIN_URL)}?next={url}", fetch_redirect_response=False)
        self.assertEqual(RepositoryStar.objects.count(), 0)

    def test_admins_get_403(self):
        for index, role in enumerate(ADMIN_ROLES):
            with self.subTest(role=role):
                admin = make_user(f"admin{index}", role)
                self.client.force_login(admin)

                response = self.client.post(self.star_url(self.public_repo))

                self.assertEqual(response.status_code, 403)
                self.assertEqual(RepositoryStar.objects.count(), 0)

    def test_owner_cannot_star_own_repository(self):
        self.client.force_login(self.owner)

        response = self.client.post(self.star_url(self.public_repo))

        self.assertEqual(response.status_code, 403)
        self.assertEqual(RepositoryStar.objects.count(), 0)

    def test_private_repository_returns_404(self):
        self.client.force_login(self.alice)

        response = self.client.post(self.star_url(self.private_repo))

        self.assertEqual(response.status_code, 404)
        self.assertEqual(RepositoryStar.objects.count(), 0)

    def test_missing_repository_returns_404(self):
        self.client.force_login(self.alice)

        response = self.client.post(reverse("repositories:star", args=[999999]))

        self.assertEqual(response.status_code, 404)

    def test_get_is_not_allowed(self):
        self.client.force_login(self.alice)

        response = self.client.get(self.star_url(self.public_repo))

        self.assertEqual(response.status_code, 405)
        self.assertEqual(RepositoryStar.objects.count(), 0)

    def test_first_post_creates_star_and_redirects_to_detail(self):
        self.client.force_login(self.alice)

        response = self.client.post(self.star_url(self.public_repo))

        self.assertRedirects(response, self.detail_url(self.public_repo), fetch_redirect_response=False)
        self.assertTrue(RepositoryStar.objects.filter(repository=self.public_repo, user=self.alice).exists())

    def test_second_post_removes_star(self):
        self.client.force_login(self.alice)
        url = self.star_url(self.public_repo)

        self.client.post(url)
        response = self.client.post(url)

        self.assertRedirects(response, self.detail_url(self.public_repo), fetch_redirect_response=False)
        self.assertEqual(self.star_records(self.public_repo).count(), 0)

    def test_stars_from_different_users_are_counted_separately(self):
        for user in (self.alice, self.bob):
            self.client.force_login(user)
            self.client.post(self.star_url(self.public_repo))

        self.assertEqual(self.star_records(self.public_repo).count(), 2)

    def test_unstarring_does_not_affect_other_users_stars(self):
        RepositoryStar.objects.create(repository=self.public_repo, user=self.bob)
        RepositoryStar.objects.create(repository=self.public_repo, user=self.alice)
        self.client.force_login(self.alice)

        self.client.post(self.star_url(self.public_repo))

        remaining = list(self.star_records(self.public_repo).values_list("user", flat=True))
        self.assertEqual(remaining, [self.bob.pk])

    def test_starring_does_not_change_updated_at(self):
        before = self.public_repo.updated_at
        self.client.force_login(self.alice)

        self.client.post(self.star_url(self.public_repo))

        self.public_repo.refresh_from_db()
        self.assertEqual(self.public_repo.updated_at, before)

    def test_htmx_star_returns_fragment_with_starred_button_and_count(self):
        self.client.force_login(self.alice)

        response = self.client.post(self.star_url(self.public_repo), HTTP_HX_REQUEST="true")

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "repositories/partials/star_toggle_response.html")
        self.assertTemplateUsed(response, "repositories/partials/star_button.html")
        self.assertTemplateUsed(response, "repositories/partials/star_summary.html")
        self.assertTrue(response.context["is_starred"])
        self.assertEqual(response.context["repository"].star_count, 1)
        self.assertContains(response, 'aria-pressed="true"')
        self.assertContains(response, 'hx-swap-oob="true"')
        self.assertTrue(RepositoryStar.objects.filter(repository=self.public_repo, user=self.alice).exists())

    def test_htmx_unstar_returns_fragment_with_unstarred_button(self):
        RepositoryStar.objects.create(repository=self.public_repo, user=self.alice)
        self.client.force_login(self.alice)

        response = self.client.post(self.star_url(self.public_repo), HTTP_HX_REQUEST="true")

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["is_starred"])
        self.assertEqual(response.context["repository"].star_count, 0)
        self.assertContains(response, 'aria-pressed="false"')
        self.assertEqual(self.star_records(self.public_repo).count(), 0)

    def test_htmx_star_count_includes_stars_from_other_users(self):
        RepositoryStar.objects.create(repository=self.public_repo, user=self.bob)
        self.client.force_login(self.alice)

        response = self.client.post(self.star_url(self.public_repo), HTTP_HX_REQUEST="true")

        self.assertEqual(response.context["repository"].star_count, 2)

    def test_htmx_request_without_permission_does_not_create_star(self):
        self.client.force_login(self.owner)

        response = self.client.post(self.star_url(self.public_repo), HTTP_HX_REQUEST="true")

        self.assertEqual(response.status_code, 403)
        self.assertEqual(RepositoryStar.objects.count(), 0)


class RepositoryDetailStarTests(StarTestCase):
    def setUp(self):
        patcher = patch("repositories.views.get_registry_client")
        registry_factory = patcher.start()
        registry_factory.return_value.list_tags.return_value = []
        self.addCleanup(patcher.stop)

    def get_detail(self, repository):
        return self.client.get(self.detail_url(repository))

    def test_regular_user_sees_star_button_on_someone_elses_public_repository(self):
        self.client.force_login(self.alice)

        response = self.get_detail(self.public_repo)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["can_star"])
        self.assertFalse(response.context["is_starred"])
        self.assertContains(response, 'id="star-button"')
        self.assertContains(response, 'aria-pressed="false"')
        self.assertContains(response, self.star_url(self.public_repo))

    def test_starred_repository_shows_starred_state(self):
        RepositoryStar.objects.create(repository=self.public_repo, user=self.alice)
        self.client.force_login(self.alice)

        response = self.get_detail(self.public_repo)

        self.assertTrue(response.context["is_starred"])
        self.assertContains(response, "is-starred")
        self.assertContains(response, 'aria-pressed="true"')

    def test_star_state_is_per_user(self):
        RepositoryStar.objects.create(repository=self.public_repo, user=self.bob)
        self.client.force_login(self.alice)

        response = self.get_detail(self.public_repo)

        self.assertFalse(response.context["is_starred"])
        self.assertEqual(response.context["repository"].star_count, 1)

    def test_star_count_counts_distinct_users(self):
        RepositoryStar.objects.create(repository=self.public_repo, user=self.alice)
        RepositoryStar.objects.create(repository=self.public_repo, user=self.bob)
        self.client.force_login(self.alice)

        response = self.get_detail(self.public_repo)

        self.assertEqual(response.context["repository"].star_count, 2)

    def test_owner_sees_settings_but_not_star_button(self):
        self.client.force_login(self.owner)

        response = self.get_detail(self.public_repo)

        self.assertFalse(response.context["can_star"])
        self.assertContains(response, reverse("repositories:settings", args=[self.public_repo.pk]))
        self.assertNotContains(response, 'id="star-button"')

    def test_admins_do_not_see_star_button(self):
        for index, role in enumerate(ADMIN_ROLES):
            with self.subTest(role=role):
                self.client.force_login(make_user(f"admin{index}", role))

                response = self.get_detail(self.public_repo)

                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.context["can_star"])
                self.assertNotContains(response, 'id="star-button"')

    def test_anonymous_user_sees_count_but_no_star_button(self):
        RepositoryStar.objects.create(repository=self.public_repo, user=self.alice)

        response = self.get_detail(self.public_repo)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["can_star"])
        self.assertEqual(response.context["repository"].star_count, 1)
        self.assertNotContains(response, 'id="star-button"')