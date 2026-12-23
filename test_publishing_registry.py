import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor

from services.publishing_registry import PublishingRegistry


class TestPublishingRegistry(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()

        self.database_path = (
            Path(self.temp_dir.name) / "test.sqlite3"
        )

        self.database_patch = patch(
            "services.publishing_registry.DATABASE_PATH",
            self.database_path
        )

        self.database_patch.start()

        self.addCleanup(self.temp_dir.cleanup)
        self.addCleanup(self.database_patch.stop)

        self.registry = PublishingRegistry()

        self.project = "synthetic_test_project"
        self.clip_id = 1
        self.signature = "synthetic_test_signature"
        self.platform = "youtube"

        self.registry.register_clip(
            project_name=self.project,
            clip_id=self.clip_id,
            signature=self.signature,
            platform=self.platform,
            title="Synthetic Test Clip",
            caption="Local database test"
        )

    def approve_clip(self):
        return self.registry.review_clip(
            project_name=self.project,
            clip_id=self.clip_id,
            platform=self.platform,
            approved=True,
            rights_verified=True,
            rights_notes="Synthetische Testdaten ohne echtes Video."
        )

    def reserve_clip(self):
        return self.registry.reserve_upload(
            project_name=self.project,
            clip_id=self.clip_id,
            signature=self.signature,
            platform=self.platform
        )

    def test_01_duplicate_registration(self):
        result = self.registry.register_clip(
            project_name=self.project,
            clip_id=self.clip_id,
            signature=self.signature,
            platform=self.platform
        )

        self.assertTrue(result["success"])
        self.assertFalse(result["is_new"])

    def test_02_unapproved_upload_blocked(self):
        result = self.reserve_clip()

        self.assertFalse(result["upload_allowed"])
        self.assertEqual(
            result["reason"],
            "rights_not_verified"
        )

    def test_03_invalid_approval_blocked(self):
        with self.assertRaises(ValueError):
            self.registry.review_clip(
                project_name=self.project,
                clip_id=self.clip_id,
                platform=self.platform,
                approved=True,
                rights_verified=False,
                rights_notes="Test ohne geprüfte Nutzungsrechte."
            )

    def test_04_successful_reservation(self):
        self.approve_clip()

        result = self.reserve_clip()

        self.assertTrue(result["upload_allowed"])
        self.assertIn("reservation_id", result)

    def test_05_duplicate_reservation_blocked(self):
        self.approve_clip()

        first = self.reserve_clip()
        second = self.reserve_clip()

        self.assertTrue(first["upload_allowed"])
        self.assertFalse(second["upload_allowed"])
        self.assertEqual(second["reason"], "reserved")

    def test_06_parallel_reservation_blocked(self):
        self.approve_clip()

        with ThreadPoolExecutor(max_workers=5) as executor:
            results = list(
                executor.map(
                    lambda _: self.reserve_clip(),
                    range(5)
                )
            )

        successful = sum(
            result["upload_allowed"]
            for result in results
        )

        self.assertEqual(successful, 1)

    def test_07_complete_upload(self):
        self.approve_clip()

        reservation = self.reserve_clip()

        result = self.registry.complete_upload(
            reservation_id=reservation["reservation_id"],
            platform_video_id="synthetic_video_id",
            privacy_status="private"
        )

        self.assertTrue(result["success"])
        self.assertEqual(
            result["clip"]["status"],
            "uploaded"
        )

    def test_08_uploaded_clip_blocked(self):
        self.approve_clip()

        reservation = self.reserve_clip()

        self.registry.complete_upload(
            reservation_id=reservation["reservation_id"],
            platform_video_id="synthetic_video_id",
            privacy_status="private"
        )

        result = self.reserve_clip()

        self.assertFalse(result["upload_allowed"])
        self.assertEqual(result["reason"], "uploaded")

    def test_09_uncertain_upload_blocked(self):
        self.approve_clip()

        reservation = self.reserve_clip()

        self.registry.fail_upload(
            reservation_id=reservation["reservation_id"],
            error="Simulierter Verbindungsabbruch"
        )

        result = self.reserve_clip()

        self.assertFalse(result["upload_allowed"])
        self.assertEqual(
            result["reason"],
            "upload_uncertain"
        )

    def test_10_platform_independence(self):
        self.approve_clip()

        reservation = self.reserve_clip()

        self.registry.complete_upload(
            reservation_id=reservation["reservation_id"],
            platform_video_id="synthetic_video_id",
            privacy_status="private"
        )

        result = self.registry.register_clip(
            project_name=self.project,
            clip_id=self.clip_id,
            signature=self.signature,
            platform="instagram"
        )

        self.assertTrue(result["success"])
        self.assertTrue(result["is_new"])

    def test_11_changed_signature_blocked(self):
        self.approve_clip()

        result = self.registry.reserve_upload(
            project_name=self.project,
            clip_id=self.clip_id,
            signature="changed_signature",
            platform=self.platform
        )

        self.assertFalse(result["upload_allowed"])
        self.assertEqual(
            result["reason"],
            "signature_mismatch"
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)