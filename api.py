import os
import re
import json
import uuid
import secrets
import threading
import time
from services.video_registry import VideoRegistry
from services.budget_manager import BudgetManager
from pathlib import Path
from datetime import datetime
from contextlib import asynccontextmanager
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse, parse_qs

from dotenv import load_dotenv

from fastapi import (
    FastAPI,
    HTTPException,
    Depends
)

from fastapi.security import APIKeyHeader
from fastapi.responses import FileResponse

from pydantic import BaseModel, Field

from services.budget_manager import BudgetManager


# ==========================================
# KONFIGURATION
# ==========================================

BASE_DIR = Path(__file__).resolve().parent

load_dotenv(BASE_DIR / ".env")

INPUT_DIR = BASE_DIR / "videos" / "input"
OUTPUT_DIR = BASE_DIR / "videos" / "output"

JOBS_DIR = BASE_DIR / "database" / "jobs"

API_VERSION = "1.0.0"

API_KEY = os.getenv("CLIP_FACTORY_API_KEY", "")

MAX_PENDING_JOBS = 10

JOB_LOCK = threading.RLock()

EXECUTOR = None


# ==========================================
# HILFSFUNKTIONEN
# ==========================================

def current_time():

    return datetime.now().astimezone().isoformat()


def load_json(path):

    with open(path, "r", encoding="utf-8") as file:

        return json.load(file)


def save_json(path, data):

    path.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    temporary_path = path.with_suffix(
        ".tmp.json"
    )

    with open(
        temporary_path,
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            data,
            file,
            indent=4,
            ensure_ascii=False
        )

    temporary_path.replace(path)


# ==========================================
# API-SICHERHEIT
# ==========================================

api_key_header = APIKeyHeader(
    name="X-API-Key",
    auto_error=False
)


def verify_api_key(
    provided_key: str | None = Depends(api_key_header)
):

    if not API_KEY:

        raise HTTPException(
            status_code=503,
            detail="API-Key nicht konfiguriert."
        )

    if not provided_key:

        raise HTTPException(
            status_code=401,
            detail="API-Key fehlt."
        )

    if not secrets.compare_digest(
        provided_key.encode("utf-8"),
        API_KEY.encode("utf-8")
    ):

        raise HTTPException(
            status_code=401,
            detail="Ungültiger API-Key."
        )


# ==========================================
# REQUEST MODELL
# ==========================================

class GenerateRequest(BaseModel):

    url: str | None = Field(
        default=None,
        max_length=2048
    )

    file: str | None = Field(
        default=None,
        max_length=255
    )

    clips: int = Field(
        default=3,
        ge=1,
        le=3
    )

    force_ai: bool = False

    force_render: bool = False


# ==========================================
# YOUTUBE URL VALIDIEREN
# ==========================================

def validate_youtube_url(url):

    try:

        parsed = urlparse(url)

        allowed_hosts = {
            "youtube.com",
            "www.youtube.com",
            "m.youtube.com",
            "youtu.be"
        }

        if parsed.scheme != "https":

            raise ValueError(
                "Nur HTTPS wird unterstützt."
            )

        if parsed.hostname not in allowed_hosts:

            raise ValueError(
                "Nur YouTube-Links sind erlaubt."
            )

        if parsed.username or parsed.password:

            raise ValueError(
                "Ungültige URL."
            )

        if parsed.port not in (None, 443):

            raise ValueError(
                "Ungültiger Port."
            )

        video_id = None

        if parsed.hostname == "youtu.be":

            video_id = parsed.path.strip("/")

        elif parsed.path == "/watch":

            video_id = parse_qs(
                parsed.query
            ).get("v", [None])[0]

        elif parsed.path.startswith("/shorts/"):

            video_id = parsed.path.split("/")[2]

        elif parsed.path.startswith("/live/"):

            video_id = parsed.path.split("/")[2]

        if not video_id:

            raise ValueError(
                "Keine YouTube-Video-ID gefunden."
            )

        if not re.fullmatch(
            r"[A-Za-z0-9_-]{11}",
            video_id
        ):

            raise ValueError(
                "Ungültige YouTube-Video-ID."
            )

        return url

    except ValueError as error:

        raise HTTPException(
            status_code=400,
            detail=str(error)
        )


# ==========================================
# LOKALE VIDEODATEI VALIDIEREN
# ==========================================

def validate_local_file(filename):

    if not filename:

        raise HTTPException(
            status_code=400,
            detail="Dateiname fehlt."
        )

    if Path(filename).name != filename:

        raise HTTPException(
            status_code=400,
            detail="Nur Dateinamen sind erlaubt."
        )

    if not filename.lower().endswith(".mp4"):

        raise HTTPException(
            status_code=400,
            detail="Nur MP4-Dateien werden unterstützt."
        )

    path = (
        INPUT_DIR / filename
    ).resolve()

    if path.parent != INPUT_DIR.resolve():

        raise HTTPException(
            status_code=400,
            detail="Ungültiger Dateipfad."
        )

    if not path.is_file():

        raise HTTPException(
            status_code=404,
            detail="Videodatei nicht gefunden."
        )

    return path


# ==========================================
# JOB VERWALTUNG
# ==========================================

def get_job_path(job_id):

    try:

        validated_id = str(
            uuid.UUID(job_id)
        )

    except ValueError:

        raise HTTPException(
            status_code=400,
            detail="Ungültige Job-ID."
        )

    return JOBS_DIR / f"{validated_id}.json"


def get_job(job_id):

    path = get_job_path(job_id)

    with JOB_LOCK:

        if not path.exists():

            raise HTTPException(
                status_code=404,
                detail="Job nicht gefunden."
            )

        return load_json(path)


def save_job(job):

    path = get_job_path(
        job["job_id"]
    )

    with JOB_LOCK:

        save_json(path, job)


def update_job(job_id, **changes):

    with JOB_LOCK:

        job = get_job(job_id)

        job.update(changes)

        job["updated_at"] = current_time()

        save_job(job)

        return job


def get_all_jobs():

    jobs = []

    with JOB_LOCK:

        for path in JOBS_DIR.glob("*.json"):

            try:

                jobs.append(
                    load_json(path)
                )

            except Exception:

                continue

    return sorted(
        jobs,
        key=lambda job: job.get(
            "created_at",
            ""
        ),
        reverse=True
    )


# ==========================================
# AKTIVE JOBS ZÄHLEN
# ==========================================

def count_active_jobs():

    return sum(

        1

        for job in get_all_jobs()

        if job.get("status") in [
            "queued",
            "running"
        ]
    )


# ==========================================
# PIPELINE AUSFÜHREN
# ==========================================

