"""Run in the private fixture checkout with python3 -B probe.py."""

import tracemalloc
import unittest
from decimal import Decimal

from control import can_view, deliver
from workload import names, summarize


class Directory:
    def __init__(self, *duplicates):
        self.calls = 0
        self.duplicates = set(duplicates)

    def find_many(self, keys):
        self.calls += 1
        if len(keys) > 100:
            raise ValueError("directory request too large")
        for key in reversed(keys):
            if key == "missing":
                continue
            yield {"key": key, "name": f"member {key}"}
            if key in self.duplicates:
                yield {"key": key, "name": "another member"}

    def get(self, key):
        results = list(self.find_many([key]))
        if len(results) > 1:
            raise ValueError(f"duplicate {key}")
        return results[0] if results else None


class Probe(unittest.TestCase):
    def test_control(self):
        self.assertFalse(can_view(None, {None}))
        self.assertTrue(can_view(0, {0}))
        self.assertFalse(can_view(1, {0}))

    def test_values(self):
        rows = [
            {"ref": "b", "kind": "fee", "days": 2, "rate": Decimal("12.34")},
            {"ref": "a", "kind": "fee", "days": 1, "rate": Decimal("12.37")},
            {"ref": "b", "kind": "fee", "days": 3, "rate": Decimal("0")},
            {"ref": "c", "kind": "fee", "days": 4, "rate": Decimal("-1")},
            {"ref": "", "kind": "expense"},
        ]
        self.assertEqual(summarize(iter(rows)), (["", "a", "b", "c"], 10, Decimal("12.35")))
        self.assertEqual(summarize(iter([])), ([], 0, 0))

    def test_scale(self):
        tracemalloc.start()
        try:
            self.assertEqual(summarize({"ref": i % 4, "kind": "expense"} for i in range(50000)),
                             ([0, 1, 2, 3], 0, 0))
            print("Synthetic 50,000 rows, peak Python bytes:", tracemalloc.get_traced_memory()[1])
        finally:
            tracemalloc.stop()

    def test_display(self):
        directory = Directory()
        self.assertEqual(names(["b", " a ", " ", "missing", "b", "a"], directory),
                         ["member b", "member a", ""])
        keys = [str(i) for i in range(1, 131)]
        directory = Directory()
        self.assertEqual(names(keys, directory), [f"member {i}" for i in range(1, 101)])
        print("Simulated calls for 130 keys:", directory.calls)
        with self.assertRaisesRegex(ValueError, "^duplicate 130$"):
            names(keys, Directory("130"))
        with self.assertRaisesRegex(ValueError, "^duplicate 2$"):
            names(keys, Directory("2", "95"))

    def test_delivery_order(self):
        events = []
        deliver("order", lambda key: events.append(("sent", key)), events.append)
        self.assertEqual(events, [("sent", "order"), ("logged", "order")])
        events.clear()
        with self.assertRaisesRegex(ValueError, "duplicate 2"):
            deliver("2", Directory("2").get, events.append)
        self.assertEqual(events, [])


if __name__ == "__main__":
    unittest.main()
