import os
import tempfile
import unittest

import reconcile as r

HERE = os.path.dirname(os.path.abspath(__file__))
SAMPLES = os.path.join(HERE, "samples")


class ParseMoney(unittest.TestCase):
    def test_formats(self):
        self.assertEqual(r.parse_money("1,234.50"), 1234.5)
        self.assertEqual(r.parse_money("1.234,50"), 1234.5)
        self.assertEqual(r.parse_money("₹ 1 234"), 1234.0)
        self.assertEqual(r.parse_money("12,5"), 12.5)
        self.assertEqual(r.parse_money("1,234"), 1234.0)
        self.assertEqual(r.parse_money(""), 0.0)


class Samples(unittest.TestCase):
    def setUp(self):
        self.orders = r.load_shopify(os.path.join(SAMPLES, "shopify_orders.csv"), "subtotal")
        conv = r.load_network(os.path.join(SAMPLES, "network_conversions.csv"), r.DEFAULT_MAP)
        self.issues = r.reconcile(self.orders, conv, ["AFF10", "CREATOR5"], lag_days=3)
        self.found = {(i["issue"], i["order_id"]) for i in self.issues}

    def test_multi_line_order_read_once(self):
        self.assertEqual(len(self.orders), 15)
        self.assertEqual(self.orders["1011"]["expected"], 3200.0)

    def test_expected_issues(self):
        expected = {
            ("PAID_ON_REFUND", "1003"),      # refunded, still approved
            ("PAID_ON_REFUND", "1004"),      # cancelled, still pending
            ("AMOUNT_MISMATCH", "1005"),     # partial refund not applied
            ("MISSING_IN_NETWORK", "1006"),  # affiliate code, no conversion
            ("DUPLICATE", "1007"),           # counted twice
            ("AMOUNT_MISMATCH", "1008"),     # network got total, not subtotal
            ("CURRENCY_MISMATCH", "1009"),
            ("ORPHAN_CONVERSION", "1099"),
        }
        self.assertEqual(self.found, expected)

    def test_quiet_cases(self):
        ids = {oid for _, oid in self.found}
        self.assertNotIn("1012", ids)  # too new for the lag window
        self.assertNotIn("1013", ids)  # matched by long Shopify Id
        self.assertNotIn("1010", ids)  # declined conversion: nothing to fix
        self.assertNotIn("1014", ids)  # no affiliate code: not expected in network

    def test_cli_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "report.csv")
            r.main([os.path.join(SAMPLES, "shopify_orders.csv"),
                    os.path.join(SAMPLES, "network_conversions.csv"),
                    "--codes", "AFF10,CREATOR5", "--out", out])
            self.assertTrue(os.path.getsize(out) > 0)

class ClickDetection(unittest.TestCase):
    def test_cart_attribute_wins(self):
        import shopify_api as s
        attrs = [{"key": "_click_param", "value": "awc"}, {"key": "_click_id", "value": "abc"}]
        self.assertEqual(s.find_click(attrs, ["https://x.com/?aff_click_id=zzz"]), ("awc", "abc", "cart"))

    def test_visit_url_fallback(self):
        import shopify_api as s
        self.assertEqual(s.find_click([], ["https://x.com/", "https://x.com/p?im_ref=r1&utm=a"]), ("im_ref", "r1", "visit"))
        self.assertEqual(s.find_click([], ["https://x.com/password", None]), ("", "", ""))

    def test_missing_by_click_and_network_filter(self):
        base = {"alt_id": "", "date": None, "currency": "INR", "financial_status": "paid",
                "cancelled": False, "discount_code": "", "expected": 100.0}
        orders = {
            "1": dict(base, id="1", click_param="aff_click_id", click_id="a1", click_source="cart"),
            "2": dict(base, id="2", click_param="awc", click_id="w1", click_source="cart"),
        }
        conv = [{"id": "999", "date": None, "amount": 1.0, "currency": "INR", "status": "declined",
                 "raw_status": "declined", "commission": 0.0}]
        found = {i["order_id"] for i in r.reconcile(orders, conv, click_params=["aff_click_id"])
                 if i["issue"] == "MISSING_IN_NETWORK"}
        self.assertEqual(found, {"1"})  # the awc order belongs to another network


if __name__ == "__main__":
    unittest.main()
