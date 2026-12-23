import re
import sqlite3

from pathlib import Path
from datetime import datetime
from contextlib import contextmanager
from zoneinfo import ZoneInfo
from urllib.parse import urlparse, parse_qs


# ==========================================
# KONFIGURATION
# ==========================================

BASE_DIR = Path(__file__).resolve().parent.parent

DATABASE_DIR = BASE_DIR / "database"
DATABASE_PATH = DATABASE_DIR / "budget.sqlite3"

JOBS_DIR = DATABASE_DIR / "jobs"

TIMEZONE = ZoneInfo("Europe/Berlin")


# ==========================================
# HILFSFUNKTIONEN
# ==========================================

def current_time():

    return datetime.now(TIMEZONE).isoformat()


def extract_video_id(url):

    if not url:
        return None

    try:

        parsed = urlparse(url)

        video_id = None

        if parsed.hostname == "youtu.be":

            video_id = parsed.path.strip("/")

        elif parsed.hostname in [
            "youtube.com",
            "www.youtube.com",
            "m.youtube.com"
        ]:

            if parsed.path == "/watch":

                video_id = parse_qs(
                    parsed.query
                ).get("v", [None])[0]

            elif parsed.path.startswith(
                ("/shorts/", "/live/")
            ):

                video_id = parsed.path.split("/")[2]

        if video_id and re.fullmatch(
            r"[A-Za-z0-9_-]{11}",
            video_id
        ):

            return video_id

    except (ValueError, IndexError):

        return None

    return None


# ==========================================
# VIDEO REGISTRY
# ==========================================

