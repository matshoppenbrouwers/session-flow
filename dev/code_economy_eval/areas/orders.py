"""Small baseline with unrelated jobs in one file, for checking that an audit reviews each."""


def latest_prices(skus, store):
    prices = {}
    for sku in skus:
        for row in store.select("prices", [sku]):
            if sku not in prices or row["at"] > prices[sku]["at"]:
                prices[sku] = row
    return {sku: row["amount"] for sku, row in prices.items()}


def submit(order, store):
    record = {
        "id": order["id"],
        "sku": order["sku"],
        "quantity": order["quantity"],
        "note": order.get("note", ""),
    }
    store.insert("orders", record)
    return record["id"]


def amend(order, store):
    record = {
        "id": order["id"],
        "sku": order["sku"],
        "quantity": order["quantity"],
        "note": order.get("note", ""),
    }
    store.update("orders", record)
    return record["id"]


def summary(orders):
    lines = []
    for order in orders:
        record = {
            "id": order["id"],
            "sku": order["sku"],
            "quantity": order["quantity"],
            "note": order.get("note", ""),
        }
        lines.append(" ".join(str(value) for value in record.values()).strip())
    return lines