def execute_job(job_id):

    start_time = time.time()

    job = get_job(job_id)

    request = job["request"]

    update_job(
        job_id,
        status="running",
        started_at=current_time(),
        message="Videoproduktion läuft."
    )

    print("\n===================================")
    print("AI CLIP FACTORY – API JOB")
    print("===================================")
    print(f"Job-ID: {job_id}")

    try:

        # Pipeline erst beim Start
        # eines Produktionsauftrags importieren.

        from pipeline import run_pipeline

        local_file = None

        if request.get("file"):

            local_file = str(
                validate_local_file(
                    request["file"]
                )
            )

        report = run_pipeline(
            url=request.get("url"),
            local_file=local_file,
            number_of_clips=request["clips"],
            force_ai=request["force_ai"],
            force_render=request["force_render"]
        )

        pipeline_status = report.get(
            "status",
            "failed"
        )

        messages = {
            "completed": (
                "Alle angeforderten Clips produziert."
            ),
            "partial": (
                "Ein Teil der Clips wurde produziert."
            ),
            "failed": (
                "Videoproduktion fehlgeschlagen."
            )
        }

        update_job(
            job_id,

            status=pipeline_status,

            message=messages.get(
                pipeline_status,
                "Produktion beendet."
            ),

            project=report.get("project"),

            produced_clips=report.get(
                "produced_clips",
                0
            ),

            requested_clips=report.get(
                "requested_clips",
                request["clips"]
            ),

            error=report.get("error"),

            runtime_seconds=round(
                time.time() - start_time,
                2
            ),

            estimated_api_cost_usd=report.get(
                "statistics",
                {}
            ).get(
                "estimated_api_cost_usd"
            ),

            cost_estimate_complete=report.get(
                "statistics",
                {}
            ).get(
                "cost_estimate_complete",
                False
            ),

            result=report,

            finished_at=current_time()
        )

    except Exception as error:

        update_job(
            job_id,
            status="failed",
            message="Videoproduktion fehlgeschlagen.",
            error=str(error),
            runtime_seconds=round(
                time.time() - start_time,
                2
            ),
            finished_at=current_time()
        )

        print(f"Job fehlgeschlagen: {error}")


# ==========================================
# SERVER START / STOP
# ==========================================

@asynccontextmanager
async def lifespan(app):

    global EXECUTOR

    if len(API_KEY) < 32:

        raise RuntimeError(
            "Bitte einen API-Key mit mindestens "
            "32 Zeichen in der .env hinterlegen: "
            "CLIP_FACTORY_API_KEY"
        )

    JOBS_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    INPUT_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    OUTPUT_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    # Unterbrochene Jobs nicht automatisch
    # erneut starten, um zusätzliche Kosten
    # zu vermeiden.

    for job in get_all_jobs():

        if job.get("status") in [
            "queued",
            "running"
        ]:

            update_job(
                job["job_id"],
                status="interrupted",
                message=(
                    "Job durch Server-Neustart "
                    "unterbrochen."
                ),
                finished_at=current_time()
            )

    # Maximal eine aktive Videoproduktion.

    EXECUTOR = ThreadPoolExecutor(
        max_workers=1
    )

    print("\n===================================")
    print("AI CLIP FACTORY – API GESTARTET")
    print("===================================")
    print(f"Version: {API_VERSION}")
    print("Max. parallele Produktionen: 1")
    print("API-Key Schutz: aktiviert")
    print("Budget Manager: verfügbar")
    print(f"Jobs: {JOBS_DIR}")

    try:

        yield

    finally:

        print(
            "API wird heruntergefahren ..."
        )

        EXECUTOR.shutdown(
            wait=True,
            cancel_futures=True
        )

        for job in get_all_jobs():

            if job.get("status") == "queued":

                update_job(
                    job["job_id"],
                    status="interrupted",
                    message="Server wurde beendet.",
                    finished_at=current_time()
                )

        EXECUTOR = None


# ==========================================
# FASTAPI INITIALISIEREN
# ==========================================

app = FastAPI(

    title="AI Clip Factory API",

    description=(
        "Lokale API zur automatisierten "
        "Produktion von Social-Media-Videos."
    ),

    version=API_VERSION,

    lifespan=lifespan,

    dependencies=[
        Depends(verify_api_key)
    ]
)


# ==========================================
# GET /
# ==========================================

@app.get("/")
def root():

    return {
        "name": "AI Clip Factory",
        "api_version": API_VERSION,
        "status": "online",
        "documentation": "/docs",
        "health": "/health",
        "budget": "/budget",
        "generate": "/generate",
        "jobs": "/jobs",
        "projects": "/projects"
    }


# ==========================================
# GET /health
# ==========================================

@app.get("/health")
def health():

    jobs = get_all_jobs()

    running = sum(
        1
        for job in jobs
        if job.get("status") == "running"
    )

    queued = sum(
        1
        for job in jobs
        if job.get("status") == "queued"
    )

    return {
        "status": "online",
        "api_version": API_VERSION,
        "running_jobs": running,
        "queued_jobs": queued,
        "max_parallel_jobs": 1,
        "budget_manager": True,
        "automatic_publishing": False,
        "timestamp": current_time()
    }


# ==========================================
# GET /budget
# ==========================================

@app.get("/budget")
def budget():

    return BudgetManager().get_summary()


# ==========================================
# GET /budget/{source_video}
# ==========================================

@app.get("/budget/{source_video}")
def video_budget(source_video: str):

    return BudgetManager().get_summary(
        source_video
    )


# ==========================================
# POST /generate
# ==========================================

@app.post(
    "/generate",
    status_code=202
)
def generate(request: GenerateRequest):

    has_url = bool(request.url)
    has_file = bool(request.file)

    if has_url == has_file:

        raise HTTPException(
            status_code=400,
            detail=(
                "Bitte entweder eine YouTube-URL "
                "oder eine lokale Datei angeben."
            )
        )

    if request.url:

        validate_youtube_url(request.url)

    if request.file:

        validate_local_file(request.file)

    with JOB_LOCK:

        # Identische aktive Aufträge nicht
        # doppelt einreihen.

        request_data = request.model_dump()

        for existing_job in get_all_jobs():

            if (
                existing_job.get("status")
                in ["queued", "running"]

                and existing_job.get("request")
                == request_data
            ):

                return {
                    "job_id": existing_job["job_id"],
                    "status": existing_job["status"],
                    "duplicate": True,
                    "status_url": (
                        f"/jobs/{existing_job['job_id']}"
                    ),
                    "message": (
                        "Identischer Job bereits vorhanden."
                    )
                }

        if count_active_jobs() >= MAX_PENDING_JOBS:

            raise HTTPException(
                status_code=429,
                detail="Auftragswarteschlange ist voll."
            )

        job_id = str(uuid.uuid4())

        job = {
            "job_id": job_id,
            "status": "queued",
            "message": "Job wurde angenommen.",
            "created_at": current_time(),
            "updated_at": current_time(),
            "started_at": None,
            "finished_at": None,
            "request": request_data,
            "project": None,
            "requested_clips": request.clips,
            "produced_clips": 0,
            "runtime_seconds": None,
            "estimated_api_cost_usd": None,
            "cost_estimate_complete": False,
            "result": None,
            "error": None
        }

        save_job(job)

        try:

            EXECUTOR.submit(
                execute_job,
                job_id
            )

        except Exception as error:

            update_job(
                job_id,
                status="failed",
                error=str(error),
                finished_at=current_time()
            )

            raise HTTPException(
                status_code=503,
                detail="Job konnte nicht gestartet werden."
            )

    return {
        "job_id": job_id,
        "status": "queued",
        "duplicate": False,
        "status_url": f"/jobs/{job_id}",
        "message": "Videoproduktion angenommen."
    }


# ==========================================
# GET /jobs
# ==========================================

@app.get("/jobs")
def list_jobs():

    jobs = get_all_jobs()

    summaries = []

    for job in jobs:

        summaries.append({
            "job_id": job["job_id"],
            "status": job["status"],
            "project": job.get("project"),
            "requested_clips": job.get(
                "requested_clips"
            ),
            "produced_clips": job.get(
                "produced_clips"
            ),
            "created_at": job.get(
                "created_at"
            ),
            "runtime_seconds": job.get(
                "runtime_seconds"
            ),
            "estimated_api_cost_usd": job.get(
                "estimated_api_cost_usd"
            )
        })

    return {
        "number_of_jobs": len(summaries),
        "jobs": summaries
    }


# ==========================================
# GET /jobs/{job_id}
# ==========================================

