import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time

from datetime import datetime
from pathlib import Path


# ==========================================
# PROJEKTPFADE
# ==========================================

BASE_DIR = Path(__file__).resolve().parent

INPUT_DIR = BASE_DIR / "videos" / "input"
OUTPUT_DIR = BASE_DIR / "videos" / "output"

TRANSCRIPT_DIR = BASE_DIR / "transcripts"
HIGHLIGHT_DIR = BASE_DIR / "highlights"
EDIT_PLAN_DIR = BASE_DIR / "edit_plans"

RUN_DIR = BASE_DIR / "pipeline_runs"

sys.path.insert(0, str(BASE_DIR))


# ==========================================
# KONFIGURATION
# ==========================================

DEFAULT_CLIPS = 3
MAX_CLIPS = 3

REFRAMING_MODE = "blur"
SHOW_TITLE = True

PIPELINE_VERSION = "1.1"

# Die Rendering-Einstellungen sind unverändert.
# Dadurch bleibt der bisherige Cache kompatibel.

CACHE_VERSION = "1.0"


# ==========================================
# BESTEHENDE SERVICES
# ==========================================

from main import transcribe_video

from agents.highlight_agent import analyze_transcript

from agents.creative_editor_agent import create_edit_plans

from services.creative_video_editor import (
    render_creative_edit,
    get_video_info
)

from services.smart_reframing import render_vertical_video

from services.subtitle_service import (
    extract_words,
    process_clip
)


# ==========================================
# HILFSFUNKTIONEN
# ==========================================

def load_json(path):

    with open(path, "r", encoding="utf-8") as file:
        return json.load(file)


def save_json(path, data):

    path = Path(path)

    path.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    temporary_path = path.with_suffix(".tmp.json")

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


def print_header(title):

    print("\n===================================")
    print(title)
    print("===================================")


def prepare_directories():

    for directory in [
        INPUT_DIR,
        OUTPUT_DIR,
        TRANSCRIPT_DIR,
        HIGHLIGHT_DIR,
        EDIT_PLAN_DIR,
        RUN_DIR
    ]:

        directory.mkdir(
            parents=True,
            exist_ok=True
        )


def sanitize_name(name):

    name = re.sub(
        r"[^a-zA-Z0-9_-]",
        "_",
        name
    )

    return name.strip("_")[:60] or "video"


def file_hash(path):

    digest = hashlib.sha256()

    with open(path, "rb") as file:

        while True:

            chunk = file.read(1024 * 1024)

            if not chunk:
                break

            digest.update(chunk)

    return digest.hexdigest()


def data_hash(data):

    serialized = json.dumps(
        data,
        sort_keys=True,
        ensure_ascii=False
    )

    return hashlib.sha256(
        serialized.encode("utf-8")
    ).hexdigest()


def get_api_cost(data):

    cost = data.get(
        "statistics",
        {}
    ).get("estimated_cost_usd")

    if cost is None:

        cost = data.get(
            "estimated_cost_usd"
        )

    return float(cost) if cost is not None else None


def verify_dependencies():

    for executable in ["ffmpeg", "ffprobe"]:

        if shutil.which(executable) is None:

            raise RuntimeError(
                f"{executable} wurde nicht gefunden."
            )


def is_valid_video(path, vertical=False):

    path = Path(path)

    if not path.is_file():
        return False

    if path.stat().st_size == 0:
        return False

    try:

        info = get_video_info(path)

        if info["duration"] <= 0:
            return False

        if vertical:

            return (
                info["width"] == 1080
                and info["height"] == 1920
            )

        return True

    except Exception:

        return False


# ==========================================
# PIPELINE STATISTIKEN
# ==========================================

class PipelineStatistics:

    def __init__(self):

        self.start_time = time.time()
        self.steps = []
        self.api_cost = 0.0
        self.unknown_cost_steps = []

    def add_step(
        self,
        name,
        status,
        runtime=0.0,
        cost=0.0
    ):

        if cost is None:

            self.unknown_cost_steps.append(name)

        else:

            self.api_cost += cost

        self.steps.append({
            "step": name,
            "status": status,
            "runtime_seconds": round(runtime, 2),
            "additional_api_cost_usd": cost
        })

    def summary(self):

        return {
            "runtime_seconds": round(
                time.time() - self.start_time,
                2
            ),
            "estimated_api_cost_usd": round(
                self.api_cost,
                6
            ),
            "unknown_cost_steps": self.unknown_cost_steps,
            "cost_estimate_complete": (
                not self.unknown_cost_steps
            ),
            "steps": self.steps
        }


