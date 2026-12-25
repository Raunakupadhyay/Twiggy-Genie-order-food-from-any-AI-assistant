import tempfile, unittest, os
from unittest.mock import patch

temp = tempfile.TemporaryDirectory()
os.environ["DB"] = temp.name + "/test.db"
import app as a


class Rules(unittest.TestCase):
    def setUp(self):
        a.auth.set(a.token(a.Profile(budget=5000))["token"])

    def test_blocked(self):
        for reason in ["peanut", "closed", "nonveg", "jain", "budget"]:
            d = a.D["D0001"]
            with patch.dict(d), patch.dict(a.R["R001"]):
                p = a.Profile(budget=5000)
                if reason == "peanut":
                    d["allergens"] = ["peanut"]
                    p.allergens = ["peanuts"]
                if reason == "closed":
                    a.R["R001"]["is_open"] = False
                if reason == "nonveg":
                    d["veg_type"] = "nonveg"
                if reason == "jain":
                    p.diet = "jain"
                if reason == "budget":
                    p.budget = 100
                a.edit(p)
                self.assertFalse(a.add_to_cart("D0001").ok, reason)
                self.assertEqual(a.view_cart().total, 0)

    def test_expiry_and_closure(self):
        a.add_to_cart("D0001")
        v = a.preview_order()
        with patch("app.time.time", return_value=v.expires_at + 1):
            self.assertFalse(a.place_order(v.confirmation_id).ok)
        with patch.dict(a.R["R001"], is_open=False):
            self.assertFalse(a.place_order(v.confirmation_id).ok)

    def test_lifecycle(self):
        a.add_to_cart("D0001")
        out = a.place_order(a.preview_order().confirmation_id)
        with a.state() as s:
            start = s["orders"][0]["start"]
        for n, label in enumerate(
            ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
        ):
            with patch("app.time.time", return_value=start + n * 15):
                self.assertEqual(a.track_order(out.order_id).status, label)
        self.assertTrue(all("description" not in r for r in a.R.values()))

    def test_login(self):
        u = a.Signup(
            email="sample@example.org", password="test123456", profile=a.Profile()
        )
        a.auth.set(a.signup(u)["token"])
        a.add_to_cart("D0001")
        a.auth.set(a.login(u)["token"])
        self.assertEqual(a.view_cart().total, 343)

    def test_aliases_and_budget_parsing(self):
        self.assertEqual(a.normalize("peanuts"), "peanut")
        self.assertEqual(a.normalize("tree nuts"), "tree_nut")
        self.assertEqual(a.normalize("groundnuts"), "peanut")

        _, _, limit = a.parse("order something under ₹300")
        self.assertEqual(limit, 300)

        result = a.search_restaurants(exclude_allergens=["peanuts"])
        self.assertFalse(any("peanut" in d["allergens"] for d in result.dishes))
