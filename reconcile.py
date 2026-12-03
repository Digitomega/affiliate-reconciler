"""Affiliate Conversion Reconciler.

Compares Shopify orders with an affiliate network's conversion export and
reports missing, orphan, duplicate, wrong-amount and wrong-status conversions,
with the money impact of each problem.

Usage:
    python reconcile.py SHOPIFY_ORDERS.csv NETWORK.csv [options]
    python reconcile.py --from-shopify NETWORK.csv [options]
"""
import argparse
import csv
import json
import re
import sys
from collections import defaultdict
from datetime import datetime, timedelta

# Network status words -> one of: approved, pending, declined.
STATUS_WORDS = {
    "approved": {"approved", "confirmed", "paid", "locked", "approved_but_stalled", "accepted"},
    "pending": {"pending", "open", "hold", "on_hold", "new", "processing"},
    "declined": {"declined", "rejected", "reversed", "cancelled", "canceled", "deleted", "void"},
}

# Default network CSV column names. Override with --map mapping.json.
DEFAULT_MAP = {
    "order_id": "order_id",
    "date": "date",
    "amount": "amount",
    "currency": "currency",
    "status": "status",
    "commission": "commission",  # optional column
}

ISSUE_ORDER = [
    "PAID_ON_REFUND",
    "MISSING_IN_NETWORK",
    "DUPLICATE",
    "AMOUNT_MISMATCH",
    "CURRENCY_MISMATCH",
    "ORPHAN_CONVERSION",
]

ISSUE_TEXT = {
    "PAID_ON_REFUND": "Order refunded/cancelled in Shopify, but the network still counts it",
    "MISSING_IN_NETWORK": "Affiliate order in Shopify, but no conversion in the network",
    "DUPLICATE": "Same order counted more than once in the network",
    "AMOUNT_MISMATCH": "Network amount differs from the Shopify amount",
    "CURRENCY_MISMATCH": "Network currency differs from the Shopify currency",
    "ORPHAN_CONVERSION": "Network conversion with no matching Shopify order",
}


def parse_money(text):
    """Parse '1,234.50', '1.234,50', '₹1 234', '' -> float (0.0 for empty)."""
    s = re.sub(r"[^\d.,\-]", "", str(text or ""))
    if not s or s in "-.,":
        return 0.0
    if "," in s and "." in s:
        # The separator that comes last is the decimal separator.
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        head, _, tail = s.rpartition(",")
        s = head.replace(",", "") + ("." if len(tail) != 3 else "") + tail
    return float(s)


def parse_date(text):
    s = str(text or "").strip()
    if not s:
        return None
    s = re.sub(r"\s*[+-]\d{4}$|Z$", "", s)  # drop timezone; day-level precision is enough
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
                "%d.%m.%Y %H:%M:%S", "%d.%m.%Y", "%d/%m/%Y %H:%M", "%d/%m/%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(s[:19] if "T" in s else s, fmt)
        except ValueError:
            pass
    return None


def norm_id(value):
    return str(value or "").strip().lstrip("#").strip()


def norm_status(value):
    word = str(value or "").strip().lower().replace(" ", "_")
    for status, words in STATUS_WORDS.items():
        if word in words:
            return status
    return "pending"  # unknown words are treated as pending, never as declined