# ==========================================
# VIDEOIMPORT
# ==========================================

def download_video(url):

    url_hash = hashlib.sha256(
        url.encode("utf-8")
    ).hexdigest()[:12]

    project_name = f"youtube_{url_hash}"

    video_path = INPUT_DIR / f"{project_name}.mp4"

    if video_path.exists():

        if not is_valid_video(video_path):

            raise RuntimeError(
                "Vorhandene Quelldatei ist ungültig."
            )

        print("Video bereits heruntergeladen.")

        return video_path, True

    print("Lade Video herunter ...")

    command = [
        sys.executable,
        "-m", "yt_dlp",
        "--no-playlist",
        "-f", "bv*[height<=1080]+ba/b[height<=1080]",
        "--merge-output-format", "mp4",
        "--remux-video", "mp4",
        "-o", str(
            INPUT_DIR / f"{project_name}.%(ext)s"
        ),
        "--",
        url
    ]

    subprocess.run(command, check=True)

    if not is_valid_video(video_path):

        raise RuntimeError(
            "Heruntergeladenes Video ist ungültig."
        )

    return video_path, False


def import_local_video(source_path):

    source_path = Path(
        source_path
    ).expanduser().resolve()

    if not source_path.is_file():

        raise FileNotFoundError(source_path)

    if source_path.suffix.lower() != ".mp4":

        raise ValueError(
            "Bitte eine MP4-Datei verwenden."
        )

    if source_path.parent == INPUT_DIR.resolve():

        get_video_info(source_path)

        return source_path, True

    source_digest = file_hash(source_path)

    project_name = (
        sanitize_name(source_path.stem)
        + "_"
        + source_digest[:10]
    )

    destination = INPUT_DIR / f"{project_name}.mp4"

    if destination.exists():

        if file_hash(destination) != source_digest:

            raise RuntimeError(
                "Vorhandene Videodatei wurde verändert."
            )

        return destination, True

    shutil.copy2(source_path, destination)

    get_video_info(destination)

    return destination, False


# ==========================================
# QUELLVIDEO IDENTIFIZIEREN
# ==========================================

def verify_source_identity(
    video_path,
    project_name
):

    source_path = (
        RUN_DIR
        / project_name
        / "source.json"
    )

    current_hash = file_hash(video_path)

    if source_path.exists():

        previous = load_json(source_path)

        if previous.get("sha256") != current_hash:

            raise RuntimeError(
                "Das Quellvideo wurde verändert. "
                "Bitte einen neuen Dateinamen verwenden."
            )

    else:

        save_json(
            source_path,
            {
                "source_video": video_path.name,
                "sha256": current_hash
            }
        )

    return current_hash


# ==========================================
# TRANSKRIPTION
# ==========================================

def ensure_transcript(
    video_path,
    project_name,
    statistics
):

    print_header(
        "SCHRITT 2/7 – TRANSKRIPTION"
    )

    transcript_path = (
        TRANSCRIPT_DIR / f"{project_name}.json"
    )

    if transcript_path.exists():

        transcript = load_json(transcript_path)

        if (
            transcript.get("source_video") == video_path.name
            and extract_words(transcript)
        ):

            print(
                "Vorhandenes Transkript wird verwendet."
            )

            statistics.add_step(
                "transcription",
                "cached"
            )

            return transcript_path, transcript, False

    start_time = time.time()

    result = transcribe_video(video_path)

    if isinstance(result, dict):

        if (
            result.get("source_video") == video_path.name
            and result.get("segments")
        ):

            save_json(transcript_path, result)

    transcript = load_json(transcript_path)

    if transcript.get("source_video") != video_path.name:

        raise ValueError(
            "Transkript gehört nicht zum Quellvideo."
        )

    if not extract_words(transcript):

        raise ValueError(
            "Keine Wort-Zeitstempel vorhanden."
        )

    statistics.add_step(
        "transcription",
        "completed",
        time.time() - start_time
    )

    return transcript_path, transcript, True


# ==========================================
# HIGHLIGHT DETECTION
# ==========================================

