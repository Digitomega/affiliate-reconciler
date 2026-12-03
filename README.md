# Affiliate Conversion Reconciler

Your Shopify store says one thing. Your affiliate network says another.
This tool compares the two and shows **what is wrong and what it costs you**.

Built by [SyncBuilds](https://syncbuilds.com), affiliate and conversion tracking integrations.

## What it finds

| Issue | What it means | Who loses money |
|---|---|---|
| `PAID_ON_REFUND` | Order refunded or cancelled in Shopify, but the network still counts it | You: you pay commission on a refund |
| `MISSING_IN_NETWORK` | An order used an affiliate code, but the network has no conversion | Your affiliates: they stop promoting you |
| `DUPLICATE` | One order counted two or more times | You |
| `AMOUNT_MISMATCH` | Network amount differs from the order (partial refunds, tax or shipping sent by mistake) | You or the affiliate |
| `CURRENCY_MISMATCH` | Network currency differs from the order currency | Unknown until checked |
| `ORPHAN_CONVERSION` | Network conversion with no matching Shopify order (ID format, test orders, or fraud) | You |

## Quick start

Requires Python 3.10+. No packages to install.

```
python reconcile.py samples/shopify_orders.csv samples/network_conversions.csv --codes AFF10,CREATOR5
```

Output on the sample data:

```
Shopify orders: 15   Network conversions: 14

   2  PAID_ON_REFUND      Order refunded/cancelled in Shopify, but the network still counts it  (commission impact 383.84)
   1  MISSING_IN_NETWORK  Affiliate order in Shopify, but no conversion in the network
   1  DUPLICATE           Same order counted more than once in the network  (commission impact 79.92)
   2  AMOUNT_MISMATCH     Network amount differs from the Shopify amount  (commission impact 75.27)
   1  CURRENCY_MISMATCH   Network currency differs from the Shopify currency
   1  ORPHAN_CONVERSION   Network conversion with no matching Shopify order  (commission impact 479.92)

Commission you may be overpaying: 1018.95
```

The full list, row by row, goes to `reconciliation_report.csv`.

## Your own data

1. **Shopify:** Admin → Orders → Export → "All orders" → CSV for Excel, Numbers, or other spreadsheet programs.
2. **Network:** export the conversions or transactions report for the same dates as CSV.
3. If the network's column names differ, copy `samples/mapping.example.json`, change the names, and pass `--map your_mapping.json`.

| Option | Default | Use |
|---|---|---|
| `--basis` | `subtotal` | Shopify amount that the network should get: `subtotal` (after discounts, without tax and shipping) or `total` |
| `--codes` | none | Your affiliate promo codes. Needed to find missing conversions |
| `--lag-days` | `3` | Do not report orders newer than this as missing. Conversions can arrive late |
| `--tolerance` | `0.01` | Allowed amount difference (1%) |
| `--out` | `reconciliation_report.csv` | Report file |

The network order ID can be the order name (`#1001` or `1001`) or the long Shopify order ID. Both match.

## Live mode: read orders from the Shopify API

The API mode also finds missing conversions for **link-based** affiliate orders, not only promo-code orders.

```
python reconcile.py --from-shopify network.csv --params admitad_uid --since 2026-11-01
```

Setup:
1. In the Shopify Dev Dashboard, create an app with the `read_orders` scope and install it on the store.
2. Request **protected customer data** access for the app (Shopify blocks order data without it).
3. Create a `.env` file next to `reconcile.py`:
   ```
   SHOPIFY_STORE=your-store.myshopify.com
   SHOPIFY_CLIENT_ID=...
   SHOPIFY_CLIENT_SECRET=...
   ```

How the tool finds the affiliate click for each order:
1. **Cart attributes** (most reliable): `_click_id` / `_click_param`, or a raw attribute such as `admitad_uid`.
2. **Visit URLs** from Shopify's customer journey (fallback).

Why cart attributes come first: in our tests, Shopify's visit data often lost the click ID.
It recorded the first page of the session (for example `/` or `/password`), not the affiliate link.
If your tracking setup does not save the click ID to the cart, link-based orders can go untracked.
That is a finding in itself.

`--params` limits the check to one network's click parameters, so orders from other networks
are not reported as missing.

## Limits

- In CSV mode, missing conversions are found only for orders that used an affiliate promo code. Use live mode for link-based orders.
- CSV mode subtracts partial refunds 1:1 from the chosen amount. Live mode uses Shopify's current amounts, which already exclude refunds.

## Need help with the fixes?

[Book a tracking audit](https://syncbuilds.com/#packages): I find the cause, fix it, and confirm it with test orders.

## Tests

```
python -m unittest -v
```
