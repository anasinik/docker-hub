from django.test import SimpleTestCase

from analytics.logquery.errors import QuerySyntaxError
from analytics.logquery.nodes import And, Condition, Not, Or
from analytics.logquery.parser import MAX_CONDITIONS, MAX_DEPTH, MAX_QUERY_LENGTH, parse


def cond(field, value, operator=":", quoted=False):
    return Condition(field, operator, value, quoted=quoted)


A, B, C, D = (cond("level", value) for value in ("A", "B", "C", "D"))


class ParseTests(SimpleTestCase):

    def test_single_condition(self):
        self.assertEqual(parse("level:ERROR"), cond("level", "ERROR"))

    def test_condition_keeps_its_position(self):
        self.assertEqual(parse("   level:ERROR").position, 3)

    def test_quoted_value(self):
        self.assertEqual(parse('message:"error occured"'), cond("message", "error occured", quoted=True))

    def test_comparison_operator(self):
        self.assertEqual(parse("http_status>=500"), cond("http_status", "500", operator=">="))

    def test_example_from_specification(self):
        self.assertEqual(
            parse('(level:WARNING OR level:ERROR) AND message:"error occured"'),
            And((
                Or((cond("level", "WARNING"), cond("level", "ERROR"))),
                cond("message", "error occured", quoted=True),
            )),
        )

    def test_and(self):
        self.assertEqual(parse("level:A AND level:B"), And((A, B)))

    def test_or(self):
        self.assertEqual(parse("level:A OR level:B"), Or((A, B)))

    def test_not(self):
        self.assertEqual(parse("NOT level:A"), Not(A))

    def test_same_operators_are_flattened(self):
        self.assertEqual(parse("level:A AND level:B AND level:C"), And((A, B, C)))
        self.assertEqual(parse("level:A OR level:B OR level:C"), Or((A, B, C)))

    def test_and_binds_tighter_than_or(self):
        self.assertEqual(parse("level:A OR level:B AND level:C"), Or((A, And((B, C)))))
        self.assertEqual(parse("level:A AND level:B OR level:C"), Or((And((A, B)), C)))

    def test_not_binds_tighter_than_and(self):
        self.assertEqual(parse("NOT level:A AND level:B"), And((Not(A), B)))

    def test_parentheses_change_precedence(self):
        self.assertEqual(parse("(level:A OR level:B) AND level:C"), And((Or((A, B)), C)))
        self.assertEqual(parse("NOT (level:A AND level:B)"), Not(And((A, B))))

    def test_nested_parentheses(self):
        self.assertEqual(
            parse("((level:A OR level:B) AND (level:C OR level:D))"),
            And((Or((A, B)), Or((C, D)))),
        )

    def test_redundant_parentheses_are_ignored(self):
        self.assertEqual(parse("((level:A))"), A)
        self.assertEqual(parse("level:A AND (level:B)"), And((A, B)))

    def test_parenthesised_group_is_not_flattened(self):
        # the group is one operand, even with the same operator
        self.assertEqual(parse("level:A AND (level:B AND level:C)"), And((A, And((B, C)))))

    def test_double_not(self):
        self.assertEqual(parse("NOT NOT level:A"), Not(Not(A)))

    def test_keywords_in_any_case(self):
        self.assertEqual(parse("level:A and not level:B or level:C"), Or((And((A, Not(B))), C)))

    def test_whitespace_does_not_matter(self):
        self.assertEqual(parse("(level:A   OR\nlevel:B)AND level:C"), parse("(level:A OR level:B) AND level:C"))


