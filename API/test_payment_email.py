from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase

from .models import Payment, SubscriptionPlan
from .tasks import send_payment_success_email_task
from .views import record_stripe_checkout_completion


class PaymentSuccessEmailTaskTests(SimpleTestCase):

    @patch("API.tasks.send_project_email")
    def test_email_includes_payment_and_plan_details(self, send_email):
        send_payment_success_email_task.run(
            "subscriber",
            "subscriber@example.com",
            "Starter",
            "10.00",
            "USD",
            "monthly",
        )

        subject, message, recipient = send_email.call_args.args
        self.assertIn("Payment Successful", subject)
        self.assertIn("USD 10.00", message)
        self.assertIn("Starter", message)
        self.assertEqual(recipient, "subscriber@example.com")


class PaymentConfirmationEmailTests(TestCase):

    def setUp(self):
        self.user = User.objects.create_user(
            username="subscriber",
            email="subscriber@example.com",
            password="test-password",
        )
        self.plan = SubscriptionPlan.objects.create(
            name="Starter",
            price="10.00",
            billing_interval="monthly",
            storage_limit_mb=1024,
        )

    def create_checkout_session(self, payment_status):
        return {
            "id": "cs_subscription_test",
            "mode": "subscription",
            "payment_status": payment_status,
            "amount_total": 1000,
            "currency": "usd",
            "subscription": {
                "id": "sub_subscription_test",
                "customer": "cus_subscription_test",
                "status": "active",
                "metadata": {
                    "user_id": str(self.user.pk),
                    "plan_id": str(self.plan.pk),
                },
            },
        }

    @patch("API.views.send_payment_success_email_task.delay")
    def test_paid_subscription_queues_email_once(self, email_task):
        session = self.create_checkout_session("paid")

        record_stripe_checkout_completion(session)
        record_stripe_checkout_completion(session)

        email_task.assert_called_once_with(
            "subscriber",
            "subscriber@example.com",
            "Starter",
            "10.00",
            "USD",
            "monthly",
        )
        payment = Payment.objects.get(stripe_checkout_session_id=session["id"])
        self.assertTrue(payment.confirmation_email_queued)

    @patch("API.views.send_payment_success_email_task.delay")
    def test_unpaid_checkout_does_not_queue_email(self, email_task):
        session = self.create_checkout_session("unpaid")

        subscription, payment = record_stripe_checkout_completion(session)

        self.assertIsNotNone(subscription)
        self.assertIsNone(payment)
        email_task.assert_not_called()
        self.assertFalse(
            Payment.objects.filter(
                stripe_checkout_session_id=session["id"]
            ).exists()
        )

    @patch(
        "API.views.send_payment_success_email_task.delay",
        side_effect=[RuntimeError("Celery is unavailable."), None],
    )
    def test_queue_failure_can_be_retried_on_duplicate_confirmation(self, email_task):
        session = self.create_checkout_session("paid")

        record_stripe_checkout_completion(session)
        payment = Payment.objects.get(stripe_checkout_session_id=session["id"])
        self.assertFalse(payment.confirmation_email_queued)

        record_stripe_checkout_completion(session)

        self.assertEqual(email_task.call_count, 2)
        payment.refresh_from_db()
        self.assertTrue(payment.confirmation_email_queued)
