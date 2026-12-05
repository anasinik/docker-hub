import re

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import Badge, User
from repositories.models import Repository, Visibility

PASSWORD = "Tr1cky-pass-2026"

LIST_TEMPLATE = "repositories/partials/repository_list.html"
VERIFIED_CARD_BADGE = "repo-badge-verified"
LOCMEM_CACHE = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "repository-search-cache-tests",
    }
}


def star_counts(response):
    return re.findall(r"</svg>\s*(\d+)\s*</span>", response.content.decode())


@override_settings(CACHES=LOCMEM_CACHE)
class SearchCacheTestCase(TestCase):
    url = reverse("repository_search")

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def assertListRendered(self, response):
        self.assertTemplateUsed(response, LIST_TEMPLATE)

    def assertListCached(self, response):
        self.assertTemplateNotUsed(response, LIST_TEMPLATE)

    def warm_up_cache(self, **params):
        first = self.client.get(self.url, params)
        self.assertListRendered(first)
        self.assertListCached(self.client.get(self.url, params))
        return first


class SearchFragmentCacheTests(SearchCacheTestCase):

    @classmethod
    def setUpTestData(cls):
        cls.alice = User.objects.create_user(username="alice", email="alice@example.com", password=PASSWORD)
        cls.bob = User.objects.create_user(username="bob1", email="bob@example.com", password=PASSWORD)
        cls.verified = User.objects.create_user(
            username="verified",
            email="verified@example.com",
            password=PASSWORD,
            badge=Badge.VERIFIED_PUBLISHER,
        )

        cls.base_repo = Repository.objects.create(owner=cls.alice, name="base-app")
        cls.official_repo = Repository.objects.create(owner=cls.verified, name="nginx", is_official=True)


    def test_second_request_is_served_from_cache(self):
        first = self.client.get(self.url)
        second = self.client.get(self.url)

        self.assertListRendered(first)
        self.assertListCached(second)
        self.assertContains(second, "alice/base-app")

    def test_each_page_has_its_own_cache_entry(self):
        for i in range(12):
            Repository.objects.create(owner=self.alice, name=f"app-{i:02d}")

        first_page = self.client.get(self.url)
        second_page = self.client.get(self.url, {"page": 2})
        self.assertListRendered(first_page)
        self.assertListRendered(second_page)

        first_page_again = self.client.get(self.url)
        second_page_again = self.client.get(self.url, {"page": 2})
        self.assertListCached(first_page_again)
        self.assertListCached(second_page_again)

        on_first = [repository.registry_path for repository in first_page.context["repositories"]]
        on_second = [repository.registry_path for repository in second_page.context["repositories"]]
        self.assertTrue(on_first)
        self.assertTrue(on_second)
        for path in on_first:
            self.assertContains(first_page_again, path)
            self.assertNotContains(second_page_again, path)
        for path in on_second:
            self.assertContains(second_page_again, path)
            self.assertNotContains(first_page_again, path)

    def test_searches_with_filters_are_never_cached(self):
        searches = {
            "q": {"q": "nginx"},
            "official=1": {"official": "1"},
            "official=0": {"official": "0"},
            "badge": {"badge": Badge.VERIFIED_PUBLISHER},
        }
        for label, params in searches.items():
            with self.subTest(search=label):
                first = self.client.get(self.url, params)
                second = self.client.get(self.url, params)

                self.assertGreater(first.context["paginator"].count, 0)
                self.assertListRendered(first)
                self.assertListRendered(second)


    def test_creating_a_repository_invalidates_the_cache(self):
        self.warm_up_cache()

        with self.captureOnCommitCallbacks(execute=True):
            Repository.objects.create(owner=self.bob, name="new-app")

        response = self.client.get(self.url)
        self.assertListRendered(response)
        self.assertContains(response, "bob1/new-app")

    def test_changing_description_invalidates_the_cache(self):
        self.warm_up_cache()

        with self.captureOnCommitCallbacks(execute=True):
            self.base_repo.description = "Freshly updated description"
            self.base_repo.save()

        response = self.client.get(self.url)
        self.assertListRendered(response)
        self.assertContains(response, "Freshly updated description")

    def test_making_a_repository_private_invalidates_the_cache(self):
        self.assertContains(self.warm_up_cache(), "alice/base-app")

        with self.captureOnCommitCallbacks(execute=True):
            self.base_repo.visibility = Visibility.PRIVATE
            self.base_repo.save()

        response = self.client.get(self.url)
        self.assertListRendered(response)
        self.assertNotContains(response, "alice/base-app")

    def test_deleting_a_repository_invalidates_the_cache(self):
        self.assertContains(self.warm_up_cache(), "alice/base-app")

        with self.captureOnCommitCallbacks(execute=True):
            self.base_repo.delete()

        response = self.client.get(self.url)
        self.assertListRendered(response)
        self.assertNotContains(response, "alice/base-app")

    def test_marking_a_repository_official_invalidates_the_cache(self):
        self.warm_up_cache()

        with self.captureOnCommitCallbacks(execute=True):
            self.base_repo.is_official = True
            self.base_repo.save()

        response = self.client.get(self.url)
        self.assertListRendered(response)
        self.assertContains(response, "Docker Official Image", count=2)


    def test_public_version_is_stable_between_requests(self):
        first = self.client.get(self.url)
        second = self.client.get(self.url)

        self.assertEqual(first.context["public_version"], second.context["public_version"])

    def test_public_version_changes_after_a_repository_change(self):
        before = self.client.get(self.url).context["public_version"]

        with self.captureOnCommitCallbacks(execute=True):
            Repository.objects.create(owner=self.bob, name="new-app")

        after = self.client.get(self.url).context["public_version"]
        self.assertNotEqual(before, after)


    def test_starring_does_not_invalidate_the_cache(self):
        voter = User.objects.create_user(username="voter", email="voter@example.com", password=PASSWORD)
        self.client.force_login(voter)
        first = self.client.get(self.url)
        self.assertListRendered(first)
        counts_before = star_counts(first)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse("repositories:star", args=[self.base_repo.pk]))
        self.assertEqual(response.status_code, 302)

        second = self.client.get(self.url)
        fresh = {repository.pk: repository.star_count for repository in second.context["repositories"]}
        self.assertEqual(fresh[self.base_repo.pk], 1)
        self.assertListCached(second)
        self.assertEqual(second.context["public_version"], first.context["public_version"])
        self.assertEqual(star_counts(second), counts_before)


