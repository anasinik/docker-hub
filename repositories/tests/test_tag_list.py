import re
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import urlencode

from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from repositories.models import Repository, Tag, Visibility
from repositories.views import DEFAULT_TAG_SORT, TAG_SORT_OPTIONS, normalize_tag_sort

PASSWORD = "Tr1cky-pass-2026"


class NormalizeTagSortTests(SimpleTestCase):
    """Unit tests for choosing the tag ordering."""

    def test_allowed_values_are_kept(self):
        for value in ["newest", "oldest", "name", "-name", "size"]:
            with self.subTest(value=value):
                self.assertEqual(normalize_tag_sort(value), value)

    def test_unknown_and_empty_values_fall_back_to_newest(self):
        for value in ["", "pushed_at", "NAME", "-size", "name; DROP TABLE", None]:
            with self.subTest(value=value):
                self.assertEqual(normalize_tag_sort(value), "newest")

    def test_default_is_newest(self):
        self.assertEqual(DEFAULT_TAG_SORT, "newest")

    def test_every_ordering_ends_with_a_unique_key(self):
        # Tag names are unique per repository, so "name" makes the order stable.
        for value, (_, ordering) in TAG_SORT_OPTIONS.items():
            with self.subTest(value=value):
                self.assertIn(ordering[-1], ("name", "-name"))


class TagListTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.alice = User.objects.create_user(username="alice", email="alice@example.com", password=PASSWORD)
        cls.bob = User.objects.create_user(username="bob", email="bob@example.com", password=PASSWORD)
        cls.public_repository = Repository.objects.create(
            owner=cls.alice, name="web", visibility=Visibility.PUBLIC
        )
        cls.private_repository = Repository.objects.create(
            owner=cls.alice, name="secret", visibility=Visibility.PRIVATE
        )
        cls.now = timezone.now().replace(microsecond=0)

    def setUp(self):
        # Tags come from the database; the page must not call the registry.
        patcher = patch("repositories.views.get_registry_client")
        self.registry_client_factory = patcher.start()
        self.addCleanup(patcher.stop)

    def create_tag(self, repository, name, minutes_ago=0, size=1024, digest=None):
        return Tag.objects.create(
            repository=repository,
            name=name,
            digest=digest or "sha256:" + "0" * 64,
            size=size,
            pushed_at=self.now - timedelta(minutes=minutes_ago),
        )

    def tags_url(self, repository, **params):
        url = reverse("repositories:tags", kwargs={"pk": repository.pk})
        if params:
            url = f"{url}?{urlencode(params)}"
        return url

    def tag_names(self, response):
        return [tag.name for tag in response.context["tags"]]


class TagListAccessTests(TagListTestCase):
    """Integration tests: who can open the tags page."""

    def setUp(self):
        super().setUp()
        self.create_tag(self.private_repository, "latest")
        self.create_tag(self.public_repository, "latest")

    def test_owner_sees_private_repository_tags(self):
        self.client.force_login(self.alice)

        response = self.client.get(self.tags_url(self.private_repository))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["repository"], self.private_repository)
        self.assertEqual(self.tag_names(response), ["latest"])

    def test_other_user_gets_404_for_private_repository(self):
        self.client.force_login(self.bob)

        response = self.client.get(self.tags_url(self.private_repository))

        self.assertEqual(response.status_code, 404)

    def test_anonymous_user_gets_404_for_private_repository(self):
        response = self.client.get(self.tags_url(self.private_repository))

        self.assertEqual(response.status_code, 404)

    def test_anonymous_user_sees_public_repository_tags(self):
        response = self.client.get(self.tags_url(self.public_repository))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "latest")

    def test_other_user_sees_public_repository_tags(self):
        self.client.force_login(self.bob)

        response = self.client.get(self.tags_url(self.public_repository))

        self.assertEqual(response.status_code, 200)

    def test_missing_repository_gets_404(self):
        response = self.client.get(reverse("repositories:tags", kwargs={"pk": 999999}))

        self.assertEqual(response.status_code, 404)

    def test_registry_is_not_called(self):
        self.client.get(self.tags_url(self.public_repository))

        self.registry_client_factory.assert_not_called()


