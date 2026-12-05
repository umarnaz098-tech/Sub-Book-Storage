from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import User
from rest_framework.test import APITestCase

from .models import Payment, Subscription, SubscriptionPlan


class SuperuserAdministrationApiTests(APITestCase):

    def setUp(self):
        self.user = User.objects.create_user(
            username="member",
            email="member@example.com",
            password="test-password",
        )
        self.admin = User.objects.create_superuser(
            username="root",
            email="root@example.com",
            password="test-password",
        )
        self.plan = SubscriptionPlan.objects.create(
            name="Starter",
            price="10.00",
            billing_interval="monthly",
            storage_limit_mb=1024,
            stripe_price_id="price_starter",
        )

    def test_account_management_is_superuser_only(self):
        self.client.force_authenticate(user=self.user)
        self.assertEqual(self.client.get("/api/auth/accounts/").status_code, 403)

        self.client.force_authenticate(user=self.admin)
        response = self.client.get("/api/auth/accounts/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 2)
        self.assertIn("is_active", response.data[0])

    def test_superuser_can_disable_another_account(self):
        self.client.force_authenticate(user=self.admin)

        response = self.client.patch(
            f"/api/auth/accounts/{self.user.pk}/",
            {"is_active": False},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_active)

    def test_last_active_superuser_cannot_be_disabled_or_deleted(self):
        self.client.force_authenticate(user=self.admin)

        disable_response = self.client.patch(
            f"/api/auth/accounts/{self.admin.pk}/",
            {"is_active": False},
            format="json",
        )
        delete_response = self.client.delete(
            f"/api/auth/accounts/{self.admin.pk}/"
        )

        self.assertEqual(disable_response.status_code, 400)
        self.assertEqual(delete_response.status_code, 400)
        self.assertTrue(User.objects.filter(pk=self.admin.pk).exists())

    def test_last_active_superuser_cannot_delete_self(self):
        self.client.force_authenticate(user=self.admin)

        response = self.client.delete("/api/auth/delete_account/")

        self.assertEqual(response.status_code, 400)
        self.assertTrue(User.objects.filter(pk=self.admin.pk).exists())

    def test_superuser_can_delete_self_when_another_active_superuser_exists(self):
        other_admin = User.objects.create_superuser(
            username="backup-root",
            email="backup-root@example.com",
            password="test-password",
        )
        self.client.force_authenticate(user=self.admin)

        response = self.client.delete("/api/auth/delete_account/")

        self.assertEqual(response.status_code, 204)
        self.assertFalse(User.objects.filter(pk=self.admin.pk).exists())
        self.assertTrue(User.objects.filter(pk=other_admin.pk).exists())

    def test_superuser_can_delete_another_account(self):
        self.client.force_authenticate(user=self.admin)

        response = self.client.delete(
            f"/api/auth/accounts/{self.user.pk}/"
        )

        self.assertEqual(response.status_code, 204)
        self.assertFalse(User.objects.filter(pk=self.user.pk).exists())

    def test_admin_plan_list_includes_inactive_plans(self):
        inactive_plan = SubscriptionPlan.objects.create(
            name="Legacy",
            price="20.00",
            billing_interval="yearly",
            storage_limit_mb=2048,
            is_active=False,
        )

        self.client.force_authenticate(user=self.admin)
        admin_response = self.client.get("/api/plans/")
        self.client.force_authenticate(user=self.user)
        user_response = self.client.get("/api/plans/")

        self.assertEqual(admin_response.status_code, 200)
        self.assertEqual(
            {plan["id"] for plan in admin_response.data},
            {self.plan.pk, inactive_plan.pk},
        )
        self.assertEqual(
            [plan["id"] for plan in user_response.data],
            [self.plan.pk],
        )

    @patch("API.views.stripe.Product.create", return_value=SimpleNamespace(id="prod_new"))
    @patch("API.views.stripe.Price.create", return_value=SimpleNamespace(id="price_new"))
    def test_superuser_can_create_plan_with_stripe_price(
        self,
        price_create,
        product_create,
    ):
        self.client.force_authenticate(user=self.admin)

        response = self.client.post(
            "/api/plans/",
            {
                "name": "Pro",
                "price": "25.00",
                "billing_interval": "yearly",
                "storage_limit_mb": 8192,
                "is_active": True,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["name"], "Pro")
        self.assertEqual(
            SubscriptionPlan.objects.get(pk=response.data["id"]).stripe_price_id,
            "price_new",
        )
        product_create.assert_called_once()
        price_create.assert_called_once_with(
            product="prod_new",
            unit_amount=2500,
            currency="usd",
            recurring={"interval": "year"},
        )

    @patch(
        "API.views.stripe.Price.retrieve",
        return_value={"product": "prod_starter"},
    )
    @patch("API.views.stripe.Price.create", return_value=SimpleNamespace(id="price_replacement"))
    @patch("API.views.stripe.Price.modify")
    def test_plan_price_edit_replaces_and_deactivates_old_stripe_price(
        self,
        price_modify,
        price_create,
        price_retrieve,
    ):
        self.client.force_authenticate(user=self.admin)

        response = self.client.patch(
            f"/api/plans/{self.plan.pk}/",
            {"price": "15.00"},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.plan.refresh_from_db()
        self.assertEqual(self.plan.price, 15)
        self.assertEqual(self.plan.stripe_price_id, "price_replacement")
        price_create.assert_called_once_with(
            product="prod_starter",
            unit_amount=1500,
            currency="usd",
            recurring={"interval": "month"},
        )
        price_modify.assert_called_once_with("price_starter", active=False)

    def test_plan_with_subscription_history_cannot_be_deleted(self):
        Subscription.objects.create(user=self.user, plan=self.plan)
        self.client.force_authenticate(user=self.admin)

        response = self.client.delete(f"/api/plans/{self.plan.pk}/")

        self.assertEqual(response.status_code, 409)

    def test_subscription_admin_list_is_superuser_only(self):
        Subscription.objects.create(user=self.user, plan=self.plan)

        self.client.force_authenticate(user=self.user)
        member_response = self.client.get("/api/subscriptions/admin_list/")
        self.client.force_authenticate(user=self.admin)
        admin_response = self.client.get("/api/subscriptions/admin_list/")

        self.assertEqual(member_response.status_code, 403)
        self.assertEqual(admin_response.status_code, 200)
        self.assertEqual(len(admin_response.data), 1)
        self.assertEqual(admin_response.data[0]["user"], self.user.username)

    def test_superuser_sees_all_payments_but_regular_user_only_sees_their_own(self):
        Payment.objects.create(
            user=self.user,
            amount="14.99",
            status=Payment.Status.SUCCESS,
        )
        Payment.objects.create(
            user=self.admin,
            amount="5.00",
            status=Payment.Status.SUCCESS,
        )

        self.client.force_authenticate(user=self.user)
        member_response = self.client.get("/api/payments/")
        self.client.force_authenticate(user=self.admin)
        admin_response = self.client.get("/api/payments/")

        self.assertEqual(member_response.status_code, 200)
        self.assertEqual(admin_response.status_code, 200)
        self.assertEqual(
            [payment["user"] for payment in member_response.data],
            [self.user.username],
        )
        self.assertEqual(
            {payment["user"] for payment in admin_response.data},
            {self.user.username, self.admin.username},
        )
