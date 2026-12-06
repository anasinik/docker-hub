from zoneinfo import ZoneInfo

from django.test import SimpleTestCase
from django.utils import timezone

from analytics.logquery import QuerySyntaxError, parse, parse_query, ranks_by_relevance, to_elasticsearch
from analytics.logquery.nodes import And, Condition, Not, Or

BELGRADE = ZoneInfo("Europe/Belgrade")


def constant(clause):
    """A clause of a field that is not scored."""
    return {"constant_score": {"filter": clause}}


LEVEL_ERROR = constant({"term": {"level": "ERROR"}})
LEVEL_WARNING = constant({"term": {"level": "WARNING"}})


class TranslateOperatorTests(SimpleTestCase):

    def test_and(self):
        self.assertEqual(
            parse_query("level:WARNING AND level:ERROR"),
            {"bool": {"must": [LEVEL_WARNING, LEVEL_ERROR]}},
        )

    def test_or(self):
        self.assertEqual(
            parse_query("level:WARNING OR level:ERROR"),
            {"bool": {"should": [LEVEL_WARNING, LEVEL_ERROR], "minimum_should_match": 1}},
        )

    def test_not(self):
        self.assertEqual(parse_query("NOT level:ERROR"), {"bool": {"must_not": [LEVEL_ERROR]}})

    def test_example_from_specification(self):
        self.assertEqual(
            parse_query('(level:WARNING OR level:ERROR) AND message:"error occured"'),
            {
                "bool": {
                    "must": [
                        {"bool": {"should": [LEVEL_WARNING, LEVEL_ERROR], "minimum_should_match": 1}},
                        {"match_phrase": {"message": "error occured"}},
                    ]
                }
            },
        )

    def test_nested_not(self):
        self.assertEqual(
            parse_query("NOT (level:WARNING OR NOT level:ERROR)"),
            {
                "bool": {
                    "must_not": [
                        {
                            "bool": {
                                "should": [LEVEL_WARNING, {"bool": {"must_not": [LEVEL_ERROR]}}],
                                "minimum_should_match": 1,
                            }
                        }
                    ]
                }
            },
        )

    def test_translates_a_tree_built_by_hand(self):
        tree = And((Condition("level", ":", "error"), Not(Or((Condition("username", ":", "ana"),)))))
        self.assertEqual(
            to_elasticsearch(tree),
            {
                "bool": {
                    "must": [
                        LEVEL_ERROR,
                        {"bool": {"must_not": [
                            {"bool": {"should": [constant({"term": {"username": "ana"}})], "minimum_should_match": 1}}
                        ]}},
                    ]
                }
            },
        )

    def test_rejects_something_that_is_not_a_node(self):
        with self.assertRaises(TypeError):
            to_elasticsearch("level:ERROR")


class TranslateFieldTests(SimpleTestCase):

    def test_field_names_are_case_insensitive(self):
        self.assertEqual(parse_query("Level:ERROR"), LEVEL_ERROR)

    def test_level_is_case_insensitive(self):
        self.assertEqual(parse_query("level:error"), LEVEL_ERROR)
        self.assertEqual(parse_query('level:"Warning"'), LEVEL_WARNING)

    def test_message_word(self):
        self.assertEqual(
            parse_query("message:timeout"),
            {"match": {"message": {"query": "timeout", "operator": "and"}}},
        )

    def test_message_word_split_by_the_analyzer_needs_all_parts(self):
        # Elasticsearch splits "connection-timeout" into two words; both must occur
        self.assertEqual(
            parse_query("message:connection-timeout"),
            {"match": {"message": {"query": "connection-timeout", "operator": "and"}}},
        )

    def test_message_phrase(self):
        self.assertEqual(parse_query('message:"timed out"'), {"match_phrase": {"message": "timed out"}})

    def test_only_message_is_scored(self):
        self.assertEqual(
            parse_query("message:timeout AND http_status:500"),
            {
                "bool": {
                    "must": [
                        {"match": {"message": {"query": "timeout", "operator": "and"}}},
                        constant({"term": {"http_status": 500}}),
                    ]
                }
            },
        )

    def test_logger_matches_child_loggers(self):
        self.assertEqual(
            parse_query("logger:repositories"),
            constant({
                "bool": {
                    "should": [
                        {"term": {"logger": "repositories"}},
                        {"prefix": {"logger": "repositories."}},
                    ],
                    "minimum_should_match": 1,
                }
            }),
        )

    def test_username(self):
        self.assertEqual(parse_query("username:ana"), constant({"term": {"username": "ana"}}))

    def test_username_is_lowercased_like_stored_usernames(self):
        self.assertEqual(parse_query("username:Ana"), constant({"term": {"username": "ana"}}))

    def test_http_status_equals(self):
        self.assertEqual(parse_query("http_status:404"), constant({"term": {"http_status": 404}}))

    def test_http_status_comparisons(self):
        for operator, es_operator in ((">", "gt"), (">=", "gte"), ("<", "lt"), ("<=", "lte")):
            with self.subTest(operator=operator):
                self.assertEqual(
                    parse_query(f"http_status{operator}500"),
                    constant({"range": {"http_status": {es_operator: 500}}}),
                )

    def test_http_status_limits_are_allowed(self):
        self.assertEqual(parse_query("http_status>=100"), constant({"range": {"http_status": {"gte": 100}}}))
        self.assertEqual(parse_query("http_status<=599"), constant({"range": {"http_status": {"lte": 599}}}))


