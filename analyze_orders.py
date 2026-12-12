"""Проверка трёх гипотез по истории заказов. Python 3.9+, без библиотек."""

import csv
import hashlib
import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path


ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
RESULTS = ROOT / "results"


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def write_csv(name, fields, rows):
    with (RESULTS / name).open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def parse_time(value):
    # В исходнике дробная часть секунды бывает разной длины.
    pattern = "%Y-%m-%d %H:%M:%S.%f" if "." in value else "%Y-%m-%d %H:%M:%S"
    return datetime.strptime(value, pattern)


def show_time(value):
    return value.isoformat(sep=" ") if value is not None else ""


def check_inputs():
    manifest = json.loads((DATA / "manifest.json").read_text(encoding="utf-8"))
    for item in manifest:
        path = DATA / item["file"]
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != item["prepared_sha256"]:
            raise ValueError("Изменился исходный файл: " + item["file"])
        if len(read_csv(path)) != item["rows"]:
            raise ValueError("Не совпало число строк: " + item["file"])


def collect_orders(rows):
    by_user = defaultdict(list)
    statuses = Counter()
    all_times = []
    seen_ids = set()

    for row in rows:
        if row["id"] in seen_ids:
            raise ValueError("Повтор идентификатора заказа: " + row["id"])
        seen_ids.add(row["id"])
        created = parse_time(row["created_at"])
        all_times.append(created)

        # Пробные и нулевые заказы не входят в обычные покупки и попытки.
        if row["trial"] != "f" or Decimal(row["amount"]) <= 0:
            continue
        if not row["user_id"]:
            raise ValueError("У обычного заказа не указан пользователь")
        order = {
            "id": row["id"],
            "created": created,
            "status": row["status"],
            "period": row["period_id"],
        }
        by_user[row["user_id"]].append(order)
        statuses[row["status"]] += 1

    for history in by_user.values():
        history.sort(key=lambda order: (order["created"], order["id"]))
    return by_user, statuses, min(all_times), max(all_times)


def follow_up_flags(start, next_payment, windows):
    return {
        days: int(next_payment is not None and start < next_payment <= start + timedelta(days=days))
        for days in windows
    }


def after_first_failure(by_user, cutoff):
    windows = (1, 7, 30)
    users = []
    first_failed_total = 0
    mixed_first_statuses = 0

    for user_id, history in sorted(by_user.items()):
        first_time = history[0]["created"]
        first_statuses = {o["status"] for o in history if o["created"] == first_time}
        if len(first_statuses) > 1:
            mixed_first_statuses += 1
        if first_statuses != {"failed"}:
            continue
        first_failed_total += 1

        # Для всех трёх сроков берётся одна группа с полными 30 днями.
        if first_time > cutoff - timedelta(days=30):
            continue
        paid_times = [o["created"] for o in history if o["status"] == "paid"]
        next_payment = min(paid_times, default=None)
        flags = follow_up_flags(first_time, next_payment, windows)
        users.append({
            "UserId": user_id,
            "FirstFailedOrderAt": show_time(first_time),
            "NextPaidOrderAt": show_time(next_payment),
            **{"PaidWithin" + str(days) + "d": flags[days] for days in windows},
        })

    summary = []
    for days in windows:
        paid = sum(row["PaidWithin" + str(days) + "d"] for row in users)
        summary.append({
            "Days": days,
            "Users": len(users),
            "UsersWithPaidOrder": paid,
            "Share": paid / len(users) if users else 0,
        })
    write_csv("after_failure_users.csv", [
        "UserId", "FirstFailedOrderAt", "NextPaidOrderAt",
        "PaidWithin1d", "PaidWithin7d", "PaidWithin30d",
    ], users)
    write_csv("after_failure_summary.csv", [
        "Days", "Users", "UsersWithPaidOrder", "Share",
    ], summary)
    return {
        "all_first_failed_users": first_failed_total,
        "excluded_recent_users": first_failed_total - len(users),
        "mixed_first_status_users": mixed_first_statuses,
        "cohort_users": len(users),
        "windows": summary,
    }


