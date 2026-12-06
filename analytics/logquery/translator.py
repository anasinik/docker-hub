"""Translator: syntax tree -> Elasticsearch query DSL.

    A AND B   -> {"bool": {"must": [A, B]}}
    A OR B    -> {"bool": {"should": [A, B], "minimum_should_match": 1}}
    NOT A     -> {"bool": {"must_not": [A]}}
    condition -> the clause of its field (see fields.py)
"""

from analytics.logquery.errors import QuerySyntaxError
from analytics.logquery.fields import FIELDS
from analytics.logquery.nodes import And, Condition, Not, Or


def to_elasticsearch(tree):
    """Return the Elasticsearch query for the syntax tree (raises QuerySyntaxError)."""
    match tree:
        case Condition():
            return _condition(tree)
        case Not(operand=operand):
            return {"bool": {"must_not": [to_elasticsearch(operand)]}}
        case And(operands=operands):
            return {"bool": {"must": [to_elasticsearch(operand) for operand in operands]}}
        case Or(operands=operands):
            return {
                "bool": {
                    "should": [to_elasticsearch(operand) for operand in operands],
                    "minimum_should_match": 1,
                }
            }
    raise TypeError(f"Not a query node: {tree!r}")


def _condition(condition):
    field = FIELDS.get(condition.field.lower())
    if field is None:
        raise QuerySyntaxError(
            f'Unknown field "{condition.field}", use one of: {", ".join(FIELDS)}',
            condition.position,
        )

    if condition.operator not in field.operators:
        raise QuerySyntaxError(
            f'"{field.name}" does not support "{condition.operator}", use {" ".join(field.operators)}',
            condition.position,
        )

    try:
        clause = field.to_query(condition.operator, condition.value, condition.quoted)
    except ValueError as error:
        raise QuerySyntaxError(str(error), condition.position) from None

    if field.scored:
        return clause
    return {"constant_score": {"filter": clause}}


def ranks_by_relevance(tree):
    # True when the query has a scored condition (message) outside NOT: under NOT it only
    # excludes hits (must_not), and without one every hit has the same score
    match tree:
        case Condition():
            field = FIELDS.get(tree.field.lower())
            return field is not None and field.scored
        case Not():
            return False
        case And(operands=operands) | Or(operands=operands):
            return any(ranks_by_relevance(operand) for operand in operands)
    raise TypeError(f"Not a query node: {tree!r}")