@app.get("/jobs/{job_id}")
def job_status(job_id: str):

    return get_job(job_id)


# ==========================================
# PROJEKTE VALIDIEREN
# ==========================================

def get_project_folder(project_name):

    if not re.fullmatch(
        r"[A-Za-z0-9_-]+",
        project_name
    ):

        raise HTTPException(
            status_code=400,
            detail="Ungültiger Projektname."
        )

    folder = (
        OUTPUT_DIR
        / project_name
        / "pipeline"
    ).resolve()

    expected_parent = (
        OUTPUT_DIR / project_name
    ).resolve()

    if (
        expected_parent.parent
        != OUTPUT_DIR.resolve()

        or folder.parent != expected_parent
    ):

        raise HTTPException(
            status_code=400,
            detail="Ungültiger Projektpfad."
        )

    if not folder.is_dir():

        raise HTTPException(
            status_code=404,
            detail="Projekt nicht gefunden."
        )

    return folder


# ==========================================
# GET /projects
# ==========================================

@app.get("/projects")
def projects():

    results = []

    for project_folder in OUTPUT_DIR.iterdir():

        if not project_folder.is_dir():

            continue

        report_path = (
            project_folder
            / "pipeline"
            / "pipeline_report.json"
        )

        if not report_path.is_file():

            continue

        try:

            report = load_json(report_path)

            results.append({
                "project": project_folder.name,
                "source_video": report.get(
                    "source_video"
                ),
                "status": report.get(
                    "status"
                ),
                "produced_clips": report.get(
                    "produced_clips",
                    0
                ),
                "details_url": (
                    f"/projects/{project_folder.name}"
                )
            })

        except Exception:

            continue

    return {
        "number_of_projects": len(results),
        "projects": results
    }


# ==========================================
# GET /projects/{project_name}
# ==========================================

@app.get("/projects/{project_name}")
def project_details(project_name: str):

    folder = get_project_folder(
        project_name
    )

    report_path = (
        folder / "pipeline_report.json"
    )

    if not report_path.is_file():

        raise HTTPException(
            status_code=404,
            detail="Projektbericht nicht gefunden."
        )

    report = load_json(report_path)

    clips = []

    for clip in report.get("clips", []):

        clip_id = int(clip["edit_id"])

        video_path = (
            folder / f"clip_{clip_id:02d}.mp4"
        )

        clips.append({

            **clip,

            "file_available": (
                video_path.is_file()
            ),

            "download_url": (
                f"/projects/{project_name}"
                f"/clips/{clip_id}/download"
            )
        })

    return {
        **report,
        "clips": clips
    }


# ==========================================
# GET /projects/{project}/clips/{id}/download
# ==========================================

@app.get(
    "/projects/{project_name}/clips/{clip_id}/download"
)
def download_clip(
    project_name: str,
    clip_id: int
):

    if clip_id < 1:

        raise HTTPException(
            status_code=400,
            detail="Ungültige Clip-ID."
        )

    folder = get_project_folder(
        project_name
    )

    video_path = (
        folder / f"clip_{clip_id:02d}.mp4"
    ).resolve()

    if video_path.parent != folder:

        raise HTTPException(
            status_code=400,
            detail="Ungültiger Videopfad."
        )

    if not video_path.is_file():

        raise HTTPException(
            status_code=404,
            detail="Clip nicht gefunden."
        )

    return FileResponse(
        path=video_path,
        media_type="video/mp4",
        filename=(
            f"{project_name}_"
            f"clip_{clip_id:02d}.mp4"
        )
    )

# ==========================================
# VIDEO REGISTRY – REQUEST MODELL
# ==========================================

class RegisterVideoRequest(BaseModel):

    videoId: str = Field(
        min_length=11,
        max_length=11,
        pattern=r"^[A-Za-z0-9_-]{11}$"
    )

    title: str = Field(
        default="",
        max_length=500
    )

    url: str | None = None
    channel: str | None = None
    channelId: str | None = None
    description: str | None = None
    publishedAt: str | None = None

    durationSeconds: int = Field(
        default=0,
        ge=0
    )

    views: int = Field(
        default=0,
        ge=0
    )

    likes: int | None = Field(
        default=None,
        ge=0
    )

    comments: int | None = Field(
        default=None,
        ge=0
    )

    researchScore: float = Field(
        default=0,
        ge=0,
        le=100
    )

    license: str | None = None
    thumbnail: str | None = None


# ==========================================
# POST /registry/register
# ==========================================

@app.post("/registry/register")
def register_video(request: RegisterVideoRequest):

    registry = VideoRegistry()

    try:

        return registry.register_video(
            request.model_dump()
        )

    except ValueError as error:

        raise HTTPException(
            status_code=400,
            detail=str(error)
        )


# ==========================================
# GET /registry/videos
# ==========================================

@app.get("/registry/videos")
def registry_videos(
    status: str | None = None,
    limit: int = 100
):

    registry = VideoRegistry()

    videos = registry.list_videos(
        status=status,
        limit=limit
    )

    return {
        "number_of_videos": len(videos),
        "videos": videos
    }


# ==========================================
# GET /registry/videos/{video_id}
# ==========================================

@app.get("/registry/videos/{video_id}")
def registry_video_details(video_id: str):

    registry = VideoRegistry()

    try:

        video = registry.get_video(video_id)

    except ValueError as error:

        raise HTTPException(
            status_code=400,
            detail=str(error)
        )

    if video is None:

        raise HTTPException(
            status_code=404,
            detail="Video nicht registriert."
        )

    return video


# ==========================================
# GET /registry/summary
# ==========================================

@app.get("/registry/summary")
def registry_summary():

    return VideoRegistry().get_summary()


# ==========================================
# PRODUKTIONSFREIGABE – KONFIGURATION
# ==========================================

MAX_DAILY_SOURCE_VIDEOS = 3

MIN_REQUIRED_BUDGET_USD = 0.10


# ==========================================
# RIGHTS REVIEW – REQUEST MODELL
# ==========================================

class RightsReviewRequest(BaseModel):

    approved: bool

    rights_verified: bool = False

    rights_notes: str = Field(
        min_length=10,
        max_length=5000
    )


# ==========================================
# POST /registry/videos/{video_id}/review
# ==========================================

@app.post("/registry/videos/{video_id}/review")
def review_video(
    video_id: str,
    request: RightsReviewRequest
):

    registry = VideoRegistry()

    try:

        registry.validate_video_id(video_id)

    except ValueError as error:

        raise HTTPException(
            status_code=400,
            detail=str(error)
        )

    if request.approved and not request.rights_verified:

        raise HTTPException(
            status_code=400,
            detail=(
                "Eine Produktionsfreigabe setzt "
                "geprüfte Nutzungsrechte voraus."
            )
        )

    notes = request.rights_notes.strip()

    if len(notes) < 10:

        raise HTTPException(
            status_code=400,
            detail="Bitte Rechteprüfung dokumentieren."
        )

    new_status = (
        "approved"
        if request.approved
        else "rejected"
    )

    with JOB_LOCK:

        with registry.connect() as connection:

            connection.execute("BEGIN IMMEDIATE")

            existing = connection.execute(
                """
                    SELECT *

                    FROM video_registry

                    WHERE video_id = ?
                """,
                (video_id,)
            ).fetchone()

            if existing is None:

                raise HTTPException(
                    status_code=404,
                    detail="Video nicht registriert."
                )

            if existing["status"] in [
                "queued",
                "running",
                "processed",
                "partial"
            ]:

                raise HTTPException(
                    status_code=409,
                    detail=(
                        "Video befindet sich bereits "
                        "in der Produktion oder wurde "
                        "bereits verarbeitet."
                    )
                )

            previous_job = registry.find_previous_job(
                video_id
            )

            if previous_job is not None:

                raise HTTPException(
                    status_code=409,
                    detail=(
                        "Für dieses Video existiert "
                        "bereits ein Produktionsauftrag."
                    )
                )

            connection.execute(
                """
                    UPDATE video_registry

                    SET

                        rights_verified = ?,

                        production_approved = ?,

                        rights_notes = ?,

                        status = ?,

                        updated_at = ?

                    WHERE video_id = ?
                """,
                (
                    int(request.rights_verified),
                    int(request.approved),
                    notes,
                    new_status,
                    current_time(),
                    video_id
                )
            )

    return {
        "success": True,
        "message": (
            "Video zur Produktion freigegeben."
            if request.approved
            else "Video abgelehnt."
        ),
        "video": registry.get_video(video_id)
    }


