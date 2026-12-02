"""Nodes of the syntax tree that the parser builds.

    (level:WARNING OR level:ERROR) AND message:"error occured"

becomes

    And(operands=(
        Or(operands=(
            Condition(field="level", operator=":", value="WARNING"),
            Condition(field="level", operator=":", value="ERROR"),
        )),
        Condition(field="message", operator=":", value="error occured", quoted=True),
    ))

Parentheses are not stored: they only decide the shape of the tree.
"""

import dataclasses


@dataclasses.dataclass(frozen=True)
class Condition:
    field: str      # level, message, ...
    operator: str   # ":", ">", ">=", "<", "<="
    value: str      # raw text, checked and converted later
    quoted: bool = False  # message:"two words" (phrase) vs message:word
    # where the condition starts in the query, for error messages;
    # not compared, so two trees are equal when they mean the same query
    position: int = dataclasses.field(default=0, compare=False)


@dataclasses.dataclass(frozen=True)
class Not:
    operand: "Node"


@dataclasses.dataclass(frozen=True)
class And:
    operands: tuple["Node", ...]  # at least two: a AND b AND c -> And((a, b, c))


@dataclasses.dataclass(frozen=True)
class Or:
    operands: tuple["Node", ...]  # at least two: a OR b OR c -> Or((a, b, c))


Node = Condition | Not | And | Or
