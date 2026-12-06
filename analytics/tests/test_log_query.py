import json
from datetime import datetime, timezone as dt_timezone
from unittest import mock

from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils.safestring import mark_safe

from accounts.models import Role, User
from analytics.forms import LogQueryForm, builder_fields
from analytics.logquery import parse_query
from analytics.logquery.fields import FIELDS
from analytics.logquery.nodes import Condition
from analytics.logquery.parser import MAX_QUERY_LENGTH
from analytics.search import MAX_RESULT_WINDOW, LogHit, LogQueryRejected, LogSearchError, LogSearchResult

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
        patcher = mock.patch("analytics.views.query_logs", return_value=LogSearchResult())
        self.query_logs = patcher.start()
        self.addCleanup(patcher.stop)

    def result(self, *hits, total=None, exact=True):
        return LogSearchResult(hits=list(hits), total=len(hits) if total is None else total, total_is_exact=exact)

    def hit(self, message="Repository created", level="INFO", **fields):
        return LogHit(
            timestamp=fields.pop("timestamp", datetime(2026, 11, 28, 9, 0, tzinfo=dt_timezone.utc)),
            level=level,
            logger=fields.pop("logger", "repositories.views"),
            message=message,
            **fields,
        )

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
        self.assertContains(response, "Elasticsearch query")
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
        self.query_logs.assert_not_called()

    def test_empty_query_shows_the_required_error(self):
        response = self.client.get(self.url, {"q": ""})

        self.assertContains(response, "Build a query above or type one.")
        self.query_logs.assert_not_called()

    def test_valid_query_is_logged(self):
        with self.assertLogs("analytics.views", level="INFO") as logs:
            self.client.get(self.url, {"q": "level:ERROR"})

        self.assertIn("Log query: q='level:ERROR' page=1 results=0 by=admin", logs.output[0])

    def test_empty_page_does_not_search(self):
        self.client.get(self.url)

        self.query_logs.assert_not_called()

    def test_valid_query_is_sent_to_elasticsearch(self):
        self.client.get(self.url, {"q": EXAMPLE})

        self.query_logs.assert_called_once_with(parse_query(EXAMPLE), page=1, per_page=50)

    def test_requested_page_is_sent_to_elasticsearch(self):
        self.query_logs.return_value = self.result(self.hit(), total=120)

        self.client.get(self.url, {"q": "level:ERROR", "page": "3"})

        self.assertEqual(self.query_logs.call_args.kwargs["page"], 3)

    def test_renders_entries(self):
        self.query_logs.return_value = self.result(
            self.hit("Registry unavailable", level="ERROR", exception="Traceback: boom"),
            self.hit("Login failed", level="WARNING", logger="accounts.views"),
        )

        response = self.client.get(self.url, {"q": "level:ERROR OR level:WARNING"})

        self.assertContains(response, "2 log entries, newest first")
        self.assertContains(response, "Registry unavailable")
        self.assertContains(response, "Traceback: boom")
        self.assertContains(response, "accounts.views")
        self.assertContains(response, '<span class="log-level log-level-error">ERROR</span>', html=True)
        # stored in UTC, shown in the site time zone
        self.assertContains(response, "2026-11-28 10:00:00")

    def test_message_query_is_ranked_by_relevance(self):
        self.query_logs.return_value = self.result(self.hit("error occured", score=3.25))

        response = self.client.get(self.url, {"q": EXAMPLE})

        self.assertTrue(response.context["ranked_by_relevance"])
        self.assertContains(response, "1 log entry, most relevant first")
        self.assertContains(response, '<th scope="col">Score</th>', html=True)
        self.assertContains(response, "3.25")

    def test_query_without_message_has_no_score_column(self):
        self.query_logs.return_value = self.result(self.hit(score=1.0))

        response = self.client.get(self.url, {"q": "level:INFO AND NOT message:boom"})

        self.assertFalse(response.context["ranked_by_relevance"])
        self.assertContains(response, "newest first")
        self.assertNotContains(response, '<th scope="col">Score</th>', html=True)

    def test_highlighted_message_is_shown(self):
        self.query_logs.return_value = self.result(
            self.hit("error occured", highlighted_message=mark_safe("<mark>error</mark> occured"))
        )

        response = self.client.get(self.url, {"q": "message:error"})

        self.assertContains(response, "<mark>error</mark> occured")

    def test_message_is_escaped(self):
        self.query_logs.return_value = self.result(self.hit("<script>alert(1)</script>"))

        response = self.client.get(self.url, {"q": "level:INFO"})

        self.assertNotContains(response, "<script>alert(1)</script>")
        self.assertContains(response, "&lt;script&gt;")

    def test_no_results(self):
        response = self.client.get(self.url, {"q": "level:CRITICAL"})

        self.assertContains(response, "0 log entries")
        self.assertContains(response, "No log entries match this query.")

    def test_inexact_total(self):
        self.query_logs.return_value = self.result(self.hit(), total=MAX_RESULT_WINDOW, exact=False)

        response = self.client.get(self.url, {"q": "level:INFO"})

        self.assertContains(response, f"At least {MAX_RESULT_WINDOW} log entries")

    def test_pagination_keeps_the_query_and_uses_plain_links(self):
        self.query_logs.return_value = self.result(*[self.hit() for _ in range(50)], total=120)

        response = self.client.get(self.url, {"q": "level:ERROR OR level:WARNING"})

        self.assertTrue(response.context["is_paginated"])
        self.assertContains(response, "Page 1 of 3")
        self.assertContains(response, 'href="?q=level%3AERROR+OR+level%3AWARNING&page=2"')
        # the builder is drawn again on every page load, so htmx must not swap the results
        self.assertContains(response, '<section class="query-result" hx-disable>')

    def test_invalid_page_returns_404(self):
        for page in ("abc", "0", str(MAX_RESULT_WINDOW // 50 + 1)):
            with self.subTest(page=page):
                response = self.client.get(self.url, {"q": "level:ERROR", "page": page})

                self.assertEqual(response.status_code, 404)
        self.query_logs.assert_not_called()

    def test_empty_page_after_the_last_returns_404(self):
        self.query_logs.return_value = self.result(total=10)

        response = self.client.get(self.url, {"q": "level:ERROR", "page": "5"})

        self.assertEqual(response.status_code, 404)

    def test_elasticsearch_unavailable_shows_error(self):
        self.query_logs.side_effect = LogSearchError("connection refused")

        with self.assertLogs("analytics.views", level="WARNING") as logs:
            response = self.client.get(self.url, {"q": "level:ERROR"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Log search is unavailable right now.")
        self.assertIn("Log search failed: connection refused", logs.output[0])
        # the query and the builder stay, so it can be run again
        self.assertIn("builder_tree", response.context)

    def test_query_rejected_by_elasticsearch_shows_error(self):
        self.query_logs.side_effect = LogQueryRejected("too_many_clauses")

        with self.assertLogs("analytics.views", level="WARNING") as logs:
            response = self.client.get(self.url, {"q": "level:ERROR"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Elasticsearch could not run this query.")
        self.assertIn("Log search rejected by Elasticsearch: too_many_clauses", logs.output[0])

    def test_header_repository_search_does_not_show_the_log_query(self):
        # both use the q parameter, the header search box is only for repositories
        response = self.client.get(self.url, {"q": "level:ERROR"})

        self.assertRegex(response.content.decode(), r'id="global-search"[^>]*value=""')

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