def read_csv(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        sample = f.read(4096)
        f.seek(0)
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        return list(csv.DictReader(f, dialect=dialect))


def load_shopify(path, basis):
    """Shopify orders export: one row per line item; order fields are on the first row."""
    orders = {}
    for row in read_csv(path):
        name = norm_id(row.get("Name"))
        if not name or name in orders:
            continue
        gross = parse_money(row.get("Total" if basis == "total" else "Subtotal"))
        refunded = parse_money(row.get("Refunded Amount"))
        orders[name] = {
            "id": name,
            "alt_id": norm_id(row.get("Id")),
            "date": parse_date(row.get("Created at")),
            "currency": (row.get("Currency") or "").strip().upper(),
            "financial_status": (row.get("Financial Status") or "").strip().lower(),
            "cancelled": bool((row.get("Cancelled at") or "").strip()),
            "discount_code": (row.get("Discount Code") or "").strip().upper(),
            # shortcut: refunds are subtracted from the chosen basis 1:1, which
            # over-counts when a refund includes shipping/tax on a subtotal basis.
            "expected": max(gross - refunded, 0.0),
        }
    return orders


def load_network(path, mapping):
    rows = []
    for row in read_csv(path):
        rows.append({
            "id": norm_id(row.get(mapping["order_id"])),
            "date": parse_date(row.get(mapping["date"])),
            "amount": parse_money(row.get(mapping["amount"])),
            "currency": (row.get(mapping["currency"]) or "").strip().upper(),
            "status": norm_status(row.get(mapping["status"])),
            "raw_status": (row.get(mapping["status"]) or "").strip(),
            "commission": parse_money(row.get(mapping.get("commission") or "", "")),
        })
    return rows


def is_dead(order):
    return order["cancelled"] or order["financial_status"] in {"refunded", "voided"} or order["expected"] == 0


def reconcile(orders, conversions, affiliate_codes=(), lag_days=3, tolerance=0.01, click_params=()):
    """Return a list of issue dicts. Pure function: easy to test and to reuse for API input."""
    issues = []
    by_alt = {o["alt_id"]: o for o in orders.values() if o["alt_id"]}
    matched = defaultdict(list)

    for c in conversions:
        order = orders.get(c["id"]) or by_alt.get(c["id"])
        if order:
            matched[order["id"]].append(c)
        elif c["status"] != "declined":
            issues.append(issue("ORPHAN_CONVERSION", c["id"], None, c, impact=c["commission"],
                                note="Check order ID format, test orders, or possible fraud"))

    for oid, convs in matched.items():
        order = orders[oid]
        live = [c for c in convs if c["status"] != "declined"]
        if len(live) > 1:
            extra = sum(c["commission"] for c in live[1:])
            issues.append(issue("DUPLICATE", oid, order, live[1], impact=extra,
                                note=f"{len(live)} live conversions for one order"))
        if not live:
            continue
        c = live[0]
        if is_dead(order):
            issues.append(issue("PAID_ON_REFUND", oid, order, c, impact=c["commission"],
                                note="Ask the network to decline this conversion"))
            continue
        if c["currency"] and order["currency"] and c["currency"] != order["currency"]:
            issues.append(issue("CURRENCY_MISMATCH", oid, order, c, impact=0.0,
                                note="Amounts not compared; check currency conversion"))
            continue
        diff = c["amount"] - order["expected"]
        if abs(diff) > max(tolerance * order["expected"], 0.5):
            rate = c["commission"] / c["amount"] if c["amount"] else 0.0
            issues.append(issue("AMOUNT_MISMATCH", oid, order, c, impact=round(diff * rate, 2),
                                note=f"Network is {'over' if diff > 0 else 'under'} by {abs(diff):.2f}"))

    codes = {x.strip().upper() for x in affiliate_codes if x.strip()}
    params = {x.strip() for x in click_params if x.strip()}
    last = max((c["date"] for c in conversions if c["date"]), default=None)
    cutoff = last - timedelta(days=lag_days) if last else None
    for oid, order in orders.items():
        if oid in matched or is_dead(order):
            continue
        if order.get("click_id") and (not params or order.get("click_param") in params):
            why = f"Affiliate click {order['click_param']}={order['click_id']} (from {order['click_source']})"
        elif order["discount_code"] and order["discount_code"] in codes:
            why = f"Used affiliate code {order['discount_code']}"
        else:
            continue
        if cutoff and order["date"] and order["date"] > cutoff:
            continue  # too new: the conversion may still arrive
        issues.append(issue("MISSING_IN_NETWORK", oid, order, None, impact=0.0, note=why))

    issues.sort(key=lambda i: (ISSUE_ORDER.index(i["issue"]), i["order_id"]))
    return issues


def issue(kind, oid, order, conv, impact, note=""):
    return {
        "issue": kind,
        "order_id": oid,
        "shopify_status": ("cancelled" if order and order["cancelled"] else order["financial_status"]) if order else "",
        "shopify_amount": round(order["expected"], 2) if order else "",
        "network_status": conv["raw_status"] if conv else "",
        "network_amount": round(conv["amount"], 2) if conv else "",
        "commission_impact": round(impact, 2),
        "note": note,
    }


def summary(issues, orders, conversions):
    lines = [f"Shopify orders: {len(orders)}   Network conversions: {len(conversions)}", ""]
    counts = defaultdict(int)
    money = defaultdict(float)
    for i in issues:
        counts[i["issue"]] += 1
        money[i["issue"]] += i["commission_impact"]
    if not issues:
        return "\n".join(lines + ["No problems found."])
    for kind in ISSUE_ORDER:
        if counts[kind]:
            lines.append(f"{counts[kind]:>4}  {kind:<19} {ISSUE_TEXT[kind]}"
                         + (f"  (commission impact {money[kind]:.2f})" if money[kind] else ""))
    overpaid = sum(i["commission_impact"] for i in issues if i["commission_impact"] > 0)
    lines += ["", f"Commission you may be overpaying: {overpaid:.2f}"]
    if counts["MISSING_IN_NETWORK"]:
        lines.append("Missing conversions mean affiliates are not paid -> they stop promoting you.")
    return "\n".join(lines)


def main(argv=None):
    p = argparse.ArgumentParser(description="Reconcile Shopify orders with affiliate network conversions.")
    p.add_argument("files", nargs="+", metavar="FILE",
                   help="SHOPIFY_ORDERS.csv NETWORK.csv, or only NETWORK.csv with --from-shopify")
    p.add_argument("--from-shopify", action="store_true",
                   help="Read orders from the Shopify Admin API (settings in .env) instead of a CSV")
    p.add_argument("--since", help="With --from-shopify: only orders created on or after this date (YYYY-MM-DD)")
    p.add_argument("--params", default="",
                   help="Click parameters of this network, e.g. admitad_uid. Orders with other networks' clicks are ignored")
    p.add_argument("--map", help="JSON file that maps network CSV columns (see samples/mapping.example.json)")
    p.add_argument("--basis", choices=["total", "subtotal"], default="subtotal",
                   help="Shopify amount the network should receive (default: subtotal)")
    p.add_argument("--codes", default="", help="Comma-separated affiliate promo codes, to find missing conversions")
    p.add_argument("--lag-days", type=int, default=3, help="Ignore missing conversions newer than this (default 3)")
    p.add_argument("--tolerance", type=float, default=0.01, help="Allowed amount difference, as a fraction (default 0.01)")
    p.add_argument("--out", default="reconciliation_report.csv")
    a = p.parse_args(argv)

    mapping = dict(DEFAULT_MAP)
    if a.map:
        with open(a.map, encoding="utf-8") as f:
            mapping.update(json.load(f))

    if a.from_shopify:
        if len(a.files) != 1:
            p.error("with --from-shopify, give only the network CSV")
        import shopify_api
        orders = shopify_api.fetch_orders(shopify_api.load_env(), a.basis, a.since)
        network_csv = a.files[0]
    else:
        if len(a.files) != 2:
            p.error("give SHOPIFY_ORDERS.csv and NETWORK.csv")
        orders = load_shopify(a.files[0], a.basis)
        network_csv = a.files[1]
    conversions = load_network(network_csv, mapping)
    if not orders or not conversions:
        sys.exit("No rows read. Check the files and the --map column names.")
    if not any(c["id"] for c in conversions):
        sys.exit(f"Network column '{mapping['order_id']}' not found. Use --map to set the column names.")

    issues = reconcile(orders, conversions, a.codes.split(","), a.lag_days, a.tolerance, a.params.split(","))
    with open(a.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(issue("X", "", None, None, 0).keys()))
        w.writeheader()
        w.writerows(issues)
    print(summary(issues, orders, conversions))
    print(f"\nFull report: {a.out}")


if __name__ == "__main__":
    main()
