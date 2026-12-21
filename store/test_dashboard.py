from io import BytesIO
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from PIL import Image

from .models import Category, Order, Product, ProductVariant, SiteSettings


class DashboardTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client(enforce_csrf_checks=True)
        self.staff = get_user_model().objects.create_user("manager", is_staff=True, password="testing")
        self.category = Category.objects.create(name="Coats", slug="coats")
        self.product = Product.objects.create(name="Atlas", slug="atlas", category=self.category, price=8900)
        self.option = ProductVariant.objects.create(product=self.product, size="M", sku="A1",
                                                    color_name="Olive", color_hex="#344438", stock=8)
        self.order = Order.objects.create(full_name="Test", request_key=uuid4(), fingerprint="test",
                                          subtotal=8900, delivery_fee=600, total=9500, phone="0550000000")

    def call(self, path, method="get", body=None):
        return getattr(self.client, method)("/api/dashboard/" + path + "/", data=body,
                                             content_type="application/json")

    def grant(self, *names):
        self.staff.user_permissions.add(*Permission.objects.filter(content_type__app_label="store",
                                                                   codename__in=names))
        self.client.force_login(self.staff)
        self.client.defaults["HTTP_X_CSRFTOKEN"] = self.call("session").json()["token"]

    def test_authentication_and_csrf(self):
        for path in ("orders", "stock", "overview", "products", "settings"):
            self.assertEqual(self.call(path).status_code, 403)
        credentials = {"username": "manager", "password": "testing"}
        token = self.call("session").json()["token"]
        self.assertEqual(self.call("session", "post", credentials).status_code, 403)
        self.client.defaults["HTTP_X_CSRFTOKEN"] = token
        session = self.call("session", "post", credentials).json()
        self.assertEqual(session["username"], "manager")
        self.assertEqual(self.call("orders").status_code, 403)
        self.assertEqual(self.call("overview").json(), {})
        self.assertEqual(self.call("session", "delete").status_code, 403)
        self.client.defaults["HTTP_X_CSRFTOKEN"] = session["token"]
        self.assertEqual(self.call("session", "delete").status_code, 200)
        self.assertEqual(self.call("overview").status_code, 403)

    def test_stock_permissions_and_conflicts(self):
        path = f"stock/{self.option.pk}"
        self.grant("view_productvariant")
        self.assertEqual(self.call("stock").json()["count"], 1)
        self.assertEqual(self.call(path, "patch", {}).status_code, 403)
        self.grant("change_productvariant")
        self.assertEqual(self.call(path, "patch", {"stock": -1, "previous_stock": 8}).status_code, 400)
        self.assertEqual(self.call(path, "patch", {"stock": 3, "previous_stock": 8}).status_code, 204)
        self.assertEqual(self.call(path, "patch", {"stock": 6, "previous_stock": 8}).status_code, 409)
        self.assertEqual(self.call("overview").json()["inventory"], {"units": 3, "low": 1})

    def test_orders_and_export(self):
        self.grant("change_order")
        body = {"status": "delivered", "previous_status": "new", "internal_notes": "Done",
                "previous_notes": "", "total": 0}
        path = f"orders/{self.order.pk}"
        self.assertEqual(self.call(path, "patch", body).status_code, 204)
        self.assertEqual(self.call(path, "patch", body).status_code, 409)
        result = self.call("orders", body={"status": "delivered", "search": self.order.reference})
        self.assertIn("no-store", result.headers["Cache-Control"])
        row = result.json()["results"][0]
        self.assertEqual(row["total"], "9500.00")
        self.assertEqual(row["internal_notes"], "Done")
        self.assertNotIn("request_key", row)
        self.assertIn(self.order.reference, self.call("orders", body={"export": "csv"}).content.decode())
        self.assertEqual(self.call("overview").json()["orders"]["delivered"], 8900)
        self.assertEqual(self.call("settings").status_code, 403)

    def test_promo_counts_and_filtered_export(self):
        from .models import Promotion
        self.grant("view_promotion", "view_order")
        promo = Promotion.objects.create(code="TEST", influencer="Test", percent=10, active=False)
        other = Promotion.objects.create(code="OTHER", influencer="Other", percent=20)
        for status in ("new", "delivered", "cancelled", "returned"):
            Order.objects.create(promotion=promo, promo_code=promo.code, request_key=uuid4(),
                                 status=status, subtotal=100, discount=10, delivery_fee=0, total=90)
        rows = {r["id"]: r for r in self.call("promotions").json()["results"]}
        self.assertEqual(rows[other.pk]["uses"], 0)
        self.assertEqual([rows[promo.pk][k] for k in ("uses", "delivered", "cancelled", "returned")],
                         [4, 1, 1, 1])
        filters = {"promotion_id": promo.pk, "status": "new"}
        orders = self.call("orders", body=filters).json()
        self.assertEqual(orders["count"], 1)
        csv = self.call("orders", body={**filters, "export": "csv"}).content.decode()
        self.assertIn(orders["results"][0]["reference"], csv)
        self.assertNotIn(self.order.reference, csv)

    def test_promotions(self):
        data = {"influencer": "Test", "code": "test10", "percent": 10}
        self.grant("view_promotion")
        self.assertEqual(self.call("promotions", "post", data).status_code, 403)
        self.grant("add_promotion", "change_promotion")
        self.assertEqual(self.call("promotions", "post", data).status_code, 201)
        self.assertEqual(self.call("promotions", "post", data).status_code, 400)
        row = self.call("promotions").json()["results"][0]
        self.assertEqual(row["code"], "TEST10")
        path = f"promotions/{row['id']}"
        self.assertEqual(self.call(path, "patch", {"percent":101}).status_code, 400)
        self.assertEqual(self.call(path, "patch", {"active":False}).status_code, 204)

    def test_catalog_and_settings(self):
        self.grant("change_product", "add_productvariant", "change_sitesettings", "add_sitesettings")
        path = f"products/{self.product.pk}"
        self.assertEqual(self.call(path, "patch", {"old_price": 30}).status_code, 400)
        self.assertEqual(self.call(path, "patch", {"is_active": False}).status_code, 200)
        self.assertEqual(self.client.get("/api/products/atlas/").status_code, 404)
        data = {"product": self.product.pk, "size": "L", "color_name": "Olive",
                "color_hex": "#344438", "sku": "A2", "stock": 5}
        self.assertEqual(self.call("variants", "post", data).status_code, 201)
        self.assertEqual(self.call("variants", "post", data).status_code, 400)
        self.assertEqual(self.call("settings", "patch", {"announcement": "New"}).status_code, 200)
        self.assertEqual(SiteSettings.current().announcement, "New")

    @override_settings(STORAGES={"default": {"BACKEND": "django.core.files.storage.InMemoryStorage"}})
    def test_create_draft_and_upload_image(self):
        self.grant("add_product", "view_product", "add_category")
        category = {"name": "Summer", "slug": "summer"}
        self.assertEqual(self.call("categories", "post", category).status_code, 201)
        data = {"name": "Linen", "slug": "linen", "category": Category.objects.get(**category).pk,
                "price": "4000", "description": "Summer", "material": "Linen",
                "care_instructions": "Wash", "size_guide": "M", "is_active": False}
        result = self.call("products", "post", data)
        self.assertEqual(result.status_code, 201)
        product = Product.objects.get(pk=result.json()["id"])
        self.assertFalse(product.is_active)
        url = f"/api/dashboard/products/{product.pk}/images/"
        self.assertEqual(self.client.post(url, {}).status_code, 403)
        self.grant("add_productimage")
        bad = SimpleUploadedFile("bad.png", b"invalid", "image/png")
        self.assertEqual(self.client.post(url, {"image": bad}).status_code, 400)
        img = BytesIO()
        Image.new("RGB", (8, 8)).save(img, format="PNG")
        photo = SimpleUploadedFile("linen.png", img.getvalue(), "image/png")
        self.assertEqual(self.client.post(url, {"image": photo, "display_order": "0"}).status_code, 201)
        self.assertTrue(product.images.get().image.name.endswith(".webp"))
        self.assertEqual(len(self.call("products").json()["results"][0]["images"]), 1)
