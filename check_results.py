"""Отдельная сверка результатов с исходными строками, без импорта анализа."""

import csv
import hashlib
import json
import math
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path


ROOT = Path(__file__).resolve().parent


def load(relative_path):
    with (ROOT / relative_path).open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def time_value(value):
    if not value:
        return None
    # Другой способ разбора дробной части для проверки на Python 3.9.
    head, dot, fraction = value.partition(".")
    return datetime.fromisoformat(head + ("." + fraction.ljust(6, "0") if dot else ""))


def main():
    manifest = json.loads((ROOT / "data/manifest.json").read_text(encoding="utf-8"))
    for item in manifest:
        data = (ROOT / "data" / item["file"]).read_bytes()
        assert hashlib.sha256(data).hexdigest() == item["prepared_sha256"]
        assert len(load("data/" + item["file"])) == item["rows"]

    first_attempt = {}
    first_statuses = {}
    first_paid = {}
    first_paid_periods = {}
    paid_times = defaultdict(list)
    failure_counts = Counter()
    ordinary_statuses = Counter()
    seen_orders = set()
    cutoff = None
    first_timestamp = None
    rows = load("data/orders.csv")

    for row in rows:
        assert row["id"] not in seen_orders
        seen_orders.add(row["id"])
        stamp = time_value(row["created_at"])
        cutoff = stamp if cutoff is None else max(cutoff, stamp)
        first_timestamp = stamp if first_timestamp is None else min(first_timestamp, stamp)
        if row["trial"] != "f" or Decimal(row["amount"]) <= 0:
            continue
        user = row["user_id"]
        ordinary_statuses[row["status"]] += 1
        if user not in first_attempt or stamp < first_attempt[user]:
            first_attempt[user] = stamp
            first_statuses[user] = {row["status"]}
        elif stamp == first_attempt[user]:
            first_statuses[user].add(row["status"])
        if row["status"] == "failed":
            failure_counts[user] += 1
        if row["status"] == "paid":
            paid_times[user].append(stamp)
            if user not in first_paid or stamp < first_paid[user]:
                first_paid[user] = stamp
                first_paid_periods[user] = {row["period_id"]}
            elif stamp == first_paid[user]:
                first_paid_periods[user].add(row["period_id"])

    summary = json.loads((ROOT / "results/summary.json").read_text(encoding="utf-8"))
    assert summary["source_orders"] == len(rows)
    assert summary["ordinary_order_users"] == len(first_attempt)
    assert summary["ordinary_orders"] == sum(ordinary_statuses.values())
    assert summary["ordinary_order_statuses"] == ordinary_statuses
    assert time_value(summary["last_order_at"]) == cutoff
    assert time_value(summary["first_order_at"]) == first_timestamp

    all_failed_first = {u for u in first_attempt if first_statuses[u] == {"failed"}}
    failed_cohort = {u for u in all_failed_first if first_attempt[u] <= cutoff - timedelta(days=30)}
    failure_rows = load("results/after_failure_users.csv")
    assert len(failure_rows) == len({row["UserId"] for row in failure_rows})
    assert {row["UserId"] for row in failure_rows} == failed_cohort
    for row in failure_rows:
        user = row["UserId"]
        start = first_attempt[user]
        next_time = min(paid_times.get(user, []), default=None)
        assert time_value(row["FirstFailedOrderAt"]) == start
        assert time_value(row["NextPaidOrderAt"]) == next_time
        for days in (1, 7, 30):
            expected = int(next_time is not None and start < next_time <= start + timedelta(days=days))
            assert int(row["PaidWithin" + str(days) + "d"]) == expected
    assert summary["after_failure"]["all_first_failed_users"] == len(all_failed_first)
    assert summary["after_failure"]["cohort_users"] == len(failed_cohort)
    assert summary["after_failure"]["excluded_recent_users"] == len(all_failed_first) - len(failed_cohort)
    assert summary["after_failure"]["mixed_first_status_users"] == sum(len(v) > 1 for v in first_statuses.values())

    monthly_ids = {row["id"] for row in load("data/product_periods.csv") if int(row["duration_months"]) == 1}
    all_monthly = {u for u in first_paid if first_paid_periods[u].issubset(monthly_ids)}
    repeat_cohort = {u for u in all_monthly if first_paid[u] <= cutoff - timedelta(days=90)}
    repeat_rows = load("results/repeat_purchase_users.csv")
    assert len(repeat_rows) == len({row["UserId"] for row in repeat_rows})
    assert {row["UserId"] for row in repeat_rows} == repeat_cohort
    for row in repeat_rows:
        user = row["UserId"]
        start = first_paid[user]
        next_time = min((stamp for stamp in paid_times[user] if stamp > start), default=None)
        assert time_value(row["FirstMonthlyPaidOrderAt"]) == start
        assert time_value(row["NextPaidOrderAt"]) == next_time
        for days in (30, 45, 90):
            expected = int(next_time is not None and start < next_time <= start + timedelta(days=days))
            assert int(row["RepeatWithin" + str(days) + "d"]) == expected
    assert summary["repeat_purchase"]["all_monthly_first_buyers"] == len(all_monthly)
    assert summary["repeat_purchase"]["cohort_users"] == len(repeat_cohort)
    assert summary["repeat_purchase"]["excluded_recent_buyers"] == len(all_monthly) - len(repeat_cohort)
    assert summary["repeat_purchase"]["mixed_first_period_users"] == sum(len(v) > 1 for v in first_paid_periods.values())

    for filename, cohort, source_dates, windows, count_key, summary_key in [
        ("after_failure_summary.csv", failed_cohort, first_attempt, (1, 7, 30), "UsersWithPaidOrder", "after_failure"),
        ("repeat_purchase_summary.csv", repeat_cohort, first_paid, (30, 45, 90), "UsersWithRepeatOrder", "repeat_purchase"),
    ]:
        table = load("results/" + filename)
        assert [int(row["Days"]) for row in table] == list(windows)
        for row, stored in zip(table, summary[summary_key]["windows"]):
            days = int(row["Days"])
            count = sum(any(source_dates[u] < stamp <= source_dates[u] + timedelta(days=days) for stamp in paid_times[u]) for u in cohort)
            assert int(row["Users"]) == len(cohort) == stored["Users"]
            assert int(row[count_key]) == count == stored[count_key]
            assert math.isclose(float(row["Share"]), count / len(cohort))
            assert math.isclose(stored["Share"], count / len(cohort))

    ranked = load("results/failed_orders_by_user.csv")
    assert len(ranked) == len(failure_counts)
    assert {row["UserId"]: int(row["FailedOrders"]) for row in ranked} == failure_counts
    expected_order = sorted(failure_counts, key=lambda user: (-failure_counts[user], user))
    assert [row["UserId"] for row in ranked] == expected_order
    top_n = math.ceil(len(failure_counts) / 10)
    for i, row in enumerate(ranked, 1):
        assert int(row["Rank"]) == i
        assert int(row["InTop10Percent"]) == int(i <= top_n)
    top_orders = sum(sorted(failure_counts.values(), reverse=True)[:top_n])
    total_failures = sum(failure_counts.values())
    concentration = summary["failure_concentration"]
    assert concentration["top_users"] == top_n
    assert concentration["top_failed_orders"] == top_orders
    assert concentration["failed_orders"] == total_failures
    assert concentration["users_with_failed_orders"] == len(failure_counts)
    assert math.isclose(concentration["top_failed_order_share"], top_orders / total_failures)
    assert concentration["more_than_half_hypothesis_supported"] == (top_orders > total_failures / 2)
    grouped = {row["Group"]: row for row in load("results/failure_concentration.csv")}
    for label, accounts, orders in [
        ("top_10_percent", top_n, top_orders),
        ("other_users", len(failure_counts) - top_n, total_failures - top_orders),
    ]:
        assert int(grouped[label]["Users"]) == accounts
        assert int(grouped[label]["FailedOrders"]) == orders
        assert math.isclose(float(grouped[label]["ShareOfFailedOrders"]), orders / total_failures)

    expected_groups = defaultdict(lambda: [0, 0])
    for number in failure_counts.values():
        label = "1" if number == 1 else "2-4" if number <= 4 else "5-9" if number <= 9 else "10+"
        expected_groups[label][0] += 1
        expected_groups[label][1] += number
    for row in load("results/failure_distribution.csv"):
        assert [int(row["Users"]), int(row["FailedOrders"])] == expected_groups[row["FailedOrdersPerUser"]]
    print("OK: исходные файлы, состав обеих групп, все пользовательские строки, сроки, доли и распределение failed сверены.")


if __name__ == "__main__":
    main()