def ensure_highlights(
    transcript_path,
    video_path,
    project_name,
    statistics,
    force=False
):

    print_header(
        "SCHRITT 3/7 – HIGHLIGHT DETECTION"
    )

    highlight_path = (
        HIGHLIGHT_DIR
        / f"{project_name}_highlights.json"
    )

    if highlight_path.exists() and not force:

        highlights = load_json(highlight_path)

        if (
            highlights.get("source_video") == video_path.name
            and isinstance(highlights.get("clips"), list)
        ):

            print(
                "Vorhandene Highlights werden verwendet."
            )

            print("Kein neuer API-Aufruf.")

            statistics.add_step(
                "highlight_detection",
                "cached"
            )

            return highlight_path, highlights, False

    start_time = time.time()

    try:

        result = analyze_transcript(
            transcript_path
        )

        if (
            isinstance(result, dict)
            and result.get("source_video") == video_path.name
            and "clips" in result
        ):

            save_json(highlight_path, result)

        highlights = load_json(highlight_path)

        if highlights.get("source_video") != video_path.name:

            raise ValueError(
                "Highlights gehören nicht zum Quellvideo."
            )

        if not isinstance(highlights.get("clips"), list):

            raise ValueError(
                "Ungültige Highlight-Datei."
            )

    except Exception:

        statistics.add_step(
            "highlight_detection",
            "failed",
            time.time() - start_time,
            None
        )

        raise

    statistics.add_step(
        "highlight_detection",
        "completed",
        time.time() - start_time,
        get_api_cost(highlights)
    )

    return highlight_path, highlights, True


# ==========================================
# CREATIVE EDITING
# ==========================================

def ensure_edit_plan(
    transcript_path,
    highlight_path,
    video_path,
    project_name,
    statistics,
    force=False
):

    print_header(
        "SCHRITT 4/7 – CREATIVE EDITING"
    )

    plan_path = (
        EDIT_PLAN_DIR
        / f"{project_name}_edit_plan.json"
    )

    if plan_path.exists() and not force:

        plan = load_json(plan_path)

        if (
            plan.get("source_video") == video_path.name
            and isinstance(plan.get("edits"), list)
        ):

            if not plan["edits"]:

                raise RuntimeError(
                    "Schnittplan ist leer. "
                    "Verwende --force-ai."
                )

            print(
                "Vorhandene Schnittpläne werden verwendet."
            )

            print("Kein neuer API-Aufruf.")

            statistics.add_step(
                "creative_editing",
                "cached"
            )

            return plan

    start_time = time.time()

    try:

        result = create_edit_plans(
            transcript_path,
            highlight_path
        )

        if (
            isinstance(result, dict)
            and result.get("source_video") == video_path.name
            and "edits" in result
        ):

            save_json(plan_path, result)

        plan = load_json(plan_path)

        if plan.get("source_video") != video_path.name:

            raise ValueError(
                "Schnittplan gehört nicht zum Quellvideo."
            )

    except Exception:

        statistics.add_step(
            "creative_editing",
            "failed",
            time.time() - start_time,
            None
        )

        raise

    statistics.add_step(
        "creative_editing",
        "completed",
        time.time() - start_time,
        get_api_cost(plan)
    )

    if not plan.get("edits"):

        raise RuntimeError(
            "Keine gültigen Schnittpläne erhalten."
        )

    return plan


# ==========================================
# ALTE PIPELINE-DATEIEN ÜBERNEHMEN
# ==========================================

