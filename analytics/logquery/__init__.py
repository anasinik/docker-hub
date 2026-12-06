"""Log query language: text -> tokens -> syntax tree -> Elasticsearch query.

The grammar is described in docs/log-query-syntax.md.

    >>> parse_query('(level:WARNING OR level:ERROR) AND message:"error occured"')
    {"bool": {"must": [...]}}
"""

from analytics.logquery.errors import QuerySyntaxError
from analytics.logquery.parser import parse
from analytics.logquery.translator import ranks_by_relevance, to_elasticsearch

__all__ = ["QuerySyntaxError", "parse", "parse_query", "ranks_by_relevance", "to_elasticsearch"]


def parse_query(text):
    """Parse the query text and return the Elasticsearch query (raises QuerySyntaxError)."""
    return to_elasticsearch(parse(text))
