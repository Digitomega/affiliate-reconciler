"""Read Shopify orders through the Admin GraphQL API (client credentials grant).

Settings come from .env (KEY=value): SHOPIFY_STORE, SHOPIFY_CLIENT_ID, SHOPIFY_CLIENT_SECRET.
The app needs the read_orders scope and protected customer data access.
"""
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from urllib.parse import parse_qs, urlparse

API_VERSION = "2026-07"

# Query parameters that affiliate networks put on landing URLs.
CLICK_PARAMS = ("aff_click_id", "awc", "im_ref", "irclickid", "cjevent", "ranSiteID", "clickid", "click_id")

ORDERS_QUERY = """
query($cursor: String, $q: String) {
  orders(first: 100, after: $cursor, query: $q, sortKey: CREATED_AT) {
    pageInfo { hasNextPage endCursor }
    nodes {
      name legacyResourceId createdAt cancelledAt displayFinancialStatus discountCodes
      currentSubtotalPriceSet { shopMoney { amount currencyCode } }
      currentTotalPriceSet { shopMoney { amount } }
      customAttributes { key value }
      customerJourneySummary { firstVisit { landingPage } lastVisit { landingPage } }
    }
  }
}"""


def load_env(path=".env"):
    env = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip().strip('"').strip("'")
    env.update({k: v for k, v in os.environ.items() if k.startswith("SHOPIFY_")})
    return env


def shop_domain(value):
    return value.replace("https://", "").replace("http://", "").strip().strip("/")


def _post(url, data, headers):
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise SystemExit(f"Shopify API error {e.code}: {e.read()[:300].decode(errors='replace')}")


def get_token(shop, client_id, client_secret):
    body = urllib.parse.urlencode({"grant_type": "client_credentials",
                                   "client_id": client_id, "client_secret": client_secret}).encode()
    return _post(f"https://{shop}/admin/oauth/access_token", body,
                 {"Content-Type": "application/x-www-form-urlencoded"})["access_token"]


def find_click(attributes, urls):
    """Return (param, click_id, source). Cart attributes win: visit URLs often lose the query string."""
    attrs = {a["key"]: a["value"] for a in attributes or []}
    if attrs.get("_click_id"):
        return attrs.get("_click_param", ""), attrs["_click_id"], "cart"
    for p in CLICK_PARAMS:  # apps that save the raw parameter as an attribute
        for key in (p, "_" + p):
            if attrs.get(key):
                return p, attrs[key], "cart"
    for url in urls:
        qs = parse_qs(urlparse(url or "").query)
        for p in CLICK_PARAMS:
            if qs.get(p):
                return p, qs[p][0], "visit"
    return "", "", ""


def to_order(node, basis):
    """Map one GraphQL order node to the dict shape reconcile() uses."""
    from reconcile import parse_date  # local import keeps the modules independent

    sub = float(node["currentSubtotalPriceSet"]["shopMoney"]["amount"])
    total = float(node["currentTotalPriceSet"]["shopMoney"]["amount"])
    journey = node.get("customerJourneySummary") or {}
    urls = [(journey.get(k) or {}).get("landingPage") for k in ("firstVisit", "lastVisit")]
    for a in node.get("customAttributes") or []:
        if a["key"] == "_landing_page":
            urls.insert(0, a["value"])
    param, click_id, source = find_click(node.get("customAttributes"), urls)
    status = node["displayFinancialStatus"].lower()
    return {
        "id": node["name"].lstrip("#"),
        "alt_id": str(node["legacyResourceId"]),
        "date": parse_date(node["createdAt"]),
        "currency": node["currentSubtotalPriceSet"]["shopMoney"]["currencyCode"],
        "financial_status": status,
        "cancelled": bool(node.get("cancelledAt")),
        "discount_code": (node.get("discountCodes") or [""])[0].upper(),
        # "current" amounts already exclude refunds, so no refund math is needed here.
        "expected": total if basis == "total" else sub,
        "click_param": param,
        "click_id": click_id,
        "click_source": source,
    }


def fetch_orders(env, basis="subtotal", since=None):
    shop = shop_domain(env["SHOPIFY_STORE"])
    token = get_token(shop, env["SHOPIFY_CLIENT_ID"], env["SHOPIFY_CLIENT_SECRET"])
    url = f"https://{shop}/admin/api/{API_VERSION}/graphql.json"
    headers = {"Content-Type": "application/json", "X-Shopify-Access-Token": token}
    q = f"created_at:>={since}" if since else None
    orders, cursor = {}, None
    while True:
        data = _post(url, json.dumps({"query": ORDERS_QUERY, "variables": {"cursor": cursor, "q": q}}).encode(), headers)
        if data.get("errors"):
            raise SystemExit(f"Shopify API error: {data['errors'][0].get('message')}")
        page = data["data"]["orders"]
        for node in page["nodes"]:
            o = to_order(node, basis)
            orders[o["id"]] = o
        if not page["pageInfo"]["hasNextPage"]:
            return orders
        cursor = page["pageInfo"]["endCursor"]
