from unittest.mock import patch

from django.test import SimpleTestCase
from drf_spectacular.generators import SchemaGenerator

from .tasks import send_project_email
from .views import send_notification_email


class SendNotificationEmailTests(SimpleTestCase):

    @patch("API.views.send_email_task.delay")
    def test_queues_email_and_returns_success(self, delay_mock):
        queued = send_notification_email(
            "user@example.com",
            "Test subject",
            "Test message",
        )

        self.assertTrue(queued)
        delay_mock.assert_called_once_with(
            "Test subject",
            "Test message",
            "user@example.com",
        )

    @patch(
        "API.views.send_email_task.delay",
        side_effect=RuntimeError("Redis is unavailable."),
    )
    def test_returns_failure_when_email_cannot_be_queued(self, delay_mock):
        queued = send_notification_email(
            "user@example.com",
            "Test subject",
            "Test message",
        )

        self.assertFalse(queued)
        delay_mock.assert_called_once()

    @patch("API.tasks.send_mail", return_value=0)
    def test_raises_error_when_email_backend_sends_nothing(self, send_mail_mock):
        with self.assertRaises(RuntimeError):
            send_project_email(
                "Test subject",
                "Test message",
                "user@example.com",
            )

        send_mail_mock.assert_called_once()


class StoredFileSchemaTests(SimpleTestCase):

    def test_create_endpoint_uses_file_upload_field(self):
        schema = SchemaGenerator().get_schema(
            request=None,
            public=True,
        )
        request_schema = schema["paths"]["/api/files/"]["post"][
            "requestBody"
        ]["content"]["multipart/form-data"]["schema"]
        component_name = request_schema["$ref"].rsplit("/", 1)[-1]
        file_field = schema["components"]["schemas"][component_name][
            "properties"
        ]["file"]

        self.assertEqual(file_field["type"], "string")
        self.assertEqual(file_field["format"], "binary")
