"""Lexer: splits the query text into tokens.

    (level:WARNING OR level:ERROR) AND message:"error occured"

becomes

    LPAREN WORD(level) OP(:) WORD(WARNING) OR WORD(level) OP(:) WORD(ERROR) RPAREN
    AND WORD(message) OP(:) STRING(error occured) EOF
"""

from dataclasses import dataclass
from enum import Enum

from analytics.logquery.errors import QuerySyntaxError


class TokenType(Enum):
    AND = "AND"
    OR = "OR"
    NOT = "NOT"
    LPAREN = "("
    RPAREN = ")"
    OP = "operator"
    WORD = "word"
    STRING = "quoted text"
    EOF = "end of query"


@dataclass(frozen=True)
class Token:
    type: TokenType
    value: str
    position: int  # 0-based index of the first character in the query


KEYWORDS = {"AND": TokenType.AND, "OR": TokenType.OR, "NOT": TokenType.NOT}

# longest first, so ">=" is not read as ">" followed by "="
OPERATORS = (">=", "<=", ":", ">", "<")

# characters that end a word (besides whitespace)
SPECIAL_CHARACTERS = set('()"') | set("".join(OPERATORS)) | {"="}

ESCAPES = {'"': '"', "\\": "\\"}


def tokenize(text):
    """Return the list of tokens in 'text', always ending with an EOF token."""
    tokens = []
    position = 0
    length = len(text)

    while position < length:
        char = text[position]

        if char.isspace():
            position += 1

        elif char == "(":
            tokens.append(Token(TokenType.LPAREN, char, position))
            position += 1

        elif char == ")":
            tokens.append(Token(TokenType.RPAREN, char, position))
            position += 1

        elif char == '"':
            token, position = _read_string(text, position)
            tokens.append(token)

        elif operator := _match_operator(text, position):
            tokens.append(Token(TokenType.OP, operator, position))
            position += len(operator)

        elif char in SPECIAL_CHARACTERS:
            raise QuerySyntaxError(f'Unexpected character "{char}"', position)

        else:
            token, position = _read_word(text, position)
            tokens.append(token)

    tokens.append(Token(TokenType.EOF, "", length))
    return tokens


def _match_operator(text, position):
    for operator in OPERATORS:
        if text.startswith(operator, position):
            return operator
    return None


def _read_word(text, start):
    # a word runs until whitespace or a special character
    end = start
    while end < len(text) and not text[end].isspace() and text[end] not in SPECIAL_CHARACTERS:
        end += 1
    word = text[start:end]

    keyword = KEYWORDS.get(word.upper())  # keywords are case-insensitive: AND, and, And
    if keyword:
        return Token(keyword, word.upper(), start), end
    return Token(TokenType.WORD, word, start), end


def _read_string(text, start):
    # a quoted string; inside it \" is a quote and \\ is a backslash
    chars = []
    position = start + 1  # skip the opening quote

    while position < len(text):
        char = text[position]
        if char == '"':
            return Token(TokenType.STRING, "".join(chars), start), position + 1
        if char == "\\":
            escaped = text[position + 1] if position + 1 < len(text) else ""
            if escaped not in ESCAPES:
                raise QuerySyntaxError('Only \\" and \\\\ can follow a backslash', position)
            chars.append(ESCAPES[escaped])
            position += 2
        else:
            chars.append(char)
            position += 1

    raise QuerySyntaxError("Missing closing quote", start)
