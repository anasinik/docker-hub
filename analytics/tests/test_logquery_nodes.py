import dataclasses

from django.test import SimpleTestCase

from analytics.logquery.nodes import And, Condition, Not, Or, to_dict


class NodeTests(SimpleTestCase):

    def test_trees_with_the_same_meaning_are_equal(self):
        first = And((Condition("level", ":", "ERROR", position=1), Not(Condition("logger", ":", "django"))))
        second = And((Condition("level", ":", "ERROR", position=7), Not(Condition("logger", ":", "django"))))
        self.assertEqual(first, second)

    def test_different_trees_are_not_equal(self):
        a = Condition("level", ":", "ERROR")
        b = Condition("level", ":", "INFO")
        self.assertNotEqual(And((a, b)), Or((a, b)))
        self.assertNotEqual(And((a, b)), And((b, a)))
        self.assertNotEqual(Condition("message", ":", "x"), Condition("message", ":", "x", quoted=True))

    def test_nodes_are_immutable(self):
        condition = Condition("level", ":", "ERROR")
        with self.assertRaises(dataclasses.FrozenInstanceError):
            condition.value = "INFO"

    def test_nodes_can_be_used_in_sets(self):
        # frozen dataclasses are hashable
        self.assertEqual(len({Condition("level", ":", "ERROR"), Condition("level", ":", "ERROR")}), 1)


class ToDictTests(SimpleTestCase):

    def test_condition(self):
        self.assertEqual(
            to_dict(Condition("message", ":", "timed out", quoted=True, position=4)),
            {"type": "condition", "field": "message", "operator": ":", "value": "timed out", "quoted": True},
        )

    def test_tree(self):
        a = Condition("level", ":", "ERROR")
        b = Condition("http_status", ">=", "500")
        self.assertEqual(
            to_dict(And((Or((a, b)), Not(a)))),
            {
                "type": "and",
                "operands": [
                    {"type": "or", "operands": [to_dict(a), to_dict(b)]},
                    {"type": "not", "operand": to_dict(a)},
                ],
            },
        )

    def test_rejects_something_that_is_not_a_node(self):
        with self.assertRaises(TypeError):
            to_dict("level:ERROR")
