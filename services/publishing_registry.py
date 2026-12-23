import sqlite3
import uuid
from pathlib import Path
from datetime import datetime
from contextlib import contextmanager


BASE_DIR = Path(__file__).resolve().parent.parent
DATABASE_PATH = BASE_DIR / "database" / "budget.sqlite3"

SUPPORTED_PLATFORMS = {
    "youtube",
    "instagram",
    "tiktok"
}


def current_time():
    return datetime.now().astimezone().isoformat()


class PublishingRegistry:

    def __init__(self):
        DATABASE_PATH.parent.mkdir(
            parents=True,
            exist_ok=True
        )

        self.initialize_database()

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(
            DATABASE_PATH,
            timeout=30
        )

        connection.row_factory = sqlite3.Row

        try:
            yield connection
            connection.commit()

        except Exception:
            connection.rollback()
            raise

        finally:
            connection.close()

    def initialize_database(self):
        with self.connect() as connection:

            connection.execute("""
                CREATE TABLE IF NOT EXISTS publishing_registry (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,

                    project_name TEXT NOT NULL,
                    clip_id INTEGER NOT NULL,
                    signature TEXT NOT NULL,
                    platform TEXT NOT NULL,

                    title TEXT,
                    caption TEXT,

                    publishing_approved INTEGER NOT NULL DEFAULT 0,
                    rights_verified INTEGER NOT NULL DEFAULT 0,
                    rights_notes TEXT,

                    status TEXT NOT NULL DEFAULT 'pending_review',

                    reservation_id TEXT,
                    platform_video_id TEXT,
                    platform_url TEXT,
                    privacy_status TEXT,

                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    approved_at TEXT,
                    reserved_at TEXT,
                    uploaded_at TEXT,
                    published_at TEXT,

                    error TEXT,

                    UNIQUE(project_name, clip_id, platform),
                    UNIQUE(signature, platform)
                )
            """)

            connection.execute("""
                CREATE INDEX IF NOT EXISTS idx_publishing_status
                ON publishing_registry(status)
            """)

            connection.execute("""
                CREATE INDEX IF NOT EXISTS idx_publishing_platform
                ON publishing_registry(platform)
            """)

    @staticmethod
    def validate_platform(platform):
        platform = platform.strip().lower()

        if platform not in SUPPORTED_PLATFORMS:
            raise ValueError(
                f"Nicht unterstützte Plattform: {platform}"
            )

        return platform

    @staticmethod
    def serialize(row):
        if row is None:
            return None

        result = dict(row)

        result["publishing_approved"] = bool(
            result["publishing_approved"]
        )

        result["rights_verified"] = bool(
            result["rights_verified"]
        )

        return result

    def get_clip(
        self,
        project_name,
        clip_id,
        platform
    ):
        platform = self.validate_platform(platform)

        with self.connect() as connection:

            row = connection.execute("""
                SELECT *
                FROM publishing_registry
                WHERE project_name = ?
                  AND clip_id = ?
                  AND platform = ?
            """, (
                project_name,
                clip_id,
                platform
            )).fetchone()

            return self.serialize(row)

    def register_clip(
        self,
        project_name,
        clip_id,
        signature,
        platform,
        title="",
        caption=""
    ):
        platform = self.validate_platform(platform)

        if not project_name.strip():
            raise ValueError("Projektname fehlt.")

        if not signature.strip():
            raise ValueError("Clip-Signatur fehlt.")

        if clip_id < 1:
            raise ValueError("Ungültige Clip-ID.")

        timestamp = current_time()

        with self.connect() as connection:

            connection.execute("BEGIN IMMEDIATE")

            existing = connection.execute("""
                SELECT *
                FROM publishing_registry
                WHERE project_name = ?
                  AND clip_id = ?
                  AND platform = ?
            """, (
                project_name,
                clip_id,
                platform
            )).fetchone()

            if existing is not None:

                if existing["signature"] != signature:
                    return {
                        "success": False,
                        "is_new": False,
                        "reason": "clip_version_changed",
                        "clip": self.serialize(existing)
                    }

                return {
                    "success": True,
                    "is_new": False,
                    "clip": self.serialize(existing)
                }

            duplicate = connection.execute("""
                SELECT *
                FROM publishing_registry
                WHERE signature = ?
                  AND platform = ?
            """, (
                signature,
                platform
            )).fetchone()

            if duplicate is not None:
                return {
                    "success": False,
                    "is_new": False,
                    "reason": "duplicate_signature",
                    "clip": self.serialize(duplicate)
                }

            connection.execute("""
                INSERT INTO publishing_registry (
                    project_name,
                    clip_id,
                    signature,
                    platform,
                    title,
                    caption,
                    status,
                    created_at,
                    updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                project_name,
                clip_id,
                signature,
                platform,
                title,
                caption,
                "pending_review",
                timestamp,
                timestamp
            ))

            row = connection.execute("""
                SELECT *
                FROM publishing_registry
                WHERE project_name = ?
                  AND clip_id = ?
                  AND platform = ?
            """, (
                project_name,
                clip_id,
                platform
            )).fetchone()

            return {
                "success": True,
                "is_new": True,
                "clip": self.serialize(row)
            }

    def review_clip(
        self,
        project_name,
        clip_id,
        platform,
        approved,
        rights_verified,
        rights_notes
    ):
        platform = self.validate_platform(platform)

        if approved and not rights_verified:
            raise ValueError(
                "Eine Freigabe erfordert geprüfte Nutzungsrechte."
            )

        if len(rights_notes.strip()) < 10:
            raise ValueError(
                "Bitte einen aussagekräftigen Rechtevermerk hinterlegen."
            )

        timestamp = current_time()

        with self.connect() as connection:

            connection.execute("BEGIN IMMEDIATE")

            row = connection.execute("""
                SELECT *
                FROM publishing_registry
                WHERE project_name = ?
                  AND clip_id = ?
                  AND platform = ?
            """, (
                project_name,
                clip_id,
                platform
            )).fetchone()

            if row is None:
                raise ValueError("Clip nicht registriert.")

            if row["status"] in (
                    "reserved",
                    "uploaded",
                    "published",
                    "upload_uncertain"
            ):
                return {
                    "success": True,
                    "skipped": True,
                    "upload_allowed": False,
                    "reason": row["status"],
                    "requires_recovery": row["status"] in (
                        "reserved",
                        "uploaded",
                        "upload_uncertain"
                    ),
                    "clip": self.serialize(row)
                }

            status = "approved" if approved else "rejected"

            connection.execute("""
                UPDATE publishing_registry
                SET publishing_approved = ?,
                    rights_verified = ?,
                    rights_notes = ?,
                    status = ?,
                    approved_at = ?,
                    updated_at = ?
                WHERE id = ?
            """, (
                int(approved),
                int(rights_verified),
                rights_notes,
                status,
                timestamp if approved else None,
                timestamp,
                row["id"]
            ))

            result = connection.execute("""
                SELECT *
                FROM publishing_registry
                WHERE id = ?
            """, (
                row["id"],
            )).fetchone()

            return {
                "success": True,
                "clip": self.serialize(result)
            }

    def reserve_upload(
        self,
        project_name,
        clip_id,
        signature,
        platform
    ):
        platform = self.validate_platform(platform)

        with self.connect() as connection:

            connection.execute("BEGIN IMMEDIATE")

            row = connection.execute("""
                SELECT *
                FROM publishing_registry
                WHERE project_name = ?
                  AND clip_id = ?
                  AND platform = ?
            """, (
                project_name,
                clip_id,
                platform
            )).fetchone()

            if row is None:
                return {
                    "upload_allowed": False,
                    "reason": "clip_not_registered"
                }

            if row["signature"] != signature:
                return {
                    "upload_allowed": False,
                    "reason": "signature_mismatch"
                }

            if row["status"] in (
                "reserved",
                "uploaded",
                "published",
                "upload_uncertain"
            ):
                return {
                    "upload_allowed": False,
                    "reason": row["status"],
                    "platform_video_id": row["platform_video_id"]
                }

            if not row["rights_verified"]:
                return {
                    "upload_allowed": False,
                    "reason": "rights_not_verified"
                }

            if not row["publishing_approved"]:
                return {
                    "upload_allowed": False,
                    "reason": "publishing_not_approved"
                }

            if row["status"] != "approved":
                return {
                    "upload_allowed": False,
                    "reason": "invalid_status",
                    "status": row["status"]
                }

            reservation_id = str(uuid.uuid4())
            timestamp = current_time()

            connection.execute("""
                UPDATE publishing_registry
                SET status = 'reserved',
                    reservation_id = ?,
                    reserved_at = ?,
                    updated_at = ?,
                    error = NULL
                WHERE id = ?
            """, (
                reservation_id,
                timestamp,
                timestamp,
                row["id"]
            ))

            return {
                "upload_allowed": True,
                "reservation_id": reservation_id,
                "project_name": project_name,
                "clip_id": clip_id,
                "signature": signature,
                "platform": platform,
                "title": row["title"],
                "caption": row["caption"]
            }

    def complete_upload(
        self,
        reservation_id,
        platform_video_id,
        platform_url=None,
        privacy_status="private"
    ):
        if not platform_video_id.strip():
            raise ValueError("Plattform-Video-ID fehlt.")

        privacy_status = privacy_status.lower()

        if privacy_status not in (
            "private",
            "unlisted",
            "public"
        ):
            raise ValueError("Ungültiger Sichtbarkeitsstatus.")

        timestamp = current_time()

        status = (
            "published"
            if privacy_status == "public"
            else "uploaded"
        )

        with self.connect() as connection:

            connection.execute("BEGIN IMMEDIATE")

            row = connection.execute("""
                SELECT *
                FROM publishing_registry
                WHERE reservation_id = ?
            """, (
                reservation_id,
            )).fetchone()

            if row is None:
                raise ValueError("Reservierung nicht gefunden.")

            if row["status"] in ("uploaded", "published"):

                if row["platform_video_id"] == platform_video_id:
                    return {
                        "success": True,
                        "already_completed": True,
                        "clip": self.serialize(row)
                    }

                raise ValueError(
                    "Reservierung wurde bereits abgeschlossen."
                )

            if row["status"] not in (
                "reserved",
                "upload_uncertain"
            ):
                raise ValueError(
                    "Reservierung besitzt keinen gültigen Status."
                )

            connection.execute("""
                UPDATE publishing_registry
                SET status = ?,
                    platform_video_id = ?,
                    platform_url = ?,
                    privacy_status = ?,
                    uploaded_at = ?,
                    published_at = ?,
                    updated_at = ?,
                    error = NULL
                WHERE id = ?
            """, (
                status,
                platform_video_id,
                platform_url,
                privacy_status,
                timestamp,
                timestamp if status == "published" else None,
                timestamp,
                row["id"]
            ))

            result = connection.execute("""
                SELECT *
                FROM publishing_registry
                WHERE id = ?
            """, (
                row["id"],
            )).fetchone()

            return {
                "success": True,
                "clip": self.serialize(result)
            }

    def fail_upload(
        self,
        reservation_id,
        error
    ):
        with self.connect() as connection:

            connection.execute("BEGIN IMMEDIATE")

            row = connection.execute("""
                SELECT *
                FROM publishing_registry
                WHERE reservation_id = ?
            """, (
                reservation_id,
            )).fetchone()

            if row is None:
                raise ValueError("Reservierung nicht gefunden.")

            if row["status"] not in (
                "reserved",
                "upload_uncertain"
            ):
                raise ValueError(
                    "Upload kann nicht als unsicher markiert werden."
                )

            connection.execute("""
                UPDATE publishing_registry
                SET status = 'upload_uncertain',
                    error = ?,
                    updated_at = ?
                WHERE id = ?
            """, (
                str(error)[:5000],
                current_time(),
                row["id"]
            ))

            return {
                "success": True,
                "status": "upload_uncertain",
                "message": (
                    "Upload muss manuell überprüft werden, "
                    "bevor ein erneuter Versuch erlaubt wird."
                )
            }

    def list_clips(
        self,
        platform=None,
        status=None,
        limit=100
    ):
        query = """
            SELECT *
            FROM publishing_registry
            WHERE 1 = 1
        """

        parameters = []

        if platform is not None:
            query += " AND platform = ?"
            parameters.append(
                self.validate_platform(platform)
            )

        if status is not None:
            query += " AND status = ?"
            parameters.append(status)

        query += " ORDER BY created_at DESC LIMIT ?"

        parameters.append(
            max(1, min(int(limit), 1000))
        )

        with self.connect() as connection:

            rows = connection.execute(
                query,
                parameters
            ).fetchall()

            return [
                self.serialize(row)
                for row in rows
            ]

    def get_summary(self):
        with self.connect() as connection:

            total = connection.execute("""
                SELECT COUNT(*) AS count
                FROM publishing_registry
            """).fetchone()["count"]

            statuses = connection.execute("""
                SELECT status, COUNT(*) AS count
                FROM publishing_registry
                GROUP BY status
            """).fetchall()

            platforms = connection.execute("""
                SELECT platform, COUNT(*) AS count
                FROM publishing_registry
                GROUP BY platform
            """).fetchall()

            return {
                "total_clips": total,
                "by_status": {
                    row["status"]: row["count"]
                    for row in statuses
                },
                "by_platform": {
                    row["platform"]: row["count"]
                    for row in platforms
                }
            }

    def print_summary(self):
        summary = self.get_summary()

        print()
        print("=" * 60)
        print("AI CLIP FACTORY - PUBLISHING REGISTRY")
        print("=" * 60)
        print(f"Database: {DATABASE_PATH}")
        print(f"Total registered clips: {summary['total_clips']}")

        print()
        print("STATUS:")

        if not summary["by_status"]:
            print("  No clips registered yet.")

        for status, count in summary["by_status"].items():
            print(f"  {status}: {count}")

        print()
        print("PLATFORMS:")

        if not summary["by_platform"]:
            print("  No platforms registered yet.")

        for platform, count in summary["by_platform"].items():
            print(f"  {platform}: {count}")

        print("=" * 60)
        print()


if __name__ == "__main__":
    registry = PublishingRegistry()
    registry.print_summary()