class TranslateTimestampTests(SimpleTestCase):

    def translate(self, query):
        with timezone.override(BELGRADE):
            return parse_query(query)["constant_score"]["filter"]["range"]["timestamp"]

    def test_date_and_time_in_the_current_time_zone(self):
        self.assertEqual(self.translate('timestamp>="2027-01-10 08:30"'), {"gte": "2027-01-10T08:30:00+01:00"})
        self.assertEqual(self.translate('timestamp<"2027-07-10 08:30:15"'), {"lt": "2027-07-10T08:30:15+02:00"})

    def test_iso_format_with_t(self):
        self.assertEqual(self.translate('timestamp>"2027-01-10T08:30"'), {"gt": "2027-01-10T08:30:00+01:00"})

    def test_date_alone_from_the_start_of_the_day(self):
        self.assertEqual(self.translate("timestamp>=2027-01-10"), {"gte": "2027-01-10T00:00:00+01:00"})
        self.assertEqual(self.translate("timestamp<2027-01-10"), {"lt": "2027-01-10T00:00:00+01:00"})

    def test_date_alone_includes_the_whole_day(self):
        self.assertEqual(self.translate("timestamp<=2027-01-10"), {"lt": "2027-01-11T00:00:00+01:00"})
        self.assertEqual(self.translate("timestamp>2027-01-10"), {"gte": "2027-01-11T00:00:00+01:00"})

    def test_date_alone_at_the_end_of_the_month(self):
        self.assertEqual(self.translate("timestamp<=2027-01-31"), {"lt": "2027-02-01T00:00:00+01:00"})


class TranslateErrorTests(SimpleTestCase):

    def assertQueryError(self, query, message, position):
        with self.assertRaises(QuerySyntaxError) as context:
            parse_query(query)
        self.assertEqual(context.exception.message, message)
        self.assertEqual(context.exception.position, position)

    def test_unknown_field(self):
        self.assertQueryError(
            "level:ERROR AND lvl:ERROR",
            'Unknown field "lvl", use one of: level, message, logger, username, http_status, timestamp',
            16,
        )

    def test_unknown_level(self):
        self.assertQueryError(
            "level:FATAL", '"FATAL" is not a log level, use one of: DEBUG, INFO, WARNING, ERROR, CRITICAL', 0,
        )

    def test_comparison_on_a_text_field(self):
        self.assertQueryError("message>=error", '"message" does not support ">=", use :', 0)

    def test_equals_on_timestamp(self):
        self.assertQueryError("timestamp:2027-01-10", '"timestamp" does not support ":", use > >= < <=', 0)

    def test_http_status_not_a_number(self):
        self.assertQueryError("http_status:ok", '"http_status" needs a whole number, not "ok"', 0)

    def test_http_status_out_of_range(self):
        message = '"http_status" must be between 100 and 599'
        self.assertQueryError("http_status:99", message, 0)
        self.assertQueryError("http_status<600", message, 0)
        # larger than an Elasticsearch integer, which would make the whole search fail
        self.assertQueryError("http_status:99999999999999999999", message, 0)

    def test_whole_day_after_the_last_date(self):
        self.assertQueryError("timestamp<=9999-12-31", '"9999-12-31" is too far in the future', 0)
        self.assertQueryError("timestamp>9999-12-31", '"9999-12-31" is too far in the future', 0)

    def test_last_date_without_a_whole_day(self):
        with timezone.override(BELGRADE):
            self.assertEqual(
                parse_query("timestamp>=9999-12-31"),
                constant({"range": {"timestamp": {"gte": "9999-12-31T00:00:00+01:00"}}}),
            )

    def test_invalid_date(self):
        message = '"2027-13-45" is not a date, use YYYY-MM-DD or "YYYY-MM-DD HH:MM" (in quotes because of the ":")'
        self.assertQueryError("timestamp>=2027-13-45", message, 0)

    def test_empty_value(self):
        self.assertQueryError('username:""', '"username" needs a value', 0)
        self.assertQueryError('message:"  "', '"message" needs a value', 0)

    def test_error_points_at_the_wrong_condition(self):
        with self.assertRaises(QuerySyntaxError) as context:
            parse_query("(level:ERROR OR http_status:abc)")
        self.assertEqual(context.exception.position, 16)

    def test_syntax_errors_come_through(self):
        with self.assertRaisesMessage(QuerySyntaxError, 'This "(" is never closed'):
            parse_query("(level:ERROR")


class RanksByRelevanceTests(SimpleTestCase):

    def test_message_condition_ranks_by_relevance(self):
        for query in (
            "message:timeout",
            'level:ERROR AND message:"timed out"',
            "level:ERROR OR message:timeout",
            "(level:ERROR AND NOT logger:django) OR message:timeout",
        ):
            with self.subTest(query=query):
                self.assertTrue(ranks_by_relevance(parse(query)))

    def test_query_without_scored_condition_does_not_rank(self):
        for query in ("level:ERROR", "level:ERROR OR http_status>=500", 'username:ana AND timestamp>2027-01-10'):
            with self.subTest(query=query):
                self.assertFalse(ranks_by_relevance(parse(query)))

    def test_message_under_not_does_not_rank(self):
        # must_not only excludes hits, it adds nothing to the score
        for query in ("NOT message:timeout", "level:ERROR AND NOT message:timeout", "NOT NOT message:timeout"):
            with self.subTest(query=query):
                self.assertFalse(ranks_by_relevance(parse(query)))

    def test_field_name_is_case_insensitive(self):
        self.assertTrue(ranks_by_relevance(Condition("MESSAGE", ":", "timeout")))
