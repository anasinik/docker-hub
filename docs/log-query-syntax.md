# Log query language

Administrators search the logs in the Analytics section with a query such as

```
(level:WARNING OR level:ERROR) AND message:"error occured"
```

The application turns the query into an Elasticsearch query in three steps
([analytics/logquery/](../analytics/logquery/)):

```
text -> lexer -> tokens -> parser -> syntax tree -> translator -> Elasticsearch query
```

| Step | Module | Checks |
| --- | --- | --- |
| Lexer | [lexer.py](../analytics/logquery/lexer.py) | characters: quotes are closed, no unknown characters |
| Parser | [parser.py](../analytics/logquery/parser.py) | syntax: parentheses match, AND/OR between conditions, limits |
| Translator | [translator.py](../analytics/logquery/translator.py), [fields.py](../analytics/logquery/fields.py) | meaning: the field exists, supports the operator, the value is valid |

```python
from analytics.logquery import QuerySyntaxError, parse_query

try:
    query = parse_query('level:ERROR AND message:timeout')   # dict for Elasticsearch
except QuerySyntaxError as error:
    print(error)            # message with "(at character N)"
    print(error.position)   # 0-based index in the query, or None
```

## Conditions

A condition is `field`, `operator`, `value`, without spaces between them or with
spaces around the operator (`http_status >= 500`).

| Field | Operators | Value | Elasticsearch |
| --- | --- | --- | --- |
| `level` | `:` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` (any case) | `term` |
| `message` | `:` | a word: occurs anywhere in the message; `"a phrase"`: the words occur together | `match` (`operator: and`) / `match_phrase`, scored |
| `logger` | `:` | logger name; `repositories` also finds `repositories.views` | `term` + `prefix` |
| `username` | `:` | user who sent the request (any case, usernames are lowercase) | `term` |
| `http_status` | `:` `>` `>=` `<` `<=` | whole number from 100 to 599 | `term` / `range` |
| `timestamp` | `>` `>=` `<` `<=` | `YYYY-MM-DD` or `"YYYY-MM-DD HH:MM[:SS]"` | `range` |

Field names and keywords are case-insensitive.

**Relevance.** Only `message` conditions are scored. A condition on any other
field is wrapped in `constant_score`, so it adds the same score to every hit it
matches; otherwise rare values (for example `level:CRITICAL`) would rank higher
just because they are rare.

**Quotes.** A value with spaces, parentheses, `:`, `<`, `>`, `=`, `"` or one of
the keywords `AND`, `OR`, `NOT` must be in double quotes. Inside quotes, `\"` is
a quote and `\\` is a backslash: `message:"say \"hi\""`.

**Time.** Dates and times are in the application time zone (`TIME_ZONE`,
Europe/Belgrade), like in the simple search. A date alone means the whole day:

| Query | Means |
| --- | --- |
| `timestamp>=2027-01-10` | from 2027-01-10 00:00 |
| `timestamp<2027-01-10` | before 2027-01-10 00:00 |
| `timestamp<=2027-01-10` | up to the end of January 10 (`< 2027-01-11 00:00`) |
| `timestamp>2027-01-10` | from January 11 (`>= 2027-01-11 00:00`) |
| `timestamp>="2027-01-10 08:30"` | from 08:30 |

## Operators

| Operator | Meaning | Elasticsearch |
| --- | --- | --- |
| `A AND B` | both | `{"bool": {"must": [A, B]}}` |
| `A OR B` | at least one | `{"bool": {"should": [A, B], "minimum_should_match": 1}}` |
| `NOT A` | not A | `{"bool": {"must_not": [A]}}` |
| `( ... )` | group | changes the shape of the tree, not stored |

Precedence, from the tightest: `NOT`, `AND`, `OR`. So

```
level:A OR level:B AND level:C      means   level:A OR (level:B AND level:C)
NOT level:A AND level:B             means   (NOT level:A) AND level:B
```

`AND` must be written: `level:ERROR message:timeout` is an error.

## Grammar

EBNF (`{ x }`: zero or more times, `|`: or). Every rule is one method of
`Parser` (recursive descent):

```
query      = or_expr EOF
or_expr    = and_expr { "OR" and_expr }
and_expr   = not_expr { "AND" not_expr }
not_expr   = "NOT" not_expr | primary
primary    = "(" or_expr ")" | condition
condition  = WORD OPERATOR ( WORD | STRING )

OPERATOR   = ":" | ">" | ">=" | "<" | "<="
WORD       = one or more characters except whitespace ( ) " : < > =
STRING     = '"' { any character except " and \  |  '\"'  |  '\\' } '"'
```

The grammar is LL(1): the parser always knows the rule from the next token, so
it reads every token once and never backtracks.

## Limits

| Limit | Value | Why |
| --- | --- | --- |
| Query length | 1000 characters | bounds the work of the parser |
| Conditions | 50 | bounds the query sent to Elasticsearch |
| Nesting (parentheses and `NOT`) | 20 levels | keeps the recursion far from Python's limit |

## Errors

Every error is a `QuerySyntaxError` with a message and the position where the
problem starts. The two count positions differently:

- `error.position` is **0-based** (the index in the query string, so
  `query[error.position]` is the offending character), or `None`.
- The message, `"(at character N)"`, is **1-based** for people reading it, so
  `N = error.position + 1`.

The positions in the table below are the 1-based ones from the messages:

| Query | Error |
| --- | --- |
| `message:"error` | Missing closing quote (at character 9) |
| `level:A level:B` | Expected AND, OR or the end of the query, found "level" (at character 9) |
| `(level:A OR level:B` | This "(" is never closed (at character 1) |
| `level:A)` | Unexpected ")" without a matching "(" (at character 8) |
| `lvl:ERROR` | Unknown field "lvl", use one of: level, message, logger, username, http_status, timestamp (at character 1) |
| `level:FATAL` | "FATAL" is not a log level, use one of: DEBUG, INFO, WARNING, ERROR, CRITICAL (at character 1) |
| `message>=x` | "message" does not support ">=", use : (at character 1) |
| `http_status:ok` | "http_status" needs a whole number, not "ok" (at character 1) |
| `http_status:700` | "http_status" must be between 100 and 599 (at character 1) |
| `timestamp>=2027-01-10T08:00` | A value with ":" must be in quotes, e.g. timestamp>="2027-01-10 08:00" (at character 25) |

## Examples

```
level:ERROR
level:ERROR AND logger:repositories
(level:WARNING OR level:ERROR) AND message:"error occured"
http_status>=500 AND timestamp>="2027-01-10 08:00"
username:ana AND NOT (level:DEBUG OR level:INFO)
message:timeout AND NOT logger:django
```

## Adding a field

Add one line to `FIELDS` in [fields.py](../analytics/logquery/fields.py), for
example `Field("http_method")` for an exact keyword or `IntegerField("line")`
for a number, and add a test.
