from django.contrib.auth.models import User
from rest_framework.test import APITestCase


class CurrentUserApiTests(APITestCase):

    def test_current_user_includes_superuser_role(self):
        user = User.objects.create_superuser(
            username="root",
            email="root@example.com",
            password="test-password",
        )
        self.client.force_authenticate(user=user)

        response = self.client.get("/api/auth/me/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["user"]["id"], user.pk)
        self.assertTrue(response.data["is_superuser"])

    def test_current_user_requires_authentication(self):
        response = self.client.get("/api/auth/me/")

        self.assertEqual(response.status_code, 401)
