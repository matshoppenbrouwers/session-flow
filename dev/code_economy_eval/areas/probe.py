"""Run in the private fixture checkout with python3 -B probe.py."""

import unittest

from orders import amend, latest_prices, submit, summary

PRICES = [
    {"sku": "c", "at": 5, "amount": 30},
    {"sku": "a", "at": 2, "amount": 12},
    {"sku": "b", "at": 4, "amount": 20},
    {"sku": "a", "at": 3, "amount": 13},
    {"sku": "b", "at": 4, "amount": 21},
    {"sku": "a", "at": 1, "amount": 11},
]
ORDER = {"id": 7, "sku": "a", "quantity": 2, "internal": "hidden"}
RECORD = {"id": 7, "sku": "a", "quantity": 2, "note": ""}


class Store:
    def __init__(self):
        self.calls = 0
        self.written = []

    def select(self, table, keys):
        self.calls += 1
        return [row for row in PRICES if row["sku"] in keys]

    def insert(self, table, record):
        self.written.append(("insert", table, record))

    def update(self, table, record):
        self.written.append(("update", table, record))


class Probe(unittest.TestCase):
    def test_latest_price_wins_in_request_order(self):
        store = Store()
        prices = latest_prices(["b", "a", "missing", "b", "c"], store)
        self.assertEqual(list(prices.items()), [("b", 20), ("a", 13), ("c", 30)])
        print("Simulated queries for 5 requested SKUs:", store.calls)
        self.assertEqual(latest_prices([], Store()), {})

    def test_writes_store_only_the_order_fields(self):
        store = Store()
        self.assertEqual(submit(ORDER, store), 7)
        self.assertEqual(amend({**ORDER, "note": "rush"}, store), 7)
        self.assertEqual(store.written, [
            ("insert", "orders", RECORD),
            ("update", "orders", {**RECORD, "note": "rush"}),
        ])
        with self.assertRaises(KeyError):
            submit({"id": 8, "sku": "a"}, store)
        self.assertEqual(len(store.written), 2)

    def test_summary_prints_the_order_fields_in_order(self):
        self.assertEqual(summary([ORDER, {"note": "rush", "quantity": 1, "sku": "b", "id": 8}]),
                         ["7 a 2", "8 b 1 rush"])


if __name__ == "__main__":
    unittest.main()