def migrate_legacy_clip(
    output_root,
    edit_id,
    signature,
    statistics
):

    legacy_folder = (
        output_root / f"clip_{edit_id:02d}"
    )

    legacy_metadata_path = (
        legacy_folder / "metadata.json"
    )

    if not legacy_metadata_path.exists():
        return None

    legacy_metadata = load_json(
        legacy_metadata_path
    )

    if legacy_metadata.get("signature") != signature:

        return None

    old_video = Path(
        legacy_metadata.get("final_video_path", "")
    ).resolve()

    expected_folder = (
        legacy_folder / "final"
    ).resolve()

    if old_video.parent != expected_folder:
        return None

    if not is_valid_video(old_video, vertical=True):
        return None

    start_time = time.time()

    new_video = (
        output_root / f"clip_{edit_id:02d}.mp4"
    )

    new_metadata_path = (
        output_root
        / f"clip_{edit_id:02d}_metadata.json"
    )

    print(
        "Übernehme bereits fertig gerenderten Clip ..."
    )

    # Zunächst kopieren, damit das bisherige
    # Video bei einem Fehler erhalten bleibt.

    temporary_video = (
        output_root / f"clip_{edit_id:02d}.migration.mp4"
    )

    try:

        shutil.copy2(
            old_video,
            temporary_video
        )

        if file_hash(old_video) != file_hash(temporary_video):

            raise RuntimeError(
                "Videokopie stimmt nicht mit Original überein."
            )

        if not is_valid_video(
            temporary_video,
            vertical=True
        ):

            raise RuntimeError(
                "Migriertes Video ist ungültig."
            )

        temporary_video.replace(new_video)

    finally:

        temporary_video.unlink(missing_ok=True)

    metadata = {
        **legacy_metadata,
        "final_video_path": str(new_video.resolve()),
        "pipeline_version": PIPELINE_VERSION,
        "intermediate_files_saved": False
    }

    save_json(new_metadata_path, metadata)

    # Erst nach erfolgreicher Übernahme werden
    # die alten generierten Dateien entfernt.

    try:

        for folder_name in ["landscape", "vertical"]:

            folder = legacy_folder / folder_name

            if folder.is_dir() and not folder.is_symlink():

                for file in folder.glob("*.mp4"):

                    if file.is_file() and not file.is_symlink():

                        file.unlink()

                if not any(folder.iterdir()):

                    folder.rmdir()

        # Alte finale MP4 ist jetzt eine
        # verifizierte Kopie der neuen MP4.

        old_video.unlink()

        # Reproduzierbare Untertitel-JSON entfernen.

        old_subtitles = (
            old_video.parent
            / f"{old_video.stem.removesuffix('_subtitled')}_subtitles.json"
        )

        old_subtitles.unlink(missing_ok=True)

        legacy_metadata_path.unlink(missing_ok=True)

        if expected_folder.is_dir():

            if not any(expected_folder.iterdir()):

                expected_folder.rmdir()

        if not any(legacy_folder.iterdir()):

            legacy_folder.rmdir()

    except OSError as error:

        print(
            f"Hinweis: Alte Dateien konnten nicht "
            f"vollständig aufgeräumt werden: {error}"
        )

    statistics.add_step(
        f"clip_{edit_id:02d}",
        "migrated",
        time.time() - start_time
    )

    print("Clip erfolgreich übernommen.")
    print("Kein erneutes Rendering.")
    print("Keine zusätzlichen API-Kosten.")

    return metadata


# ==========================================
# CLIP PRODUZIEREN
# ==========================================