def repeat_purchases(by_user, periods, cutoff):
    monthly_ids = {row["id"] for row in periods if int(row["duration_months"]) == 1}
    windows = (30, 45, 90)
    users = []
    monthly_first_total = 0
    mixed_first_periods = 0

    for user_id, history in sorted(by_user.items()):
        paid = [o for o in history if o["status"] == "paid"]
        if not paid:
            continue
        first_time = paid[0]["created"]
        first_periods = {o["period"] for o in paid if o["created"] == first_time}
        if len(first_periods) > 1:
            mixed_first_periods += 1
        if not first_periods or not first_periods.issubset(monthly_ids):
            continue
        monthly_first_total += 1

        # Поздние покупки не входят ни в один из трёх сравниваемых сроков.
        if first_time > cutoff - timedelta(days=90):
            continue
        later = [o["created"] for o in paid if o["created"] > first_time]
        next_payment = min(later, default=None)
        flags = follow_up_flags(first_time, next_payment, windows)
        users.append({
            "UserId": user_id,
            "FirstMonthlyPaidOrderAt": show_time(first_time),
            "NextPaidOrderAt": show_time(next_payment),
            **{"RepeatWithin" + str(days) + "d": flags[days] for days in windows},
        })

    summary = []
    for days in windows:
        repeat = sum(row["RepeatWithin" + str(days) + "d"] for row in users)
        summary.append({
            "Days": days,
            "Users": len(users),
            "UsersWithRepeatOrder": repeat,
            "Share": repeat / len(users) if users else 0,
        })
    write_csv("repeat_purchase_users.csv", [
        "UserId", "FirstMonthlyPaidOrderAt", "NextPaidOrderAt",
        "RepeatWithin30d", "RepeatWithin45d", "RepeatWithin90d",
    ], users)
    write_csv("repeat_purchase_summary.csv", [
        "Days", "Users", "UsersWithRepeatOrder", "Share",
    ], summary)
    return {
        "monthly_period_ids": sorted(monthly_ids),
        "all_monthly_first_buyers": monthly_first_total,
        "excluded_recent_buyers": monthly_first_total - len(users),
        "mixed_first_period_users": mixed_first_periods,
        "cohort_users": len(users),
        "windows": summary,
    }


def failed_order_concentration(by_user):
    failures = {
        user_id: sum(o["status"] == "failed" for o in history)
        for user_id, history in by_user.items()
    }
    ranked = sorted(
        ((user_id, count) for user_id, count in failures.items() if count),
        key=lambda item: (-item[1], item[0]),
    )
    # Округление вверх: берётся хотя бы 10% аккаунтов с неудачными заказами.
    top_n = (len(ranked) + 9) // 10
    total = sum(count for _, count in ranked)
    top_orders = sum(count for _, count in ranked[:top_n])
    rows = [
        {"UserId": user_id, "FailedOrders": count, "Rank": i, "InTop10Percent": int(i <= top_n)}
        for i, (user_id, count) in enumerate(ranked, 1)
    ]
    write_csv("failed_orders_by_user.csv", [
        "UserId", "FailedOrders", "Rank", "InTop10Percent",
    ], rows)

    concentration = []
    for label, accounts, orders in [
        ("top_10_percent", top_n, top_orders),
        ("other_users", len(ranked) - top_n, total - top_orders),
    ]:
        concentration.append({
            "Group": label,
            "Users": accounts,
            "FailedOrders": orders,
            "ShareOfFailedOrders": orders / total if total else 0,
        })
    write_csv("failure_concentration.csv", [
        "Group", "Users", "FailedOrders", "ShareOfFailedOrders",
    ], concentration)

    distribution = []
    for label, lower, upper in [("1", 1, 1), ("2-4", 2, 4), ("5-9", 5, 9), ("10+", 10, None)]:
        counts = [n for _, n in ranked if n >= lower and (upper is None or n <= upper)]
        distribution.append({
            "FailedOrdersPerUser": label,
            "Users": len(counts),
            "FailedOrders": sum(counts),
        })
    write_csv("failure_distribution.csv", [
        "FailedOrdersPerUser", "Users", "FailedOrders",
    ], distribution)
    return {
        "users_with_failed_orders": len(ranked),
        "failed_orders": total,
        "top_users": top_n,
        "top_users_actual_share": top_n / len(ranked) if ranked else 0,
        "top_failed_orders": top_orders,
        "top_failed_order_share": top_orders / total if total else 0,
        "more_than_half_hypothesis_supported": bool(total and top_orders > total / 2),
        "distribution": distribution,
    }


def main():
    RESULTS.mkdir(exist_ok=True)
    check_inputs()
    rows = read_csv(DATA / "orders.csv")
    periods = read_csv(DATA / "product_periods.csv")
    by_user, statuses, first_time, cutoff = collect_orders(rows)
    summary = {
        "source_orders": len(rows),
        "first_order_at": show_time(first_time),
        "last_order_at": show_time(cutoff),
        "ordinary_order_users": len(by_user),
        "ordinary_orders": sum(statuses.values()),
        "ordinary_order_statuses": dict(sorted(statuses.items())),
        "after_failure": after_first_failure(by_user, cutoff),
        "repeat_purchase": repeat_purchases(by_user, periods, cutoff),
        "failure_concentration": failed_order_concentration(by_user),
    }
    (RESULTS / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