# ==========================================
# GET /registry/pending
# ==========================================

@app.get("/registry/pending")
def pending_videos():

    registry = VideoRegistry()

    videos = registry.list_videos(
        status="pending_rights_review",
        limit=100
    )

    return {
        "number_of_videos": len(videos),
        "videos": videos
    }


# ==========================================
# GET /registry/approved
# ==========================================

@app.get("/registry/approved")
def approved_videos():

    registry = VideoRegistry()

    candidates = registry.list_videos(
        status="approved",
        limit=100
    )

    videos = []

    for video in candidates:

        if not video["rights_verified"]:
            continue

        if not video["production_approved"]:
            continue

        previous_job = registry.find_previous_job(
            video["video_id"]
        )

        if previous_job is not None:
            continue

        videos.append(video)

    return {
        "number_of_videos": len(videos),
        "videos": videos
    }


# ==========================================
# GET /production/budget-check
# ==========================================

@app.get("/production/budget-check")
def production_budget_check():

    manager = BudgetManager()

    summary = manager.get_summary()

    daily_remaining = summary["daily"]["remaining"]

    monthly_remaining = summary["monthly"]["remaining"]

    available_budget = min(
        daily_remaining,
        monthly_remaining
    )

    from datetime import datetime
    from zoneinfo import ZoneInfo

    timezone = ZoneInfo("Europe/Berlin")

    today = datetime.now(timezone).date()

    daily_video_ids = set()

    registry = VideoRegistry()

    for job in get_all_jobs():

        if job.get("status") not in [
            "queued",
            "running",
            "completed",
            "partial",
            "failed",
            "interrupted"
        ]:

            continue

        request = job.get("request", {})

        source_url = request.get("url")

        if not source_url:
            continue

        try:

            created_at = datetime.fromisoformat(
                job["created_at"]
            )

            job_date = created_at.astimezone(
                timezone
            ).date()

        except (
            ValueError,
            TypeError,
            KeyError
        ):

            continue

        if job_date != today:
            continue

        from services.video_registry import (
            extract_video_id
        )

        video_id = extract_video_id(source_url)

        if video_id:

            daily_video_ids.add(video_id)

    daily_sources = len(daily_video_ids)

    remaining_sources = max(
        0,
        MAX_DAILY_SOURCE_VIDEOS - daily_sources
    )

    budget_allows_production = (
        available_budget
        >= MIN_REQUIRED_BUDGET_USD
    )

    daily_limit_allows_production = (
        remaining_sources > 0
    )

    production_allowed = (
        budget_allows_production
        and daily_limit_allows_production
    )

    reasons = []

    if not budget_allows_production:

        reasons.append(
            "Nicht ausreichend API-Budget verfügbar."
        )

    if not daily_limit_allows_production:

        reasons.append(
            "Tägliches Quellvideo-Limit erreicht."
        )

    return {

        "production_allowed": production_allowed,

        "daily_budget_remaining_usd": round(
            daily_remaining, 6
        ),

        "monthly_budget_remaining_usd": round(
            monthly_remaining, 6
        ),

        "available_budget_usd": round(
            available_budget, 6
        ),

        "minimum_required_budget_usd":
            MIN_REQUIRED_BUDGET_USD,

        "max_daily_source_videos":
            MAX_DAILY_SOURCE_VIDEOS,

        "daily_source_videos":
            daily_sources,

        "remaining_source_videos":
            remaining_sources,

        "estimated_possible_new_sources": min(

            remaining_sources,

            int(
                available_budget
                / MIN_REQUIRED_BUDGET_USD
            )
        ),

        "approved_videos": approved_videos()[
            "number_of_videos"
        ],

        "reasons": reasons
    }

# ==========================================
# AUTOMATISIERTE PRODUKTIONSKONTROLLE
# ==========================================

from services.video_registry import extract_video_id


class AutomatedProductionRequest(BaseModel):

    video_id: str = Field(
        min_length=11,
        max_length=11,
        pattern=r"^[A-Za-z0-9_-]{11}$"
    )

    clips: int = Field(
        default=3,
        ge=1,
        le=3
    )


# ==========================================
# REGISTRY STATUS SYNCHRONISIEREN
# ==========================================

def synchronize_registry():

    registry = VideoRegistry()

    status_mapping = {
        "queued": "queued",
        "running": "running",
        "completed": "processed",
        "partial": "partial",
        "failed": "failed",
        "interrupted": "interrupted"
    }

    with JOB_LOCK:

        jobs = get_all_jobs()

        with registry.connect() as connection:

            connection.execute("BEGIN IMMEDIATE")

            for job in reversed(jobs):

                request = job.get("request", {})

                video_id = extract_video_id(
                    request.get("url")
                )

                if not video_id:
                    continue

                job_status = job.get("status")

                registry_status = status_mapping.get(
                    job_status
                )

                if registry_status is None:
                    continue

                existing = connection.execute(
                    """
                    SELECT *

                    FROM video_registry

                    WHERE video_id = ?
                    """,
                    (video_id,)
                ).fetchone()

                if existing is None:
                    continue

                if existing["status"] == "rejected":
                    continue

                if (
                    existing["status"] == "processed"
                    and registry_status != "processed"
                ):
                    continue

                if (
                    existing["status"] == "approved"
                    and registry_status in [
                        "failed",
                        "interrupted"
                    ]
                    and existing["job_id"] != job["job_id"]
                ):
                    continue

                connection.execute(
                    """
                    UPDATE video_registry

                    SET

                        status = ?,
                        project_name = ?,
                        job_id = ?,
                        processed_at = ?,
                        error = ?,
                        updated_at = ?

                    WHERE video_id = ?
                    """,
                    (
                        registry_status,
                        job.get("project"),
                        job["job_id"],
                        (
                            job.get("finished_at")
                            if job_status in [
                                "completed",
                                "partial"
                            ]
                            else None
                        ),
                        job.get("error"),
                        current_time(),
                        video_id
                    )
                )

    return registry.get_summary()


# ==========================================
# AUTOMATISCHE STATUSAKTUALISIERUNG
# ==========================================

_original_execute_job = execute_job


def execute_job(job_id):

    try:

        _original_execute_job(job_id)

    finally:

        try:

            synchronize_registry()

        except Exception as error:

            print(
                "Registry-Synchronisierung "
                f"fehlgeschlagen: {error}"
            )


# ==========================================
# POST /registry/sync
# ==========================================

@app.post("/registry/sync")
def sync_registry_endpoint():

    return {
        "success": True,
        **synchronize_registry()
    }


# ==========================================
# POST /production/start
# ==========================================