class VideoRegistry:

    def __init__(self):

        DATABASE_DIR.mkdir(
            parents=True,
            exist_ok=True
        )

        self.initialize_database()


    # ======================================
    # DATENBANKVERBINDUNG
    # ======================================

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


    # ======================================
    # DATENBANK INITIALISIEREN
    # ======================================

    def initialize_database(self):

        with self.connect() as connection:

            connection.execute("""
                CREATE TABLE IF NOT EXISTS video_registry (

                    video_id TEXT PRIMARY KEY,

                    title TEXT NOT NULL,

                    url TEXT NOT NULL,

                    channel TEXT,

                    channel_id TEXT,

                    description TEXT,

                    published_at TEXT,

                    duration_seconds INTEGER,

                    views INTEGER DEFAULT 0,

                    likes INTEGER,

                    comments INTEGER,

                    research_score REAL DEFAULT 0,

                    license TEXT,

                    thumbnail TEXT,

                    discovered_at TEXT NOT NULL,

                    updated_at TEXT NOT NULL,

                    rights_verified INTEGER DEFAULT 0,

                    production_approved INTEGER DEFAULT 0,

                    rights_notes TEXT,

                    status TEXT NOT NULL,

                    project_name TEXT,

                    job_id TEXT,

                    processed_at TEXT,

                    error TEXT

                )
            """)

            connection.execute("""
                CREATE INDEX IF NOT EXISTS
                idx_registry_status

                ON video_registry(status)
            """)

            connection.execute("""
                CREATE INDEX IF NOT EXISTS
                idx_registry_score

                ON video_registry(research_score)
            """)


    # ======================================
    # VIDEO-ID VALIDIEREN
    # ======================================

    def validate_video_id(self, video_id):

        if not isinstance(video_id, str):

            raise ValueError(
                "Ungültige YouTube-ID."
            )

        if not re.fullmatch(
            r"[A-Za-z0-9_-]{11}",
            video_id
        ):

            raise ValueError(
                "Ungültige YouTube-ID."
            )

        return video_id


    # ======================================
    # DATENBANKZEILE KONVERTIEREN
    # ======================================

    def serialize_video(self, row):

        if row is None:

            return None

        video = dict(row)

        video["rights_verified"] = bool(
            video["rights_verified"]
        )

        video["production_approved"] = bool(
            video["production_approved"]
        )

        return video


    # ======================================
    # VIDEO ABRUFEN
    # ======================================

    def get_video(self, video_id):

        self.validate_video_id(video_id)

        with self.connect() as connection:

            row = connection.execute(
                """
                    SELECT *

                    FROM video_registry

                    WHERE video_id = ?
                """,
                (video_id,)
            ).fetchone()

        return self.serialize_video(row)


    # ======================================
    # BISHERIGE API-JOBS PRÜFEN
    # ======================================

    def find_previous_job(self, video_id):

        import json

        if not JOBS_DIR.exists():

            return None

        matching_jobs = []

        for path in JOBS_DIR.glob("*.json"):

            try:

                with open(
                    path,
                    "r",
                    encoding="utf-8"
                ) as file:

                    job = json.load(file)

                request = job.get(
                    "request",
                    {}
                )

                previous_video_id = extract_video_id(
                    request.get("url")
                )

                if previous_video_id != video_id:

                    continue

                if job.get("status") not in [
                    "completed",
                    "partial",
                    "queued",
                    "running"
                ]:

                    continue

                matching_jobs.append(job)

            except (
                OSError,
                ValueError,
                TypeError,
                AttributeError
            ):

                continue

        if not matching_jobs:

            return None

        # Vollständig produzierte Videos bevorzugen.

        completed = [

            job

            for job in matching_jobs

            if job.get("status") == "completed"

        ]

        if completed:

            matching_jobs = completed

        return max(
            matching_jobs,
            key=lambda job: job.get(
                "created_at",
                ""
            )
        )


    # ======================================
    # VIDEO REGISTRIEREN
    # ======================================

    def register_video(self, data):

        video_id = self.validate_video_id(
            data["videoId"]
        )

        canonical_url = (
            "https://www.youtube.com/watch?v="
            + video_id
        )

        now = current_time()

        previous_job = self.find_previous_job(
            video_id
        )

        initial_status = "pending_rights_review"

        project_name = None
        job_id = None
        processed_at = None

        if previous_job:

            project_name = previous_job.get(
                "project"
            )

            job_id = previous_job.get(
                "job_id"
            )

            previous_status = previous_job.get(
                "status"
            )

            if previous_status == "completed":

                initial_status = "processed"

                processed_at = previous_job.get(
                    "finished_at"
                )

            elif previous_status == "partial":

                initial_status = "partial"

            else:

                initial_status = previous_status

        with self.connect() as connection:

            # Gleichzeitige Registrierungen absichern.

            connection.execute("BEGIN IMMEDIATE")

            existing = connection.execute(
                """
                    SELECT *

                    FROM video_registry

                    WHERE video_id = ?
                """,
                (video_id,)
            ).fetchone()

            # Bereits bekanntes Video.

            if existing is not None:

                # Bestehende Rechtefreigaben werden
                # niemals durch Suchdaten überschrieben.

                connection.execute(
                    """
                        UPDATE video_registry

                        SET

                            views = ?,

                            likes = ?,

                            comments = ?,

                            research_score = ?,

                            updated_at = ?

                        WHERE video_id = ?
                    """,
                    (
                        data.get("views", 0),
                        data.get("likes"),
                        data.get("comments"),
                        data.get(
                            "researchScore",
                            0
                        ),
                        now,
                        video_id
                    )
                )

                if (
                    previous_job
                    and existing["status"] != "rejected"
                ):

                    connection.execute(
                        """
                            UPDATE video_registry

                            SET

                                status = ?,

                                project_name = ?,

                                job_id = ?,

                                processed_at = ?

                            WHERE video_id = ?
                        """,
                        (
                            initial_status,
                            project_name,
                            job_id,
                            processed_at,
                            video_id
                        )
                    )

                row = connection.execute(
                    """
                        SELECT *

                        FROM video_registry

                        WHERE video_id = ?
                    """,
                    (video_id,)
                ).fetchone()

                return {
                    "is_new": False,
                    "duplicate": True,
                    "message": (
                        "Video bereits registriert."
                    ),
                    "video": self.serialize_video(row)
                }

            # Neues Video registrieren.
            #
            # Rechte und Produktionsfreigabe
            # werden niemals automatisch übernommen.

            connection.execute(
                """
                    INSERT INTO video_registry (

                        video_id,
                        title,
                        url,
                        channel,
                        channel_id,
                        description,
                        published_at,
                        duration_seconds,
                        views,
                        likes,
                        comments,
                        research_score,
                        license,
                        thumbnail,
                        discovered_at,
                        updated_at,
                        rights_verified,
                        production_approved,
                        status,
                        project_name,
                        job_id,
                        processed_at

                    )

                    VALUES (
                        ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?
                    )
                """,
                (
                    video_id,
                    data.get("title", ""),
                    canonical_url,
                    data.get("channel"),
                    data.get("channelId"),
                    data.get("description"),
                    data.get("publishedAt"),
                    data.get("durationSeconds"),
                    data.get("views", 0),
                    data.get("likes"),
                    data.get("comments"),
                    data.get("researchScore", 0),
                    data.get("license"),
                    data.get("thumbnail"),
                    now,
                    now,
                    0,
                    0,
                    initial_status,
                    project_name,
                    job_id,
                    processed_at
                )
            )

            row = connection.execute(
                """
                    SELECT *

                    FROM video_registry

                    WHERE video_id = ?
                """,
                (video_id,)
            ).fetchone()

        already_processed = (
            initial_status == "processed"
        )

        return {
            "is_new": previous_job is None,
            "duplicate": previous_job is not None,
            "already_processed": already_processed,
            "message": (
                "Video aus bestehendem API-Job übernommen."
                if previous_job
                else "Neues Video erfolgreich registriert."
            ),
            "video": self.serialize_video(row)
        }


    # ======================================
    # REGISTRIERTE VIDEOS ABRUFEN
    # ======================================

    def list_videos(
        self,
        status=None,
        limit=100
    ):

        limit = max(
            1,
            min(int(limit), 1000)
        )

        with self.connect() as connection:

            if status:

                rows = connection.execute(
                    """
                        SELECT *

                        FROM video_registry

                        WHERE status = ?

                        ORDER BY research_score DESC,
                                 discovered_at DESC

                        LIMIT ?
                    """,
                    (
                        status,
                        limit
                    )
                ).fetchall()

            else:

                rows = connection.execute(
                    """
                        SELECT *

                        FROM video_registry

                        ORDER BY research_score DESC,
                                 discovered_at DESC

                        LIMIT ?
                    """,
                    (limit,)
                ).fetchall()

        return [
            self.serialize_video(row)
            for row in rows
        ]


    # ======================================
    # STATISTIKEN
    # ======================================

    def get_summary(self):

        with self.connect() as connection:

            total = connection.execute(
                """
                    SELECT COUNT(*)

                    FROM video_registry
                """
            ).fetchone()[0]

            rows = connection.execute(
                """
                    SELECT

                        status,

                        COUNT(*) AS count

                    FROM video_registry

                    GROUP BY status
                """
            ).fetchall()

            approved = connection.execute(
                """
                    SELECT COUNT(*)

                    FROM video_registry

                    WHERE rights_verified = 1

                    AND production_approved = 1
                """
            ).fetchone()[0]

        return {
            "total_videos": total,
            "approved_videos": approved,
            "status_counts": {
                row["status"]: row["count"]
                for row in rows
            }
        }


    # ======================================
    # TERMINAL AUSGABE
    # ======================================

    def print_summary(self):

        summary = self.get_summary()

        print("\n===================================")
        print("AI CLIP FACTORY – VIDEO REGISTRY")
        print("===================================")

        print(
            "Registrierte Videos:",
            summary["total_videos"]
        )

        print(
            "Freigegebene Videos:",
            summary["approved_videos"]
        )

        print("-----------------------------------")

        for status, count in (
            summary["status_counts"].items()
        ):

            print(f"{status}: {count}")

        print("-----------------------------------")

        print(f"Datenbank: {DATABASE_PATH}")

        return summary


# ==========================================
# HAUPTPROGRAMM
# ==========================================

if __name__ == "__main__":

    registry = VideoRegistry()

    registry.print_summary()