"""Small, intentionally repetitive baseline for evaluating the auditor."""

from decimal import Decimal


def summarize(rows):
    entries = list(rows)
    references = sorted({row["ref"] for row in entries})
    days = Decimal(0)
    units = Decimal(0)
    cost = Decimal(0)
    for row in entries:
        if row["kind"] == "fee":
            days += row["days"]
            if row["rate"] > 0:
                units += row["days"]
                cost += row["rate"] * row["days"]
    return references, days, cost / units if units > 0 else Decimal(0)


def names(keys, directory):
    selected = []
    for key in keys:
        if key.strip():
            if key.strip() not in selected:
                selected.append(key.strip())
    labels = []
    for key in selected:
        row = directory.get(key)
        labels.append(row["name"] if row else "")
    return labels[:100]