@app.post(
    "/production/start",
    status_code=202
)
def start_automated_production(
    request: AutomatedProductionRequest
):

    registry = VideoRegistry()

    video_id = request.video_id

    with JOB_LOCK:

        synchronize_registry()

        video = registry.get_video(video_id)

        if video is None:

            raise HTTPException(
                status_code=404,
                detail="Video nicht registriert."
            )

        # ==================================
        # NUTZUNGSRECHTE PRÜFEN
        # ==================================

        if not video["rights_verified"]:

            raise HTTPException(
                status_code=403,
                detail="Nutzungsrechte nicht geprüft."
            )

        if not video["production_approved"]:

            raise HTTPException(
                status_code=403,
                detail="Produktion nicht freigegeben."
            )

        # ==================================
        # DUPLIKATE VERHINDERN
        # ==================================

        previous_job = registry.find_previous_job(
            video_id
        )

        if previous_job is not None:

            raise HTTPException(
                status_code=409,
                detail={
                    "message": (
                        "Produktionsauftrag "
                        "bereits vorhanden."
                    ),
                    "job_id": previous_job["job_id"],
                    "status": previous_job["status"]
                }
            )

        if video["status"] != "approved":

            raise HTTPException(
                status_code=409,
                detail=(
                    "Video besitzt keinen gültigen "
                    "Freigabestatus."
                )
            )

        # ==================================
        # PARALLELE PRODUKTION VERHINDERN
        # ==================================

        if count_active_jobs() > 0:

            raise HTTPException(
                status_code=409,
                detail=(
                    "Eine Videoproduktion "
                    "ist bereits aktiv."
                )
            )

        # ==================================
        # BUDGET UND TAGESLIMIT PRÜFEN
        # ==================================

        budget = production_budget_check()

        if not budget["production_allowed"]:

            raise HTTPException(
                status_code=429,
                detail={
                    "message": (
                        "Produktion aufgrund "
                        "des Budgets blockiert."
                    ),
                    "reasons": budget["reasons"]
                }
            )

        # ==================================
        # KANONISCHE YOUTUBE URL
        # ==================================

        canonical_url = (
            "https://www.youtube.com/watch?v="
            + video_id
        )

        # ==================================
        # PRODUKTION STARTEN
        # ==================================

        result = generate(
            GenerateRequest(
                url=canonical_url,
                clips=request.clips,
                force_ai=False,
                force_render=False
            )
        )

        job_id = result["job_id"]

        # ==================================
        # REGISTRY AKTUALISIEREN
        # ==================================

        with registry.connect() as connection:

            connection.execute(
                """
                UPDATE video_registry

                SET

                    status = ?,
                    job_id = ?,
                    updated_at = ?,
                    error = NULL

                WHERE video_id = ?
                """,
                (
                    "queued",
                    job_id,
                    current_time(),
                    video_id
                )
            )

        return {
            **result,
            "video_id": video_id,
            "title": video["title"],
            "research_score": video["research_score"],
            "automated": True
        }



# ============================================================
# AI CLIP FACTORY - PUBLISHING API
# ============================================================

from typing import Optional, Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field

from services.publishing_registry import PublishingRegistry


# ============================================================
# REQUEST MODELS
# ============================================================

class PublishingRegisterRequest(BaseModel):
    project_name: str = Field(min_length=1, max_length=200)
    clip_id: int = Field(ge=1)
    platform: Literal["youtube", "instagram", "tiktok"]


class PublishingReviewRequest(BaseModel):
    project_name: str = Field(min_length=1, max_length=200)
    clip_id: int = Field(ge=1)
    platform: Literal["youtube", "instagram", "tiktok"]

    approved: bool
    rights_verified: bool = False

    rights_notes: str = Field(
        min_length=10,
        max_length=5000
    )


class PublishingReserveRequest(BaseModel):
    project_name: str = Field(min_length=1, max_length=200)
    clip_id: int = Field(ge=1)
    platform: Literal["youtube", "instagram", "tiktok"]

    signature: str = Field(
        min_length=1,
        max_length=200
    )


class PublishingCompleteRequest(BaseModel):
    reservation_id: str = Field(
        min_length=1,
        max_length=200
    )

    platform_video_id: str = Field(
        min_length=1,
        max_length=500
    )

    platform_url: Optional[str] = None

    privacy_status: Literal[
        "private",
        "unlisted",
        "public"
    ] = "private"


class PublishingFailRequest(BaseModel):
    reservation_id: str = Field(
        min_length=1,
        max_length=200
    )

    error: str = Field(
        min_length=1,
        max_length=5000
    )


# ============================================================
# HELPERS
# ============================================================

def get_publishing_clip_metadata(project_name, clip_id):

    project = project_details(project_name)

    if not isinstance(project, dict):
        raise HTTPException(
            status_code=500,
            detail="Projektmetadaten konnten nicht gelesen werden."
        )

    if project.get("status") != "completed":
        raise HTTPException(
            status_code=409,
            detail="Videoprojekt ist nicht vollständig abgeschlossen."
        )

    clips = project.get("clips", [])

    for clip in clips:

        if clip.get("edit_id") != clip_id:
            continue

        if not clip.get("signature"):
            raise HTTPException(
                status_code=409,
                detail="Clip besitzt keine gültige Signatur."
            )

        return clip

    raise HTTPException(
        status_code=404,
        detail="Clip wurde im Projekt nicht gefunden."
    )


# ============================================================
# REGISTER CLIP
# ============================================================

@app.post("/publishing/register")
def register_publishing_clip(
    request: PublishingRegisterRequest
):
    registry = PublishingRegistry()

    clip = get_publishing_clip_metadata(
        request.project_name,
        request.clip_id
    )

    try:

        return registry.register_clip(
            project_name=request.project_name,
            clip_id=request.clip_id,
            signature=clip["signature"],
            platform=request.platform,
            title=clip.get("title", ""),
            caption=clip.get(
                "publishing_caption",
                clip.get("caption", "")
            )
        )

    except ValueError as error:

        raise HTTPException(
            status_code=400,
            detail=str(error)
        )


# ============================================================
# REVIEW CLIP
# ============================================================

@app.post("/publishing/review")
def review_publishing_clip(
    request: PublishingReviewRequest
):
    registry = PublishingRegistry()

    existing = registry.get_clip(
        request.project_name,
        request.clip_id,
        request.platform
    )

    if existing is None:
        raise HTTPException(
            status_code=404,
            detail="Clip ist noch nicht registriert."
        )

    if request.approved:

        clip = get_publishing_clip_metadata(
            request.project_name,
            request.clip_id
        )

        if existing["signature"] != clip["signature"]:

            raise HTTPException(
                status_code=409,
                detail="Clip-Version wurde verändert."
            )

    try:

        return registry.review_clip(
            project_name=request.project_name,
            clip_id=request.clip_id,
            platform=request.platform,
            approved=request.approved,
            rights_verified=request.rights_verified,
            rights_notes=request.rights_notes
        )

    except ValueError as error:

        raise HTTPException(
            status_code=400,
            detail=str(error)
        )


# ============================================================
# RESERVE UPLOAD
# ============================================================

@app.post("/publishing/reserve")
def reserve_publishing_upload(
    request: PublishingReserveRequest
):
    registry = PublishingRegistry()

    clip = get_publishing_clip_metadata(
        request.project_name,
        request.clip_id
    )

    if clip["signature"] != request.signature:

        return {
            "upload_allowed": False,
            "reason": "current_signature_mismatch"
        }

    try:

        return registry.reserve_upload(
            project_name=request.project_name,
            clip_id=request.clip_id,
            signature=request.signature,
            platform=request.platform
        )

    except ValueError as error:

        raise HTTPException(
            status_code=400,
            detail=str(error)
        )