class SearchTemplateSelectionTests(SearchCacheTestCase):

    @classmethod
    def setUpTestData(cls):
        alice = User.objects.create_user(username="alice", email="alice@example.com", password=PASSWORD)
        Repository.objects.create(owner=alice, name="base-app")

    def test_regular_request_renders_full_page(self):
        response = self.client.get(self.url)

        self.assertTemplateUsed(response, "repositories/repository_search.html")

    def test_htmx_request_renders_only_the_partial(self):
        response = self.client.get(self.url, HTTP_HX_REQUEST="true")

        self.assertTemplateUsed(response, "repositories/partials/search_content.html")
        self.assertTemplateNotUsed(response, "repositories/repository_search.html")

    def test_htmx_history_restore_renders_full_page(self):
        response = self.client.get(
            self.url,
            HTTP_HX_REQUEST="true",
            HTTP_HX_HISTORY_RESTORE_REQUEST="true",
        )

        self.assertTemplateUsed(response, "repositories/repository_search.html")

    def test_response_varies_on_htmx_headers(self):
        response = self.client.get(self.url)

        vary = [value.strip().lower() for value in response.headers["Vary"].split(",")]
        self.assertIn("hx-request", vary)
        self.assertIn("hx-history-restore-request", vary)

    def test_full_page_and_htmx_share_the_cached_fragment(self):
        self.assertListRendered(self.client.get(self.url))

        response = self.client.get(self.url, HTTP_HX_REQUEST="true")

        self.assertListCached(response)
        self.assertContains(response, "alice/base-app")


class SearchOwnerChangeCacheTests(SearchCacheTestCase):
    @classmethod
    def setUpTestData(cls):
        cls.alice = User.objects.create_user(username="alice", email="alice@example.com", password=PASSWORD)
        cls.verified = User.objects.create_user(
            username="verified",
            email="verified@example.com",
            password=PASSWORD,
            badge=Badge.VERIFIED_PUBLISHER,
        )
        Repository.objects.create(owner=cls.alice, name="base-app")
        Repository.objects.create(owner=cls.verified, name="verified-app")

    def test_changing_username_invalidates_the_cache(self):
        self.assertContains(self.warm_up_cache(), "alice/base-app")

        with self.captureOnCommitCallbacks(execute=True):
            self.alice.username = "alice-renamed"
            self.alice.save()

        response = self.client.get(self.url)
        self.assertListRendered(response)
        self.assertContains(response, "alice-renamed/base-app")
        self.assertNotContains(response, "alice/base-app")

    def test_changing_badge_invalidates_the_cache(self):
        self.assertContains(self.warm_up_cache(), VERIFIED_CARD_BADGE, count=1)

        with self.captureOnCommitCallbacks(execute=True):
            self.alice.badge = Badge.VERIFIED_PUBLISHER
            self.alice.save()

        response = self.client.get(self.url)
        self.assertListRendered(response)
        self.assertContains(response, VERIFIED_CARD_BADGE, count=2)

    def test_removing_a_badge_invalidates_the_cache(self):
        self.assertContains(self.warm_up_cache(), VERIFIED_CARD_BADGE, count=1)

        with self.captureOnCommitCallbacks(execute=True):
            self.verified.badge = User._meta.get_field("badge").get_default()
            self.verified.save()

        response = self.client.get(self.url)
        self.assertListRendered(response)
        self.assertNotContains(response, VERIFIED_CARD_BADGE)

    def test_deleting_a_user_invalidates_the_cache(self):
        self.warm_up_cache()

        with self.captureOnCommitCallbacks(execute=True):
            self.alice.delete()

        response = self.client.get(self.url)
        self.assertListRendered(response)
        self.assertNotContains(response, "alice/base-app")

    def test_sign_in_does_not_invalidate_the_cache(self):
        self.warm_up_cache()

        with self.captureOnCommitCallbacks(execute=True):
            self.client.force_login(self.alice)  

        self.assertListCached(self.client.get(self.url))

    def test_saving_a_user_without_visible_changes_does_not_invalidate_the_cache(self):
        self.warm_up_cache()

        with self.captureOnCommitCallbacks(execute=True):
            self.alice.email = "alice.new@example.com"
            self.alice.set_password("Another-pass-2026")
            self.alice.save()

        self.assertListCached(self.client.get(self.url))