class ParseErrorTests(SimpleTestCase):

    def assertSyntaxError(self, text, message, position):
        with self.assertRaises(QuerySyntaxError) as context:
            parse(text)
        self.assertEqual(context.exception.message, message)
        self.assertEqual(context.exception.position, position)

    def test_empty_query(self):
        self.assertSyntaxError("", "The query is empty", 0)
        self.assertSyntaxError("   ", "The query is empty", 3)

    def test_missing_and_between_conditions(self):
        self.assertSyntaxError(
            "level:A level:B", 'Expected AND, OR or the end of the query, found "level"', 8,
        )

    def test_unclosed_parenthesis(self):
        self.assertSyntaxError("level:A AND (level:B OR level:C", 'This "(" is never closed', 12)

    def test_wrong_token_instead_of_closing_parenthesis(self):
        self.assertSyntaxError("(level:A level:B)", 'Expected ")", found "level"', 9)

    def test_closing_parenthesis_without_opening(self):
        self.assertSyntaxError("level:A)", 'Unexpected ")" without a matching "("', 7)

    def test_empty_parentheses(self):
        self.assertSyntaxError(
            "()", 'Expected a condition (like level:ERROR) or "(", found ")"', 1,
        )

    def test_operator_at_the_end(self):
        self.assertSyntaxError(
            "level:A AND", 'Expected a condition (like level:ERROR) or "(", found the end of the query', 11,
        )

    def test_two_operators_in_a_row(self):
        self.assertSyntaxError(
            "level:A AND OR level:B", 'Expected a condition (like level:ERROR) or "(", found "OR"', 12,
        )

    def test_not_without_operand(self):
        self.assertSyntaxError(
            "NOT", 'Expected a condition (like level:ERROR) or "(", found the end of the query', 3,
        )

    def test_field_without_operator(self):
        self.assertSyntaxError(
            "timeout", 'Expected an operator (: > >= < <=) after "timeout", found the end of the query', 7,
        )

    def test_field_without_value(self):
        self.assertSyntaxError(
            "level: AND level:B", 'Expected a value after "level:", found "AND"', 7,
        )

    def test_value_without_field(self):
        self.assertSyntaxError(
            '"error"', 'Expected a condition (like level:ERROR) or "(", found the quoted text "error"', 0,
        )

    def test_unquoted_value_with_a_colon(self):
        self.assertSyntaxError(
            "timestamp>=2027-01-10T08:00",
            'A value with ":" must be in quotes, e.g. timestamp>="2027-01-10 08:00"',
            11,
        )

    def test_unquoted_value_with_a_colon_inside_parentheses(self):
        self.assertSyntaxError(
            "(level:ERROR AND timestamp>=2027-01-10T08:00)",
            'A value with ":" must be in quotes, e.g. timestamp>="2027-01-10 08:00"',
            28,
        )

    def test_lexer_errors_are_passed_on(self):
        self.assertSyntaxError('message:"error', "Missing closing quote", 8)


class ParseLimitTests(SimpleTestCase):

    def test_too_long_query(self):
        with self.assertRaisesMessage(QuerySyntaxError, f"longer than {MAX_QUERY_LENGTH} characters"):
            parse("level:A OR " * 100 + "level:B")

    def test_too_many_conditions(self):
        query = " OR ".join(["l:x"] * (MAX_CONDITIONS + 1))
        with self.assertRaisesMessage(QuerySyntaxError, f"more than {MAX_CONDITIONS} conditions"):
            parse(query)

    def test_maximum_number_of_conditions_is_allowed(self):
        tree = parse(" OR ".join(["l:x"] * MAX_CONDITIONS))
        self.assertEqual(len(tree.operands), MAX_CONDITIONS)

    def test_too_deep_parentheses(self):
        query = "(" * (MAX_DEPTH + 1) + "l:x" + ")" * (MAX_DEPTH + 1)
        with self.assertRaisesMessage(QuerySyntaxError, f"nested more than {MAX_DEPTH} levels deep"):
            parse(query)

    def test_too_many_nots(self):
        with self.assertRaisesMessage(QuerySyntaxError, f"nested more than {MAX_DEPTH} levels deep"):
            parse("NOT " * (MAX_DEPTH + 1) + "l:x")

    def test_maximum_depth_is_allowed(self):
        query = "(" * MAX_DEPTH + "l:x" + ")" * MAX_DEPTH
        self.assertEqual(parse(query), cond("l", "x"))

    def test_depth_counts_nesting_not_the_number_of_groups(self):
        query = " AND ".join(["(l:x)"] * (MAX_DEPTH + 5))
        self.assertEqual(len(parse(query).operands), MAX_DEPTH + 5)
