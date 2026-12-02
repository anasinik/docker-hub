from django.test import SimpleTestCase

from analytics.logquery.errors import QuerySyntaxError
from analytics.logquery.lexer import Token, TokenType, tokenize

T = TokenType


def types_and_values(text):
    return [(token.type, token.value) for token in tokenize(text)]


class TokenizeTests(SimpleTestCase):

    def test_empty_query_has_only_eof(self):
        self.assertEqual(tokenize(""), [Token(T.EOF, "", 0)])
        self.assertEqual(tokenize("   "), [Token(T.EOF, "", 3)])

    def test_simple_condition(self):
        self.assertEqual(
            tokenize("level:ERROR"),
            [
                Token(T.WORD, "level", 0),
                Token(T.OP, ":", 5),
                Token(T.WORD, "ERROR", 6),
                Token(T.EOF, "", 11),
            ],
        )

    def test_example_from_specification(self):
        self.assertEqual(
            types_and_values('(level:WARNING OR level:ERROR) AND message:"error occured"'),
            [
                (T.LPAREN, "("),
                (T.WORD, "level"), (T.OP, ":"), (T.WORD, "WARNING"),
                (T.OR, "OR"),
                (T.WORD, "level"), (T.OP, ":"), (T.WORD, "ERROR"),
                (T.RPAREN, ")"),
                (T.AND, "AND"),
                (T.WORD, "message"), (T.OP, ":"), (T.STRING, "error occured"),
                (T.EOF, ""),
            ],
        )

    def test_keywords_are_case_insensitive(self):
        self.assertEqual(
            types_and_values("a and b Or not c"),
            [
                (T.WORD, "a"), (T.AND, "AND"), (T.WORD, "b"), (T.OR, "OR"),
                (T.NOT, "NOT"), (T.WORD, "c"), (T.EOF, ""),
            ],
        )

    def test_keyword_inside_a_word_is_a_word(self):
        self.assertEqual(
            types_and_values("ANDROID notice"),
            [(T.WORD, "ANDROID"), (T.WORD, "notice"), (T.EOF, "")],
        )

    def test_quoted_keyword_is_a_string(self):
        self.assertEqual(
            types_and_values('message:"not"'),
            [(T.WORD, "message"), (T.OP, ":"), (T.STRING, "not"), (T.EOF, "")],
        )

    def test_comparison_operators(self):
        self.assertEqual(
            [token.value for token in tokenize("a>=1 b<=2 c>3 d<4") if token.type == T.OP],
            [">=", "<=", ">", "<"],
        )

    def test_operator_needs_no_spaces_around_it(self):
        self.assertEqual(
            types_and_values("http_status >= 500"),
            types_and_values("http_status>=500"),
        )

    def test_parentheses_end_a_word(self):
        self.assertEqual(
            types_and_values("(level:ERROR)"),
            [(T.LPAREN, "("), (T.WORD, "level"), (T.OP, ":"), (T.WORD, "ERROR"), (T.RPAREN, ")"), (T.EOF, "")],
        )

    def test_string_keeps_spaces_and_special_characters(self):
        token = tokenize('"a (b) : c >= d"')[0]
        self.assertEqual(token, Token(T.STRING, "a (b) : c >= d", 0))

    def test_string_escapes(self):
        self.assertEqual(tokenize(r'"say \"hi\" C:\\temp"')[0].value, 'say "hi" C:\\temp')

    def test_empty_string(self):
        self.assertEqual(tokenize('""')[0], Token(T.STRING, "", 0))

    def test_word_keeps_other_characters(self):
        self.assertEqual(tokenize("repositories.views")[0].value, "repositories.views")
        self.assertEqual(tokenize("2027-01-10")[0].value, "2027-01-10")
        self.assertEqual(tokenize("čćšđž")[0].value, "čćšđž")


class TokenizeErrorTests(SimpleTestCase):

    def assertSyntaxError(self, text, message, position):
        with self.assertRaises(QuerySyntaxError) as context:
            tokenize(text)
        self.assertEqual(context.exception.message, message)
        self.assertEqual(context.exception.position, position)

    def test_missing_closing_quote(self):
        self.assertSyntaxError('message:"error', "Missing closing quote", 8)

    def test_unknown_escape(self):
        self.assertSyntaxError(r'"a\nb"', 'Only \\" and \\\\ can follow a backslash', 2)

    def test_backslash_at_the_end(self):
        self.assertSyntaxError('"a\\', 'Only \\" and \\\\ can follow a backslash', 2)

    def test_lone_equals_sign(self):
        self.assertSyntaxError("http_status=500", 'Unexpected character "="', 11)

    def test_error_message_shows_a_one_based_position(self):
        with self.assertRaises(QuerySyntaxError) as context:
            tokenize('a "b')
        self.assertEqual(str(context.exception), "Missing closing quote (at character 3)")