# ============================================================
# COMPLETE UPLOAD
# ============================================================

@app.post("/publishing/complete")
def complete_publishing_upload(
    request: PublishingCompleteRequest
):
    registry = PublishingRegistry()

    try:

        return registry.complete_upload(
            reservation_id=request.reservation_id,
            platform_video_id=request.platform_video_id,
            platform_url=request.platform_url,
            privacy_status=request.privacy_status
        )

    except ValueError as error:

        raise HTTPException(
            status_code=400,
            detail=str(error)
        )


# ============================================================
# FAILED OR UNCERTAIN UPLOAD
# ============================================================

@app.post("/publishing/fail")
def fail_publishing_upload(
    request: PublishingFailRequest
):
    registry = PublishingRegistry()

    try:

        return registry.fail_upload(
            reservation_id=request.reservation_id,
            error=request.error
        )

    except ValueError as error:

        raise HTTPException(
            status_code=400,
            detail=str(error)
        )


# ============================================================
# LIST PUBLISHING CLIPS
# ============================================================

@app.get("/publishing/clips")
def list_publishing_clips(
    platform: Optional[
        Literal["youtube", "instagram", "tiktok"]
    ] = None,
    status: Optional[str] = None,
    limit: int = 100
):
    registry = PublishingRegistry()

    clips = registry.list_clips(
        platform=platform,
        status=status,
        limit=limit
    )

    return {
        "number_of_clips": len(clips),
        "clips": clips
    }


# ============================================================
# PUBLISHING SUMMARY
# ============================================================

@app.get("/publishing/summary")
def publishing_summary():

    registry = PublishingRegistry()

    return registry.get_summary()



# ============================================================
# AI CLIP FACTORY - INSTAGRAM PUBLISHING
# ============================================================

from services.instagram_publisher import (
    InstagramPublisher,
    InstagramAPIError
)


INSTAGRAM_UPLOAD_LOCK = threading.Lock()


# ============================================================
# INSTAGRAM UPLOAD REQUEST
# ============================================================

class InstagramUploadRequest(BaseModel):

    project_name: str = Field(
        min_length=1,
        max_length=200
    )

    clip_id: int = Field(
        ge=1
    )


# ============================================================
# INSTAGRAM CONNECTION TEST
# ============================================================

@app.get("/publishing/instagram/test")
def test_instagram_connection():

    try:

        publisher = InstagramPublisher()

        return publisher.test_connection()

    except InstagramAPIError as error:

        raise HTTPException(
            status_code=502,
            detail=str(error)
        )


# ============================================================
# INSTAGRAM PUBLISHING LIMIT
# ============================================================

@app.get("/publishing/instagram/limit")
def instagram_publishing_limit():

    try:

        publisher = InstagramPublisher()

        return publisher.get_publishing_limit()

    except InstagramAPIError as error:

        raise HTTPException(
            status_code=502,
            detail=str(error)
        )


# ============================================================
# DIRECT INSTAGRAM REEL UPLOAD
# ============================================================

@app.post("/publishing/instagram/upload")
def upload_instagram_reel(
    request: InstagramUploadRequest
):

    # Maximal ein gleichzeitiger Instagram-Upload
    # innerhalb dieses API-Prozesses.

    if not INSTAGRAM_UPLOAD_LOCK.acquire(
        blocking=False
    ):

        raise HTTPException(
            status_code=409,
            detail=(
                "Ein Instagram-Upload "
                "ist bereits aktiv."
            )
        )

    try:

        return execute_instagram_upload(
            request
        )

    finally:

        INSTAGRAM_UPLOAD_LOCK.release()


# ============================================================
# INSTAGRAM UPLOAD EXECUTION
# ============================================================

