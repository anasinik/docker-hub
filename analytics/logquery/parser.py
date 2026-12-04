"""Recursive descent parser: tokens -> syntax tree.

Every grammar rule is one method:

    query      = or_expr EOF                     -> parse()
    or_expr    = and_expr { "OR" and_expr }      -> _or_expr()
    and_expr   = not_expr { "AND" not_expr }     -> _and_expr()
    not_expr   = "NOT" not_expr | primary        -> _not_expr()
    primary    = "(" or_expr ")" | condition     -> _primary()
    condition  = WORD OP (WORD | STRING)         -> _condition()

The deeper a rule is in this chain, the tighter its operator binds:
NOT before AND before OR, so "a OR b AND c" means "a OR (b AND c)".
"""

from analytics.logquery.errors import QuerySyntaxError
from analytics.logquery.lexer import TokenType, tokenize
from analytics.logquery.nodes import And, Condition, Not, Or

MAX_QUERY_LENGTH = 1000
MAX_CONDITIONS = 50
# nested parentheses and NOTs; also keeps the recursion far from Python's limit
MAX_DEPTH = 20


def parse(text):
    if len(text) > MAX_QUERY_LENGTH:
        raise QuerySyntaxError(f"The query is longer than {MAX_QUERY_LENGTH} characters")
    return Parser(tokenize(text)).parse()


class Parser:

    def __init__(self, tokens):
        self.tokens = tokens
        self.index = 0
        self.depth = 0
        self.conditions = 0

    def _peek(self):
        return self.tokens[self.index]

    def _advance(self):
        token = self.tokens[self.index]
        if token.type is not TokenType.EOF:  # stay on EOF, it is always the last token
            self.index += 1
        return token

    def _error(self, message, token=None):
        token = token or self._peek()
        return QuerySyntaxError(message, token.position)

    def _enter(self, token):
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise self._error(f"The query is nested more than {MAX_DEPTH} levels deep", token)

    def _leave(self):
        self.depth -= 1

    # grammar rules

    def parse(self):
        if self._peek().type is TokenType.EOF:
            raise self._error("The query is empty")

        tree = self._or_expr()

        token = self._peek()
        if token.type is TokenType.RPAREN:
            raise self._error('Unexpected ")" without a matching "("')
        if token.type is not TokenType.EOF:
            raise self._error(f"Expected AND, OR or the end of the query, found {describe(token)}")
        return tree

    def _or_expr(self):
        operands = [self._and_expr()]
        while self._peek().type is TokenType.OR:
            self._advance()
            operands.append(self._and_expr())
        return operands[0] if len(operands) == 1 else Or(tuple(operands))

    def _and_expr(self):
        operands = [self._not_expr()]
        while self._peek().type is TokenType.AND:
            self._advance()
            operands.append(self._not_expr())
        return operands[0] if len(operands) == 1 else And(tuple(operands))

    def _not_expr(self):
        if self._peek().type is not TokenType.NOT:
            return self._primary()

        token = self._advance()
        self._enter(token)
        operand = self._not_expr()
        self._leave()
        return Not(operand)

    def _primary(self):
        token = self._peek()

        if token.type is TokenType.LPAREN:
            self._advance()
            self._enter(token)
            tree = self._or_expr()
            self._leave()

            closing = self._peek()
            if closing.type is TokenType.EOF:
                raise self._error('This "(" is never closed', token)
            if closing.type is not TokenType.RPAREN:
                raise self._error(f'Expected ")", found {describe(closing)}')
            self._advance()
            return tree

        if token.type is TokenType.WORD:
            return self._condition()

        raise self._error(f"Expected a condition (like level:ERROR) or \"(\", found {describe(token)}")

    def _condition(self):
        field = self._advance()

        operator = self._peek()
        if operator.type is not TokenType.OP:
            raise self._error(f'Expected an operator (: > >= < <=) after "{field.value}", found {describe(operator)}')
        self._advance()

        value = self._peek()
        if value.type not in (TokenType.WORD, TokenType.STRING):
            raise self._error(f'Expected a value after "{field.value}{operator.value}", found {describe(value)}')
        self._advance()

        if self._peek().type is TokenType.OP:
            # timestamp>=2027-01-10T08:00 is read as ...T08 followed by ":" and "00",
            # so the error points at that unexpected operator
            raise self._error(
                f'A value with "{self._peek().value}" must be in quotes, e.g. timestamp>="2027-01-10 08:00"'
            )

        self.conditions += 1
        if self.conditions > MAX_CONDITIONS:
            raise self._error(f"The query has more than {MAX_CONDITIONS} conditions", field)

        return Condition(
            field=field.value,
            operator=operator.value,
            value=value.value,
            quoted=value.type is TokenType.STRING,
            position=field.position,
        )


def describe(token):
    if token.type is TokenType.EOF:
        return "the end of the query"
    if token.type is TokenType.WORD:
        return f'"{token.value}"'
    if token.type is TokenType.STRING:
        return f'the quoted text "{token.value}"'
    return f'"{token.value}"'