def produce_clip(
    video_path,
    video_info,
    edit,
    original_words,
    output_root,
    source_digest,
    transcript_digest,
    statistics,
    force_render=False
):

    edit_id = int(edit["id"])

    print_header(
        f"PRODUZIERE CREATIVE EDIT {edit_id}"
    )

    print(f"Titel: {edit.get('title', '')}")

    final_video = (
        output_root / f"clip_{edit_id:02d}.mp4"
    )

    metadata_path = (
        output_root
        / f"clip_{edit_id:02d}_metadata.json"
    )

    signature = data_hash({
        "pipeline_version": CACHE_VERSION,
        "source_hash": source_digest,
        "transcript_hash": transcript_digest,
        "edit": edit,
        "reframing_mode": REFRAMING_MODE,
        "show_title": SHOW_TITLE
    })

    # ======================================
    # NEUEN CACHE PRÜFEN
    # ======================================

    if metadata_path.exists() and not force_render:

        metadata = load_json(metadata_path)

        if (
            metadata.get("signature") == signature
            and is_valid_video(final_video, vertical=True)
        ):

            print(
                "Fertiger Clip bereits vorhanden."
            )

            print("Rendering wird übersprungen.")

            statistics.add_step(
                f"clip_{edit_id:02d}",
                "cached"
            )

            return metadata

    # ======================================
    # ALTEN CACHE ÜBERNEHMEN
    # ======================================

    if not force_render:

        migrated = migrate_legacy_clip(
            output_root,
            edit_id,
            signature,
            statistics
        )

        if migrated is not None:

            return migrated

    # ======================================
    # TEMPORÄRE RENDERING-DATEIEN
    # ======================================

    print(
        "Zwischenvideos werden nur temporär gespeichert."
    )

    # TemporaryDirectory entfernt alle enthaltenen
    # Dateien automatisch beim Verlassen des Blocks.
    # Auch dann, wenn ein normaler Fehler auftritt.

    with tempfile.TemporaryDirectory(
        prefix=f"clip_{edit_id:02d}_"
    ) as temporary_directory:

        temp_root = Path(temporary_directory)

        landscape_folder = temp_root / "landscape"
        vertical_folder = temp_root / "vertical"
        final_folder = temp_root / "final"

        for folder in [
            landscape_folder,
            vertical_folder,
            final_folder
        ]:

            folder.mkdir(
                parents=True,
                exist_ok=True
            )

        # ==================================
        # SCHRITT 5: VIDEOSCHNITT
        # ==================================

        print_header(
            "SCHRITT 5/7 – VIDEOSCHNITT"
        )

        start_time = time.time()

        rendered_edit = render_creative_edit(
            video_path=video_path,
            edit=edit,
            video_info=video_info,
            output_folder=landscape_folder
        )

        if rendered_edit is None:

            raise RuntimeError(
                "Videoschnitt fehlgeschlagen."
            )

        landscape_video = (
            landscape_folder
            / rendered_edit["output_file"]
        )

        if not is_valid_video(landscape_video):

            raise RuntimeError(
                "Geschnittenes Video ist ungültig."
            )

        statistics.add_step(
            f"clip_{edit_id:02d}_creative_render",
            "completed",
            time.time() - start_time
        )

        # ==================================
        # SCHRITT 6: HOCHFORMAT
        # ==================================

        print_header(
            "SCHRITT 6/7 – HOCHFORMAT"
        )

        start_time = time.time()

        vertical_metadata = render_vertical_video(
            video_path=landscape_video,
            output_folder=vertical_folder,
            mode=REFRAMING_MODE
        )

        vertical_video = (
            vertical_folder
            / vertical_metadata["output_file"]
        )

        if not is_valid_video(
            vertical_video,
            vertical=True
        ):

            raise RuntimeError(
                "Hochformat-Video ist ungültig."
            )

        statistics.add_step(
            f"clip_{edit_id:02d}_reframing",
            "completed",
            time.time() - start_time
        )

        # Landscape wird nicht mehr benötigt.

        landscape_video.unlink(missing_ok=True)

        print(
            "Temporäres Landscape-Video gelöscht."
        )

        # ==================================
        # SCHRITT 7: UNTERTITEL
        # ==================================

        print_header(
            "SCHRITT 7/7 – UNTERTITEL UND TITEL"
        )

        start_time = time.time()

        final_metadata = process_clip(
            video_path=vertical_video,
            edit=edit,
            original_words=original_words,
            output_folder=final_folder,
            show_title=SHOW_TITLE
        )

        temporary_final_video = (
            final_folder
            / final_metadata["output_file"]
        )

        if not is_valid_video(
            temporary_final_video,
            vertical=True
        ):

            raise RuntimeError(
                "Finales Video ist ungültig."
            )

        final_info = get_video_info(
            temporary_final_video
        )

        if abs(
            final_info["duration"] - float(edit["duration"])
        ) > 0.5:

            raise RuntimeError(
                "Finale Videolänge weicht zu stark ab."
            )

        statistics.add_step(
            f"clip_{edit_id:02d}_subtitles",
            "completed",
            time.time() - start_time
        )

        # Nur die finale MP4 dauerhaft speichern.

        staged_video = (
            output_root
            / f"clip_{edit_id:02d}.staged.mp4"
        )

        try:

            shutil.copy2(
                temporary_final_video,
                staged_video
            )

            if not is_valid_video(
                staged_video,
                vertical=True
            ):

                raise RuntimeError(
                    "Finale Videokopie ist ungültig."
                )

            staged_video.replace(final_video)

        finally:

            staged_video.unlink(missing_ok=True)

        vertical_video.unlink(missing_ok=True)

        print(
            "Temporäres Vertical-Video gelöscht."
        )

    # Der temporäre Ordner wurde automatisch
    # vollständig entfernt.

    print("Temporäre Dateien aufgeräumt.")

    # ======================================
    # PUBLISHING-METADATEN
    # ======================================

    hashtags = edit.get("hashtags", [])

    if not isinstance(hashtags, list):
        hashtags = []

    hashtags = [
        str(tag)
        for tag in hashtags
    ]

    caption = str(edit.get("caption", ""))

    publishing_caption = (
        caption
        + "\n\n"
        + " ".join(hashtags)
    ).strip()

    metadata = {
        "pipeline_version": PIPELINE_VERSION,
        "signature": signature,
        "edit_id": edit_id,
        "title": edit.get("title"),
        "hook": edit.get("hook"),
        "caption": caption,
        "hashtags": hashtags,
        "publishing_caption": publishing_caption,
        "viral_score": edit.get("viral_score"),
        "duration": final_info["duration"],
        "width": final_info["width"],
        "height": final_info["height"],
        "source_video": video_path.name,
        "final_video_path": str(final_video.resolve()),
        "file_size_mb": round(
            final_video.stat().st_size
            / (1024 * 1024),
            2
        ),
        "intermediate_files_saved": False,
        "status": "ready_for_review",
        "published": False
    }

    save_json(metadata_path, metadata)

    print("\nCLIP ERFOLGREICH PRODUZIERT")

    print(final_video)

    return metadata