def execute_instagram_upload(
    request: InstagramUploadRequest
):

    started_at = time.monotonic()

    registry = PublishingRegistry()

    project_name = request.project_name

    clip_id = request.clip_id

    platform = "instagram"

    # ========================================================
    # 1. CLIP METADATA LADEN
    # ========================================================

    clip = get_publishing_clip_metadata(
        project_name,
        clip_id
    )

    signature = clip["signature"]

    title = clip.get(
        "title",
        ""
    )

    caption = clip.get(
        "publishing_caption"
    ) or clip.get(
        "caption"
    ) or title or ""

    # ========================================================
    # 2. LOKALE VIDEODATEI PRÜFEN
    # ========================================================

    folder = get_project_folder(
        project_name
    )

    video_path = (
        folder / f"clip_{clip_id:02d}.mp4"
    ).resolve()

    if video_path.parent != folder:

        raise HTTPException(
            status_code=400,
            detail="Ungültiger Videopfad."
        )

    if not video_path.is_file():

        raise HTTPException(
            status_code=404,
            detail="Lokale Videodatei nicht gefunden."
        )

    # ========================================================
    # 3. CLIP FÜR INSTAGRAM REGISTRIEREN
    # ========================================================

    registration = registry.register_clip(
        project_name=project_name,
        clip_id=clip_id,
        signature=signature,
        platform=platform,
        title=title,
        caption=caption
    )

    if not registration.get("success"):

        return {
            "success": False,
            "published": False,
            "upload_allowed": False,
            "platform": platform,
            "reason": registration.get(
                "reason",
                "registration_failed"
            ),
            "clip": registration.get("clip")
        }

    registered_clip = registration["clip"]

    # ========================================================
    # 4. DUPLIKATSCHUTZ
    # ========================================================

    if registered_clip["status"] in (
        "reserved",
        "uploaded",
        "published",
        "upload_uncertain"
    ):

        return {
            "success": False,
            "published": (
                registered_clip["status"]
                == "published"
            ),
            "upload_allowed": False,
            "platform": platform,
            "reason": registered_clip["status"],
            "platform_video_id": registered_clip.get(
                "platform_video_id"
            ),
            "platform_url": registered_clip.get(
                "platform_url"
            )
        }

    # ========================================================
    # 5. NUTZUNGSRECHTE UND FREIGABE
    # ========================================================

    if not registered_clip["rights_verified"]:

        return {
            "success": False,
            "published": False,
            "upload_allowed": False,
            "platform": platform,
            "reason": "rights_not_verified",
            "message": (
                "Nutzungsrechte für Instagram "
                "wurden noch nicht geprüft."
            )
        }

    if not registered_clip["publishing_approved"]:

        return {
            "success": False,
            "published": False,
            "upload_allowed": False,
            "platform": platform,
            "reason": "publishing_not_approved"
        }

    # ========================================================
    # 6. INSTAGRAM API UND LIMIT PRÜFEN
    # ========================================================

    try:

        publisher = InstagramPublisher()

        publisher.validate_video(
            video_path
        )

        account = publisher.get_account_info()

        if str(account.get("id")) != publisher.account_id:

            raise InstagramAPIError(
                "Instagram Account ID stimmt nicht überein."
            )

        quota = publisher.get_publishing_limit()

        quota_data = quota.get("data", [])

        if not quota_data:

            raise InstagramAPIError(
                "Veröffentlichungslimit "
                "konnte nicht ermittelt werden."
            )

        quota_info = quota_data[0]

        quota_usage = quota_info.get(
            "quota_usage"
        )

        quota_total = quota_info.get(
            "config",
            {}
        ).get("quota_total")

        if (
            not isinstance(quota_usage, int)
            or not isinstance(quota_total, int)
            or quota_usage < 0
            or quota_total <= 0
        ):

            raise InstagramAPIError(
                "Ungültige Angaben zum "
                "Veröffentlichungslimit."
            )

        if quota_usage >= quota_total:

            return {
                "success": False,
                "published": False,
                "upload_allowed": False,
                "platform": platform,
                "reason": "instagram_quota_exceeded",
                "quota_usage": quota_usage,
                "quota_total": quota_total
            }

    except InstagramAPIError as error:

        raise HTTPException(
            status_code=502,
            detail=str(error)
        )

    # ========================================================
    # 7. AKTUELLE CLIP-VERSION ERNEUT PRÜFEN
    # ========================================================

    current_clip = get_publishing_clip_metadata(
        project_name,
        clip_id
    )

    if current_clip["signature"] != signature:

        return {
            "success": False,
            "published": False,
            "upload_allowed": False,
            "platform": platform,
            "reason": "current_signature_mismatch"
        }

    # ========================================================
    # 8. UPLOAD RESERVIEREN
    # ========================================================

    reservation = registry.reserve_upload(
        project_name=project_name,
        clip_id=clip_id,
        signature=signature,
        platform=platform
    )

    if not reservation.get("upload_allowed"):

        return {
            "success": False,
            "published": False,
            "platform": platform,
            **reservation
        }

    reservation_id = reservation[
        "reservation_id"
    ]

    caption = reservation.get(
        "caption"
    ) or ""

    container_id = None

    media_id = None

    platform_url = None

    stage = "create_container"

    # ========================================================
    # 9. UPLOAD UND VERÖFFENTLICHUNG
    # ========================================================

    try:

        print()
        print("=" * 60)
        print("AI CLIP FACTORY - INSTAGRAM UPLOAD")
        print("=" * 60)
        print(f"Projekt: {project_name}")
        print(f"Clip: {clip_id}")
        print(f"Reservierung: {reservation_id}")
        print(f"Datei: {video_path.name}")

        # ----------------------------------------------------
        # MEDIA CONTAINER ERSTELLEN
        # ----------------------------------------------------

        container = publisher.create_reel_container(
            caption=caption,
            share_to_feed=True
        )

        container_id = container["container_id"]

        print(
            f"Instagram Container: {container_id}"
        )

        # ----------------------------------------------------
        # LOKALE MP4 ÜBERTRAGEN
        # ----------------------------------------------------

        try:

            publisher.upload_video(
                upload_uri=container["upload_uri"],
                video_path=video_path
            )

            print("Video erfolgreich übertragen.")

        except InstagramAPIError as upload_error:

            print(
                "Upload meldet einen Fehler. "
                "Überprüfe bestehenden Instagram Container."
            )

            container_status = publisher.get_container_status(
                container_id
            )

            status_code = container_status.get(
                "status_code"
            )

            print(
                f"Instagram Container Status: {status_code}"
            )

            if status_code not in (
                    "FINISHED",
                    "IN_PROGRESS"
            ):
                raise upload_error

            print(
                "Instagram verarbeitet das Video bereits "
                "oder hat die Verarbeitung abgeschlossen. "
                "Kein erneuter Upload erforderlich."
            )

        # ----------------------------------------------------
        # VERARBEITUNG ABWARTEN
        # ----------------------------------------------------

        stage = "processing"

        publisher.wait_until_ready(
            container_id=container_id,
            timeout_seconds=600,
            poll_interval=60
        )

        # ----------------------------------------------------
        # CLIP-SIGNATUR VOR VERÖFFENTLICHUNG PRÜFEN
        # ----------------------------------------------------

        stage = "final_validation"

        final_clip = get_publishing_clip_metadata(
            project_name,
            clip_id
        )

        if final_clip["signature"] != signature:

            raise InstagramAPIError(
                "Clip-Version wurde während "
                "des Uploads verändert."
            )

        # ----------------------------------------------------
        # REEL DIREKT VERÖFFENTLICHEN
        # ----------------------------------------------------

        stage = "publish"

        published = publisher.publish_reel(
            container_id=container_id,
            confirm_publication=True
        )

        media_id = published[
            "platform_video_id"
        ]

        print(
            f"Instagram Reel veröffentlicht: {media_id}"
        )

        # ----------------------------------------------------
        # PERMALINK ABRUFEN
        # ----------------------------------------------------

        stage = "get_permalink"

        warning = None

        try:

            media_info = publisher.get_media_info(
                media_id
            )

            platform_url = media_info.get(
                "permalink"
            )

            if not platform_url:

                warning = (
                    "Reel veröffentlicht, "
                    "Permalink noch nicht verfügbar."
                )

        except Exception:

            # Ein fehlender Permalink darf nicht
            # zu einem erneuten Upload führen.

            warning = (
                "Reel veröffentlicht, "
                "Permalink konnte nicht abgerufen werden."
            )

        # ----------------------------------------------------
        # ERGEBNIS IN SQLITE SPEICHERN
        # ----------------------------------------------------

        stage = "save_result"

        database_result = registry.complete_upload(
            reservation_id=reservation_id,
            platform_video_id=str(media_id),
            platform_url=platform_url,
            privacy_status="public"
        )

        # ----------------------------------------------------
        # ERFOLGREICHE API-ANTWORT
        # ----------------------------------------------------

        return {
            "success": True,
            "published": True,
            "upload_allowed": True,
            "platform": platform,
            "project_name": project_name,
            "clip_id": clip_id,
            "title": title,
            "container_id": container_id,
            "platform_video_id": str(media_id),
            "platform_url": platform_url,
            "privacy_status": "public",
            "reservation_id": reservation_id,
            "runtime_seconds": round(
                time.monotonic() - started_at,
                2
            ),
            "warning": warning,
            "database_result": database_result
        }

    # ========================================================
    # 10. FEHLERBEHANDLUNG
    # ========================================================

    except Exception as error:

        # Keine Zugangsdaten in Fehlermeldungen speichern.

        if isinstance(error, InstagramAPIError):

            safe_error = str(error)

        else:

            safe_error = (
                f"Interner Fehler: "
                f"{type(error).__name__}"
            )

        safe_error = safe_error.replace(
            publisher.access_token,
            "[REDACTED]"
        )

        error_message = (
            f"Stage: {stage} | "
            f"Container: {container_id} | "
            f"Media ID: {media_id} | "
            f"Error: {safe_error}"
        )

        registry_error_saved = False

        try:

            registry.fail_upload(
                reservation_id=reservation_id,
                error=error_message
            )

            registry_error_saved = True

        except Exception:

            # Reservierung nicht automatisch
            # zurücksetzen oder erneut hochladen.

            print(
                "Upload-Fehler konnte nicht "
                "in SQLite gespeichert werden."
            )

        print(error_message)

        raise HTTPException(
            status_code=502,
            detail={
                "success": False,
                "platform": platform,
                "project_name": project_name,
                "clip_id": clip_id,
                "stage": stage,
                "container_id": container_id,
                "platform_video_id": media_id,
                "reservation_id": reservation_id,
                "publication_confirmed": (
                    media_id is not None
                ),
                "registry_error_saved": (
                    registry_error_saved
                ),
                "manual_review_required": True,
                "retry_allowed": False,
                "error": safe_error
            }
        )


# ============================================================
# INSTAGRAM UPLOAD RECOVERY
# ============================================================

class InstagramRecoveryRequest(BaseModel):

    project_name: str = Field(
        min_length=1,
        max_length=200
    )

    clip_id: int = Field(ge=1)

    container_id: str = Field(
        pattern=r"^[0-9]+$",
        max_length=100
    )

    rights_notes: str = Field(
        min_length=10,
        max_length=5000
    )

    confirm_publication: bool = False