class TagListSortTests(TagListTestCase):
    """Integration tests for the ``sort`` parameter."""

    def setUp(self):
        super().setUp()
        self.create_tag(self.public_repository, "beta", minutes_ago=10, size=300)
        self.create_tag(self.public_repository, "alpha", minutes_ago=10, size=100)
        self.create_tag(self.public_repository, "latest", minutes_ago=0, size=200)
        self.create_tag(self.public_repository, "old", minutes_ago=60, size=None)

    def test_newest_is_the_default(self):
        response = self.client.get(self.tags_url(self.public_repository))

        # Same push time: ordered by name.
        self.assertEqual(self.tag_names(response), ["latest", "alpha", "beta", "old"])
        self.assertEqual(response.context["sort"], "newest")

    def test_each_sort_gives_the_right_order(self):
        expected = {
            "newest": ["latest", "alpha", "beta", "old"],
            "oldest": ["old", "alpha", "beta", "latest"],
            "name": ["alpha", "beta", "latest", "old"],
            "-name": ["old", "latest", "beta", "alpha"],
            "size": ["beta", "latest", "alpha", "old"],
        }
        for sort, names in expected.items():
            with self.subTest(sort=sort):
                response = self.client.get(self.tags_url(self.public_repository, sort=sort))

                self.assertEqual(self.tag_names(response), names)
                self.assertEqual(response.context["sort"], sort)

    def test_size_ties_are_ordered_by_name(self):
        self.create_tag(self.public_repository, "aaa", size=300)

        response = self.client.get(self.tags_url(self.public_repository, sort="size"))

        self.assertEqual(self.tag_names(response)[:2], ["aaa", "beta"])

    def test_unknown_sort_falls_back_to_newest(self):
        response = self.client.get(self.tags_url(self.public_repository, sort="digest"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.tag_names(response), ["latest", "alpha", "beta", "old"])
        self.assertEqual(response.context["sort"], "newest")

    def test_selected_sort_is_marked_in_select(self):
        response = self.client.get(self.tags_url(self.public_repository, sort="-name"))

        self.assertContains(response, '<option value="-name" selected>', html=False)

    def test_sort_select_refreshes_the_list_on_change(self):
        response = self.client.get(self.tags_url(self.public_repository))

        self.assertContains(response, 'hx-trigger="change"')
        self.assertContains(response, 'hx-include="closest form"')


class TagListFilterTests(TagListTestCase):
    """Integration tests for the ``q`` parameter."""

    def setUp(self):
        super().setUp()
        self.create_tag(self.public_repository, "1.0-alpine", minutes_ago=3)
        self.create_tag(self.public_repository, "1.1-ALPINE", minutes_ago=2)
        self.create_tag(self.public_repository, "latest", minutes_ago=1)

    def test_filters_by_part_of_the_name_ignoring_case(self):
        response = self.client.get(self.tags_url(self.public_repository, q="alpine"))

        self.assertEqual(self.tag_names(response), ["1.1-ALPINE", "1.0-alpine"])

    def test_surrounding_spaces_are_ignored(self):
        response = self.client.get(self.tags_url(self.public_repository, q="  lat  "))

        self.assertEqual(self.tag_names(response), ["latest"])
        self.assertEqual(response.context["query"], "lat")

    def test_empty_query_shows_all_tags(self):
        for query in ["", "   "]:
            with self.subTest(query=query):
                response = self.client.get(self.tags_url(self.public_repository, q=query))

                self.assertEqual(len(self.tag_names(response)), 3)
                self.assertNotContains(response, "Clear filters")

    def test_filter_and_sort_work_together(self):
        response = self.client.get(self.tags_url(self.public_repository, q="alpine", sort="oldest"))

        self.assertEqual(self.tag_names(response), ["1.0-alpine", "1.1-ALPINE"])

    def test_filter_without_results_shows_no_tags_match(self):
        response = self.client.get(self.tags_url(self.public_repository, q="nightly", sort="name"))

        self.assertEqual(self.tag_names(response), [])
        self.assertContains(response, "No tags match")
        self.assertNotContains(response, "No tags yet")
        # Clear filters keeps the sort.
        self.assertContains(response, f'href="{self.tags_url(self.public_repository)}?sort=name"')

    def test_tags_of_other_repositories_are_not_shown(self):
        other = Repository.objects.create(owner=self.bob, name="web", visibility=Visibility.PUBLIC)
        self.create_tag(other, "other-alpine")

        response = self.client.get(self.tags_url(self.public_repository, q="alpine"))

        self.assertNotIn("other-alpine", self.tag_names(response))
        self.assertEqual(response.context["total_tags"], 3)


class TagListDisplayTests(TagListTestCase):
    """Integration tests for the table, empty states and htmx."""

    def test_table_shows_short_digest_size_and_push_time(self):
        digest = "sha256:" + "a" * 64
        self.create_tag(self.public_repository, "latest", size=2048, digest=digest)

        response = self.client.get(self.tags_url(self.public_repository))

        self.assertContains(response, f'title="{digest}">sha256:{"a" * 12}</code>')
        self.assertContains(response, "2.0\xa0KB")
        local_now = timezone.localtime(self.now)
        self.assertContains(response, f"{local_now:%b} {local_now.day}, {local_now:%Y %H:%M}")

    def test_missing_size_is_shown_as_dash(self):
        self.create_tag(self.public_repository, "latest", size=None)

        response = self.client.get(self.tags_url(self.public_repository))

        self.assertRegex(response.content.decode(), re.compile(r'<td class="tag-size">\s*-\s*</td>'))

    def test_repository_without_tags_shows_no_tags_yet(self):
        response = self.client.get(self.tags_url(self.public_repository))

        self.assertContains(response, "No tags yet")
        self.assertNotContains(response, "No tags match")
        self.assertContains(response, "docker push registry.example.com/alice/web:&lt;tag&gt;")
        # Nothing to filter, so no filter form.
        self.assertNotContains(response, 'aria-label="Filter by tag name"')

    @override_settings(REGISTRY_PUBLIC_HOST="hub.local:8443")
    def test_push_hint_uses_registry_public_host(self):
        response = self.client.get(self.tags_url(self.public_repository))

        self.assertEqual(response.context["registry_host"], "hub.local:8443")
        self.assertContains(response, "docker push hub.local:8443/alice/web:&lt;tag&gt;")

    def test_htmx_request_returns_partial(self):
        self.create_tag(self.public_repository, "latest")

        response = self.client.get(self.tags_url(self.public_repository), headers={"HX-Request": "true"})

        self.assertTemplateUsed(response, "repositories/partials/tag_content.html")
        self.assertTemplateNotUsed(response, "repositories/tag_list.html")
        self.assertNotContains(response, "<html")
        self.assertIn("HX-Request", response["Vary"])
        self.assertIn("HX-History-Restore-Request", response["Vary"])

    def test_regular_request_returns_full_page(self):
        self.create_tag(self.public_repository, "latest")

        response = self.client.get(self.tags_url(self.public_repository))

        self.assertTemplateUsed(response, "repositories/tag_list.html")
        self.assertTemplateUsed(response, "repositories/partials/tag_content.html")
        self.assertContains(response, 'id="tag-content"')

    def test_history_restore_request_returns_full_page(self):
        response = self.client.get(
            self.tags_url(self.public_repository),
            headers={"HX-Request": "true", "HX-History-Restore-Request": "true"},
        )

        self.assertTemplateUsed(response, "repositories/tag_list.html")


class TagListPaginationTests(TagListTestCase):
    """Integration tests for pagination."""

    def setUp(self):
        super().setUp()
        for number in range(26):
            self.create_tag(self.public_repository, f"v{number:02d}", minutes_ago=number)

    def test_25_tags_per_page(self):
        first = self.client.get(self.tags_url(self.public_repository))
        second = self.client.get(self.tags_url(self.public_repository, page=2))

        self.assertEqual(len(first.context["tags"]), 25)
        self.assertEqual(self.tag_names(second), ["v25"])
        self.assertContains(first, 'aria-label="Tag pages"')
        self.assertContains(first, 'hx-target="#tag-content"')

    def test_pagination_links_keep_query_and_sort(self):
        response = self.client.get(self.tags_url(self.public_repository, q="v", sort="name"))

        self.assertEqual(response.context["querystring"], "q=v&sort=name")
        self.assertContains(response, 'href="?q=v&amp;sort=name&page=2"')

    def test_page_parameter_is_not_repeated(self):
        response = self.client.get(self.tags_url(self.public_repository, sort="oldest", page=2))

        self.assertEqual(response.context["querystring"], "sort=oldest")
        self.assertEqual(self.tag_names(response), ["v00"])


class RepositoryDetailTagSummaryTests(TagListTestCase):
    """Integration tests for the tag summary on the repository page."""

    def detail_url(self, repository):
        return reverse("repositories:detail", kwargs={"pk": repository.pk})

    def test_detail_shows_five_newest_tags_and_total_count(self):
        for number in range(7):
            self.create_tag(self.public_repository, f"v{number}", minutes_ago=number)

        response = self.client.get(self.detail_url(self.public_repository))

        self.assertEqual(self.tag_names(response), ["v0", "v1", "v2", "v3", "v4"])
        self.assertEqual(response.context["tag_count"], 7)
        self.assertContains(response, "7 tags")
        self.assertNotContains(response, "v5")
        self.assertContains(response, f'href="{self.tags_url(self.public_repository)}"')
        self.assertContains(response, "View all tags")

    def test_detail_count_uses_singular_for_one_tag(self):
        self.create_tag(self.public_repository, "latest")

        response = self.client.get(self.detail_url(self.public_repository))

        self.assertEqual(response.context["tag_count"], 1)
        self.assertRegex(response.content.decode(), r"\b1 tag\s*</span>")

    def test_detail_without_tags_has_no_view_all_link(self):
        response = self.client.get(self.detail_url(self.public_repository))

        self.assertEqual(response.context["tag_count"], 0)
        self.assertNotContains(response, "View all tags")