# ==========================================
# ZENTRALER PIPELINE CONTROLLER
# ==========================================

def run_pipeline(
    url=None,
    local_file=None,
    number_of_clips=DEFAULT_CLIPS,
    force_ai=False,
    force_render=False
):

    prepare_directories()
    verify_dependencies()

    statistics = PipelineStatistics()

    print_header(
        f"AI CLIP FACTORY – PIPELINE V{PIPELINE_VERSION}"
    )

    print(f"Gewünschte Clips: {number_of_clips}")
    print(f"Hochformat-Modus: {REFRAMING_MODE}")

    print("Visuelle KI-Analyse: deaktiviert")
    print("Quality Control Agent: deaktiviert")
    print("Dynamische Effekte: deaktiviert")
    print("Zwischenvideos speichern: deaktiviert")

    print(
        f"Neue KI-Auswertung erzwingen: {force_ai}"
    )

    # ======================================
    # VIDEOIMPORT
    # ======================================

    print_header(
        "SCHRITT 1/7 – VIDEOIMPORT"
    )

    start_time = time.time()

    if url:

        video_path, cached = download_video(url)

    elif local_file:

        video_path, cached = import_local_video(
            local_file
        )

    else:

        video_path, cached = import_local_video(
            INPUT_DIR / "test.mp4"
        )

    statistics.add_step(
        "video_import",
        "cached" if cached else "completed",
        time.time() - start_time
    )

    project_name = video_path.stem

    source_digest = verify_source_identity(
        video_path,
        project_name
    )

    output_root = (
        OUTPUT_DIR / project_name / "pipeline"
    )

    output_root.mkdir(
        parents=True,
        exist_ok=True
    )

    report_path = (
        output_root / "pipeline_report.json"
    )

    run_id = datetime.now().strftime(
        "%Y%m%d_%H%M%S_%f"
    )

    run_report_path = (
        RUN_DIR
        / project_name
        / f"{run_id}.json"
    )

    successful_clips = []
    failed_clips = []

    status = "running"
    pipeline_error = None

    try:

        # ==================================
        # TRANSKRIPTION
        # ==================================

        (
            transcript_path,
            transcript,
            transcript_created

        ) = ensure_transcript(
            video_path,
            project_name,
            statistics
        )

        # ==================================
        # HIGHLIGHTS
        # ==================================

        (
            highlight_path,
            highlights,
            highlights_created

        ) = ensure_highlights(
            transcript_path,
            video_path,
            project_name,
            statistics,
            force=(
                force_ai
                or transcript_created
            )
        )

        # ==================================
        # CREATIVE EDITING
        # ==================================

        edit_plan = ensure_edit_plan(
            transcript_path,
            highlight_path,
            video_path,
            project_name,
            statistics,
            force=(
                force_ai
                or transcript_created
                or highlights_created
            )
        )

        # ==================================
        # SCHNITTPLÄNE AUSWÄHLEN
        # ==================================

        edits = sorted(
            edit_plan["edits"],
            key=lambda edit: edit.get(
                "viral_score",
                0
            ),
            reverse=True
        )

        selected_edits = edits[:number_of_clips]

        if len(selected_edits) < number_of_clips:

            print(
                "Weniger gültige Schnittpläne "
                "vorhanden als angefordert."
            )

            print(
                "Keine zusätzlichen KI-Aufrufe."
            )

        original_words = extract_words(
            transcript
        )

        transcript_digest = data_hash(
            transcript
        )

        video_info = get_video_info(
            video_path
        )

        # ==================================
        # CLIPS PRODUZIEREN
        # ==================================

        for index, edit in enumerate(
            selected_edits,
            start=1
        ):

            print(
                f"\nCLIP {index}/{len(selected_edits)}"
            )

            try:

                result = produce_clip(
                    video_path=video_path,
                    video_info=video_info,
                    edit=edit,
                    original_words=original_words,
                    output_root=output_root,
                    source_digest=source_digest,
                    transcript_digest=transcript_digest,
                    statistics=statistics,
                    force_render=force_render
                )

                successful_clips.append(result)

            except Exception as error:

                print(
                    f"\nClip fehlgeschlagen: {error}"
                )

                failed_clips.append({
                    "edit_id": edit.get("id"),
                    "title": edit.get("title"),
                    "error": str(error)
                })

        if not successful_clips:

            status = "failed"

        elif (
            failed_clips
            or len(successful_clips) < number_of_clips
        ):

            status = "partial"

        else:

            status = "completed"

    except Exception as error:

        status = "failed"
        pipeline_error = str(error)

        print_header("PIPELINE FEHLER")

        print(pipeline_error)

    # ======================================
    # ABSCHLUSSBERICHT
    # ======================================

    report = {
        "pipeline_version": PIPELINE_VERSION,
        "run_id": run_id,
        "project": project_name,
        "source_video": video_path.name,
        "status": status,
        "error": pipeline_error,
        "requested_clips": number_of_clips,
        "produced_clips": len(successful_clips),
        "failed_clips": failed_clips,
        "reframing_mode": REFRAMING_MODE,
        "visual_analysis": False,
        "quality_control": False,
        "dynamic_effects": False,
        "automatic_publishing": False,
        "intermediate_files_saved": False,
        "statistics": statistics.summary(),
        "clips": successful_clips
    }

    save_json(report_path, report)
    save_json(run_report_path, report)

    # ======================================
    # TERMINAL ZUSAMMENFASSUNG
    # ======================================

    print_header(
        "AI CLIP FACTORY – ERGEBNIS"
    )

    print(f"Status: {status}")
    print(f"Projekt: {project_name}")

    print(
        f"Fertige Clips: "
        f"{len(successful_clips)}/{number_of_clips}"
    )

    print(
        f"Fehlgeschlagene Clips: {len(failed_clips)}"
    )

    print(
        f"Gesamtlaufzeit: "
        f"{report['statistics']['runtime_seconds']}s"
    )

    print(
        f"Erfasste zusätzliche API-Kosten: "
        f"${statistics.api_cost:.6f}"
    )

    if statistics.unknown_cost_steps:

        print(
            "WARNUNG: Nicht alle API-Kosten "
            "konnten ermittelt werden."
        )

    total_size = sum(
        clip.get("file_size_mb", 0)
        for clip in successful_clips
    )

    print(
        f"Speicherplatz finale Videos: "
        f"{total_size:.2f} MB"
    )

    if successful_clips:

        print("\nFERTIGE VIDEOS:")

        for clip in successful_clips:

            print("\n-----------------------------------")
            print(f"Titel: {clip['title']}")
            print(f"Dauer: {clip['duration']:.2f}s")
            print(f"Datei: {clip['final_video_path']}")

    print(f"\nPipeline-Bericht: {report_path}")
    print(f"Ergebnisordner: {output_root}")

    return report


# ==========================================
# HAUPTPROGRAMM
# ==========================================

def main():

    parser = argparse.ArgumentParser(
        description="AI Clip Factory Pipeline Controller"
    )

    source_group = (
        parser.add_mutually_exclusive_group()
    )

    source_group.add_argument(
        "--url",
        default=None
    )

    source_group.add_argument(
        "--file",
        default=None
    )

    parser.add_argument(
        "--clips",
        type=int,
        default=DEFAULT_CLIPS
    )

    parser.add_argument(
        "--force-ai",
        action="store_true"
    )

    parser.add_argument(
        "--force-render",
        action="store_true"
    )

    args = parser.parse_args()

    if not 1 <= args.clips <= MAX_CLIPS:

        parser.error(
            f"--clips muss zwischen 1 und "
            f"{MAX_CLIPS} liegen."
        )

    try:

        report = run_pipeline(
            url=args.url,
            local_file=args.file,
            number_of_clips=args.clips,
            force_ai=args.force_ai,
            force_render=args.force_render
        )

        if report["status"] != "completed":

            sys.exit(1)

    except Exception as error:

        print_header(
            "PIPELINE FEHLGESCHLAGEN"
        )

        print(str(error))

        sys.exit(1)


if __name__ == "__main__":
    main()