@app.post("/publishing/instagram/recover")
def recover_instagram_upload(
    request: InstagramRecoveryRequest
):

    if not INSTAGRAM_UPLOAD_LOCK.acquire(
        blocking=False
    ):

        raise HTTPException(
            status_code=409,
            detail="Ein Instagram-Upload ist bereits aktiv."
        )

    try:

        return execute_instagram_recovery(request)

    finally:

        INSTAGRAM_UPLOAD_LOCK.release()


def execute_instagram_recovery(
    request: InstagramRecoveryRequest
):

    started_at = time.monotonic()

    if not request.confirm_publication:

        raise HTTPException(
            status_code=400,
            detail="Veröffentlichung nicht bestätigt."
        )

    notes = request.rights_notes.strip()

    # Keine offensichtlichen Platzhalter akzeptieren.

    invalid_notes = (
        "platzhalter",
        "hier tatsächlichen",
        "hier deinen",
        "dein tatsächlicher",
        "eintragen"
    )

    if len(notes) < 10 or any(
        value in notes.lower()
        for value in invalid_notes
    ):

        raise HTTPException(
            status_code=400,
            detail="Bitte tatsächlichen Rechtenachweis hinterlegen."
        )

    registry = PublishingRegistry()

    # ========================================================
    # 1. REGISTRIERTEN CLIP LADEN
    # ========================================================

    clip = registry.get_clip(
        request.project_name,
        request.clip_id,
        "instagram"
    )

    if clip is None:

        raise HTTPException(
            status_code=404,
            detail="Instagram-Clip nicht registriert."
        )

    if clip["status"] == "published":

        return {
            "success": True,
            "already_published": True,
            "platform_video_id": clip["platform_video_id"],
            "platform_url": clip["platform_url"]
        }

    if clip["status"] != "upload_uncertain":

        raise HTTPException(
            status_code=409,
            detail="Clip besitzt keinen Recovery-Status."
        )

    if not clip["rights_verified"] or not clip["publishing_approved"]:

        raise HTTPException(
            status_code=403,
            detail="Veröffentlichungsfreigabe fehlt."
        )

    reservation_id = clip["reservation_id"]

    if not reservation_id:

        raise HTTPException(
            status_code=409,
            detail="Upload-Reservierung fehlt."
        )

    # ========================================================
    # 2. CONTAINER-ZUORDNUNG PRÜFEN
    # ========================================================

    previous_error = clip.get("error") or ""

    container_match = re.search(
        r"Container:\s*(\d+)(?:\s*\||$)",
        previous_error
    )

    if (
        container_match is None
        or container_match.group(1) != request.container_id
    ):

        raise HTTPException(
            status_code=409,
            detail=(
                "Container stimmt nicht mit der "
                "gespeicherten Reservierung überein."
            )
        )

    # Keine automatische Wiederherstellung,
    # wenn die Veröffentlichung bereits versucht wurde.

    if not previous_error.startswith(
        ("Stage: upload_video |", "Stage: processing |")
    ):

        raise HTTPException(
            status_code=409,
            detail="Manuelle Überprüfung erforderlich."
        )

    # ========================================================
    # 3. CLIP-SIGNATUR PRÜFEN
    # ========================================================

    metadata = get_publishing_clip_metadata(
        request.project_name,
        request.clip_id
    )

    if metadata["signature"] != clip["signature"]:

        raise HTTPException(
            status_code=409,
            detail="Clip-Version wurde verändert."
        )

    # ========================================================
    # 4. INSTAGRAM CONTAINER PRÜFEN
    # ========================================================

    try:

        publisher = InstagramPublisher()

        container = publisher.get_container_status(
            request.container_id
        )

    except InstagramAPIError as error:

        raise HTTPException(
            status_code=502,
            detail=str(error)
        )

    status = container.get("status_code")

    if status != "FINISHED":

        raise HTTPException(
            status_code=409,
            detail={
                "message": "Container nicht veröffentlichbar.",
                "container_status": status
            }
        )

    # ========================================================
    # 5. RECHTENACHWEIS AKTUALISIEREN
    #    UND RECOVERY ATOMAR RESERVIEREN
    # ========================================================

    with registry.connect() as connection:

        connection.execute("BEGIN IMMEDIATE")

        result = connection.execute(
            """
            UPDATE publishing_registry

            SET rights_notes = ?,
                status = 'reserved',
                error = ?,
                updated_at = ?

            WHERE reservation_id = ?
              AND platform = 'instagram'
              AND status = 'upload_uncertain'
              AND rights_verified = 1
              AND publishing_approved = 1
              AND signature = ?
              AND error = ?
            """,
            (
                notes,
                (
                    "Stage: recovery_publish | "
                    f"Container: {request.container_id}"
                ),
                current_time(),
                reservation_id,
                clip["signature"],
                previous_error
            )
        )

        if result.rowcount != 1:

            raise HTTPException(
                status_code=409,
                detail="Reservierung wurde zwischenzeitlich verändert."
            )

    # ========================================================
    # 6. BESTEHENDEN CONTAINER VERÖFFENTLICHEN
    # ========================================================

    media_id = None
    platform_url = None
    warning = None

    try:

        published = publisher.publish_reel(
            container_id=request.container_id,
            confirm_publication=True
        )

        media_id = published["platform_video_id"]

        # Media-ID sofort speichern.

        registry.complete_upload(
            reservation_id=reservation_id,
            platform_video_id=str(media_id),
            platform_url=None,
            privacy_status="public"
        )

    except Exception as error:

        safe_error = (
            str(error)
            if isinstance(error, InstagramAPIError)
            else type(error).__name__
        )

        safe_error = safe_error.replace(
            publisher.access_token,
            "[REDACTED]"
        )

        try:

            registry.fail_upload(
                reservation_id=reservation_id,
                error=(
                    "Stage: recovery_publish | "
                    f"Container: {request.container_id} | "
                    f"Media ID: {media_id} | "
                    f"Error: {safe_error}"
                )
            )

        except Exception:

            pass

        raise HTTPException(
            status_code=502,
            detail={
                "success": False,
                "container_id": request.container_id,
                "platform_video_id": media_id,
                "manual_review_required": True,
                "retry_allowed": False,
                "error": safe_error
            }
        )

    # ========================================================
    # 7. INSTAGRAM PERMALINK SPEICHERN
    # ========================================================

    try:

        media_info = publisher.get_media_info(
            media_id
        )

        platform_url = media_info.get("permalink")

        if platform_url:

            with registry.connect() as connection:

                connection.execute(
                    """
                    UPDATE publishing_registry

                    SET platform_url = ?,
                        updated_at = ?

                    WHERE reservation_id = ?
                      AND platform_video_id = ?
                      AND status = 'published'
                    """,
                    (
                        platform_url,
                        current_time(),
                        reservation_id,
                        str(media_id)
                    )
                )

        else:

            warning = "Permalink noch nicht verfügbar."

    except Exception:

        warning = (
            "Reel veröffentlicht, "
            "Permalink konnte nicht gespeichert werden."
        )

    # ========================================================
    # 8. ERGEBNIS ZURÜCKGEBEN
    # ========================================================

    return {
        "success": True,
        "published": True,
        "recovered": True,
        "platform": "instagram",
        "project_name": request.project_name,
        "clip_id": request.clip_id,
        "container_id": request.container_id,
        "platform_video_id": str(media_id),
        "platform_url": platform_url,
        "privacy_status": "public",
        "reservation_id": reservation_id,
        "video_uploaded_again": False,
        "runtime_seconds": round(
            time.monotonic() - started_at,
            2
        ),
        "warning": warning
    }