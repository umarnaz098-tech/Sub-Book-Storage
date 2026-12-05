import io
import os
import tempfile

from django.contrib.auth.models import User
from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image
from rest_framework.test import APIClient

from .models import Profile


class ProfilePictureStorageTests(TestCase):

    def test_debug_profile_picture_upload_uses_local_media_storage(self):
        image_buffer = io.BytesIO()
        Image.new("RGB", (1, 1), color="blue").save(image_buffer, format="PNG")
        image = SimpleUploadedFile(
            "avatar.png",
            image_buffer.getvalue(),
            content_type="image/png",
        )
        user = User.objects.create_user(
            username="profile-owner",
            password="test-password",
        )
        client = APIClient()
        client.force_authenticate(user=user)

        with tempfile.TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                response = client.patch(
                    "/api/profiles/me/",
                    {"profile_picture": image},
                    format="multipart",
                )

                self.assertEqual(response.status_code, 200, response.data)
                profile = Profile.objects.get(user=user)
                self.assertIsInstance(
                    Profile._meta.get_field("profile_picture").storage,
                    FileSystemStorage,
                )
                self.assertTrue(
                    os.path.isfile(
                        os.path.join(media_root, profile.profile_picture.name)
                    )
                )
                self.assertIn(
                    "/media/profile_pictures/",
                    response.data["profile_picture"],
                )
