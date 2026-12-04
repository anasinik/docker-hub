import json
from unittest import mock

from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from accounts.models import Role, User
from analytics.forms import LogQueryForm, builder_fields
from analytics.logquery import parse_query
from analytics.logquery.fields import FIELDS
from analytics.logquery.nodes import Condition
from analytics.logquery.parser import MAX_QUERY_LENGTH
from analytics.search import LogSearchResult

PASSWORD = "Tr1cky-pass-2026"
EXAMPLE = '(level:WARNING OR level:ERROR) AND message:"error occured"'


class LogQueryFormTests(SimpleTestCase):

    def test_valid_query(self):
        form = LogQueryForm({"q": EXAMPLE})

        self.assertTrue(form.is_valid())
        self.assertEqual(form.cleaned_data["q"], EXAMPLE)
        self.assertEqual(form.elasticsearch_query, parse_query(EXAMPLE))

    def test_keeps_the_syntax_tree(self):
        form = LogQueryForm({"q": "level:ERROR"})

        self.assertTrue(form.is_valid())
        self.assertEqual(form.tree, Condition("level", ":", "ERROR"))

    def test_query_is_required(self):
        form = LogQueryForm({"q": "   "})

        self.assertFalse(form.is_valid())
        self.assertEqual(form.errors["q"], ["Build a query above or type one."])

    def test_syntax_error_is_a_form_error(self):
        form = LogQueryForm({"q": "(level:ERROR"})

        self.assertFalse(form.is_valid())
        self.assertEqual(form.errors["q"], ['This "(" is never closed (at character 1)'])

    def test_unknown_field_is_a_form_error(self):
        form = LogQueryForm({"q": "lvl:ERROR"})

        self.assertFalse(form.is_valid())
        self.assertIn('Unknown field "lvl"', form.errors["q"][0])

    def test_too_long_query(self):
        form = LogQueryForm({"q": "level:ERROR OR " * 100})

        self.assertFalse(form.is_valid())
        self.assertIn(f"at most {MAX_QUERY_LENGTH} characters", form.errors["q"][0])


class BuilderFieldsTests(SimpleTestCase):

    def test_every_field_of_the_language_is_in_the_builder(self):
        self.assertEqual([field["name"] for field in builder_fields()], list(FIELDS))

    def test_operators_come_from_the_language(self):
        for field in builder_fields():
            with self.subTest(field=field["name"]):
                self.assertEqual(
                    tuple(operator["value"] for operator in field["operators"]),
                    FIELDS[field["name"]].operators,
                )

    def test_labels_and_inputs(self):
        by_name = {field["name"]: field for field in builder_fields()}

        self.assertEqual(by_name["level"]["input"], "select")
        self.assertEqual(by_name["level"]["choices"], ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"])
        self.assertEqual(by_name["message"]["operators"], [{"value": ":", "label": "contains"}])
        self.assertEqual(by_name["timestamp"]["operators"][0], {"value": ">", "label": "after"})
        self.assertEqual((by_name["http_status"]["min"], by_name["http_status"]["max"]), (100, 599))


class LogQueryViewTests(TestCase):
    url = reverse("analytics:log_query")

    @classmethod
    def setUpTestData(cls):
        cls.admin = cls.create_user("admin", Role.ADMIN)
        cls.super_admin = cls.create_user("super-admin", Role.SUPER_ADMIN)
        cls.regular_user = cls.create_user("regular", Role.REGULAR_USER)

    @classmethod
    def create_user(cls, username, role):
        return User.objects.create_user(
            username=username, email=f"{username}@example.com", password=PASSWORD, role=role
        )

    def setUp(self):
        self.client.force_login(self.admin)

    def json_script(self, response, element_id):
        """The data that the template passed to the query builder with json_script."""
        content = response.content.decode()
        start = content.index(f'<script id="{element_id}" type="application/json">')
        start = content.index(">", start) + 1
        return json.loads(content[start:content.index("</script>", start)])

    def test_anonymous_user_is_redirected_to_login(self):
        self.client.logout()

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("accounts:login"), response.url)

    def test_regular_user_is_forbidden(self):
        self.client.force_login(self.regular_user)

        response = self.client.get(self.url, {"q": "level:ERROR"})

        self.assertEqual(response.status_code, 403)

    def test_admin_and_super_admin_can_open_the_builder(self):
        for user in (self.admin, self.super_admin):
            with self.subTest(user=user.username):
                self.client.force_login(user)

                response = self.client.get(self.url)

                self.assertEqual(response.status_code, 200)
                self.assertTemplateUsed(response, "analytics/log_query.html")

    def test_empty_page_has_no_error_and_shows_examples(self):
        response = self.client.get(self.url)

        self.assertFalse(response.context["form"].is_bound)
        self.assertNotContains(response, "Build a query above or type one.")
        self.assertContains(response, "Examples")
        self.assertNotIn("builder_tree", response.context)

    def test_page_has_the_builder_and_its_fields(self):
        response = self.client.get(self.url)

        self.assertContains(response, 'id="query-builder"')
        self.assertContains(response, "js/query-builder.js")
        self.assertEqual(self.json_script(response, "query-builder-fields"), builder_fields())

    def test_valid_query_shows_the_elasticsearch_query(self):
        response = self.client.get(self.url, {"q": EXAMPLE})

        self.assertTrue(response.context["form"].is_valid())
        self.assertEqual(json.loads(response.context["elasticsearch_query"]), parse_query(EXAMPLE))
        self.assertContains(response, "The query is valid.")
        self.assertContains(response, "match_phrase")

    def test_valid_query_is_sent_back_to_the_builder_as_a_tree(self):
        response = self.client.get(self.url, {"q": "NOT level:ERROR"})

        self.assertEqual(
            self.json_script(response, "query-builder-tree"),
            {
                "type": "not",
                "operand": {"type": "condition", "field": "level", "operator": ":", "value": "ERROR", "quoted": False},
            },
        )

    def test_query_stays_in_the_field(self):
        response = self.client.get(self.url, {"q": 'message:"a <b>"'})

        # escaped by the template
        self.assertContains(response, "message:&quot;a &lt;b&gt;&quot;</textarea>")

    def test_invalid_query_shows_the_error(self):
        response = self.client.get(self.url, {"q": "level:A level:B"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Expected AND, OR or the end of the query, found &quot;level&quot;")
        self.assertNotIn("builder_tree", response.context)
        self.assertNotIn("elasticsearch_query", response.context)

    def test_empty_query_shows_the_required_error(self):
        response = self.client.get(self.url, {"q": ""})

        self.assertContains(response, "Build a query above or type one.")

    def test_valid_query_is_logged(self):
        with self.assertLogs("analytics.views", level="INFO") as logs:
            self.client.get(self.url, {"q": "level:ERROR"})

        self.assertIn("Log query: q='level:ERROR' by=admin", logs.output[0])

    def test_tabs_on_the_query_builder(self):
        response = self.client.get(self.url)

        self.assertContains(response, f'href="{reverse("analytics:log_search")}">Simple search')
        self.assertContains(response, f'href="{self.url}" aria-current="page"')

    @mock.patch("analytics.views.search_logs", return_value=LogSearchResult())
    def test_tabs_on_the_simple_search(self, search_logs):
        search_url = reverse("analytics:log_search")

        response = self.client.get(search_url)

        self.assertContains(response, f'href="{self.url}">Query builder')
        self.assertContains(response, f'href="{search_url}" aria-current="page"')
