import argparse
import copy
import json
import math
import sys
import time
from pathlib import Path


# ==========================================
# PROJEKTPFAD
# ==========================================

BASE_DIR = Path(__file__).resolve().parent.parent

sys.path.insert(0, str(BASE_DIR))


# ==========================================
# BESTEHENDE SERVICES IMPORTIEREN
# ==========================================

from services.creative_video_editor import (
    render_creative_edit,
    get_video_info,
    validate_scenes
)

from services.smart_reframing import (
    render_vertical_video
)

from services.subtitle_service import (
    extract_words,
    process_clip
)


# ==========================================
# KONFIGURATION
# ==========================================

INPUT_DIR = BASE_DIR / "videos" / "input"
OUTPUT_DIR = BASE_DIR / "videos" / "output"

TRANSCRIPT_DIR = BASE_DIR / "transcripts"
EDIT_PLAN_DIR = BASE_DIR / "edit_plans"
REPORT_DIR = BASE_DIR / "visual_reports"

MIN_SCENE_DURATION = 1.5
MAX_SCENE_DURATION = 20.0

MIN_VIDEO_DURATION = 20.0
MAX_VIDEO_DURATION = 60.0

# Maximale Veränderung einer Schnittgrenze
# pro Revision in Sekunden.

MAX_BOUNDARY_CHANGE = 3.0

REFRAMING_MODE = "blur"

SHOW_TITLE = True


# ==========================================
# HILFSFUNKTIONEN
# ==========================================

def load_json(path):

    with open(path, "r", encoding="utf-8") as file:

        return json.load(file)


def save_json(path, data):

    path.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    with open(path, "w", encoding="utf-8") as file:

        json.dump(
            data,
            file,
            indent=4,
            ensure_ascii=False
        )


def format_timestamp(seconds):

    milliseconds = round(seconds * 1000)

    hours, remainder = divmod(
        milliseconds,
        3600000
    )

    minutes, remainder = divmod(
        remainder,
        60000
    )

    secs, millis = divmod(
        remainder,
        1000
    )

    return (
        f"{hours:02d}:{minutes:02d}:"
        f"{secs:02d}.{millis:03d}"
    )


def get_next_version(revision_root):

    revision_root.mkdir(
        parents=True,
        exist_ok=True
    )

    version = 2

    while (
        revision_root / f"v{version}"
    ).exists():

        version += 1

    return version


# ==========================================
# EINZELNE SCHNITTKORREKTUR VALIDIEREN
# ==========================================

def validate_boundary_change(
    old_start,
    old_end,
    new_start,
    new_end,
    video_duration
):

    values = [
        old_start,
        old_end,
        new_start,
        new_end
    ]

    if not all(
        math.isfinite(value)
        for value in values
    ):

        raise ValueError(
            "Ungültige Zeitstempel."
        )

    if not (
        0 <= new_start
        < new_end
        <= video_duration
    ):

        raise ValueError(
            "Schnittgrenzen liegen außerhalb "
            "des Originalvideos."
        )

    if (
        abs(new_start - old_start)
        > MAX_BOUNDARY_CHANGE
    ):

        raise ValueError(
            "Änderung des Startzeitpunkts "
            "überschreitet das erlaubte Limit."
        )

    if (
        abs(new_end - old_end)
        > MAX_BOUNDARY_CHANGE
    ):

        raise ValueError(
            "Änderung des Endzeitpunkts "
            "überschreitet das erlaubte Limit."
        )

    duration = new_end - new_start

    if not (
        MIN_SCENE_DURATION
        <= duration
        <= MAX_SCENE_DURATION
    ):

        raise ValueError(
            f"Ungültige Szenendauer: "
            f"{duration:.2f} Sekunden."
        )


# ==========================================
# SZENENTEXT AKTUALISIEREN
# ==========================================

def update_scene_context(
    scene,
    transcript
):

    start = scene["start"]
    end = scene["end"]

    matching_segments = [
        segment

        for segment in transcript.get(
            "segments",
            []
        )

        if (
            segment["end"] > start
            and segment["start"] < end
        )
    ]

    if matching_segments:

        scene["start_segment_id"] = (
            matching_segments[0]["id"]
        )

        scene["end_segment_id"] = (
            matching_segments[-1]["id"]
        )

    else:

        scene["start_segment_id"] = None
        scene["end_segment_id"] = None

    matching_words = []

    for segment in matching_segments:

        for word in segment.get(
            "words",
            []
        ):

            word_start = word.get("start")
            word_end = word.get("end")

            if (
                word_start is not None
                and word_end is not None
                and word_end > start
                and word_start < end
            ):

                matching_words.append(
                    word.get("word", "").strip()
                )

    if matching_words:

        scene["text"] = " ".join(
            matching_words
        )

    else:

        scene["text"] = " ".join(
            segment.get("text", "").strip()

            for segment in matching_segments
        )

    # Die exakten Sekundenwerte sind bei
    # Revisionen wichtiger als Segmentgrenzen.

    scene["timing_mode"] = (
        "precise_source_timestamps"
    )

    return scene


# ==========================================
# KORREKTUREN AUS QUALITÄTSBERICHT ÜBERNEHMEN
# ==========================================

def apply_revisions(
    original_edit,
    visual_report,
    transcript,
    video_duration
):

    revised_edit = copy.deepcopy(
        original_edit
    )

    report = visual_report["report"]

    scene_reviews = report.get(
        "scene_reviews",
        []
    )

    changes = []
    skipped_changes = []

    reviewed_ids = set()

    scene_map = {
        scene["id"]: scene

        for scene in revised_edit["scenes"]
    }

    print("\n===================================")
    print("SCHNITTKORREKTUREN")
    print("===================================")

    for review in scene_reviews:

        scene_id = review.get("scene_id")

        recommendation = review.get(
            "recommendation",
            "keep"
        )

        if scene_id in reviewed_ids:

            skipped_changes.append({
                "scene_id": scene_id,
                "reason": "Duplicate scene review."
            })

            continue

        reviewed_ids.add(scene_id)

        print(f"\nSzene {scene_id}")

        print(
            f"Empfehlung: {recommendation}"
        )

        if scene_id not in scene_map:

            print("  Szene nicht gefunden.")

            skipped_changes.append({
                "scene_id": scene_id,
                "reason": "Scene not found."
            })

            continue

        if recommendation == "keep":

            print("  Szene bleibt unverändert.")

            continue

        # In V1 unterstützen wir bewusst
        # nur präzise Schnittkorrekturen.
        #
        # Ein vollständiger Szenenaustausch
        # wird später ergänzt.

        if recommendation not in [
            "extend",
            "shorten"
        ]:

            skipped_changes.append({
                "scene_id": scene_id,
                "reason": (
                    f"Unsupported recommendation: "
                    f"{recommendation}"
                )
            })

            print(
                "  Empfehlung wird noch "
                "nicht unterstützt."
            )

            continue

        scene = scene_map[scene_id]

        old_start = float(
            scene["start"]
        )

        old_end = float(
            scene["end"]
        )

        suggested_start = review.get(
            "suggested_start"
        )

        suggested_end = review.get(
            "suggested_end"
        )

        try:

            new_start = (
                float(suggested_start)
                if suggested_start is not None
                else old_start
            )

            new_end = (
                float(suggested_end)
                if suggested_end is not None
                else old_end
            )

            new_start = round(
                new_start,
                3
            )

            new_end = round(
                new_end,
                3
            )

            validate_boundary_change(
                old_start,
                old_end,
                new_start,
                new_end,
                video_duration
            )

            old_duration = (
                old_end - old_start
            )

            new_duration = (
                new_end - new_start
            )

            if (
                recommendation == "extend"
                and (
                    new_start > old_start
                    or new_end < old_end
                )
            ):

                raise ValueError(
                    "Extension would remove "
                    "existing scene material."
                )

            if (
                recommendation == "shorten"
                and (
                    new_start < old_start
                    or new_end > old_end
                )
            ):

                raise ValueError(
                    "Shortening would add "
                    "new scene material."
                )

            if (
                abs(new_start - old_start) < 0.001
                and abs(new_end - old_end) < 0.001
            ):

                print(
                    "  Keine tatsächliche Änderung."
                )

                continue

        except (
            ValueError,
            TypeError
        ) as error:

            print(
                f"  Korrektur abgelehnt: {error}"
            )

            skipped_changes.append({
                "scene_id": scene_id,
                "reason": str(error)
            })

            continue

        # ==================================
        # SZENE AKTUALISIEREN
        # ==================================

        scene["start"] = new_start
        scene["end"] = new_end

        scene["duration"] = round(
            new_duration,
            3
        )

        scene["start_formatted"] = (
            format_timestamp(new_start)
        )

        scene["end_formatted"] = (
            format_timestamp(new_end)
        )

        scene["revision"] = {
            "recommendation": recommendation,
            "original_start": old_start,
            "original_end": old_end,
            "revised_start": new_start,
            "revised_end": new_end,
            "issues": review.get(
                "issues",
                []
            )
        }

        update_scene_context(
            scene,
            transcript
        )

        change = {
            "scene_id": scene_id,
            "recommendation": recommendation,
            "old_start": old_start,
            "old_end": old_end,
            "new_start": new_start,
            "new_end": new_end,
            "old_duration": round(
                old_duration,
                3
            ),
            "new_duration": round(
                new_duration,
                3
            ),
            "duration_change": round(
                new_duration - old_duration,
                3
            ),
            "reason": review.get(
                "issues",
                []
            )
        }

        changes.append(change)

        print(
            f"  Alter Schnitt: "
            f"{old_start:.3f} - {old_end:.3f}"
        )

        print(
            f"  Neuer Schnitt: "
            f"{new_start:.3f} - {new_end:.3f}"
        )

        print(
            f"  Daueränderung: "
            f"{change['duration_change']:+.3f}s"
        )

        print("  KORREKTUR ÜBERNOMMEN")

    return (
        revised_edit,
        changes,
        skipped_changes
    )


# ==========================================
# NEUE VIDEO-TIMELINE BERECHNEN
# ==========================================

def rebuild_timeline(edit):

    timeline_position = 0.0

    for scene in edit["scenes"]:

        duration = (
            float(scene["end"])
            - float(scene["start"])
        )

        scene["duration"] = round(
            duration,
            3
        )

        scene["output_start"] = round(
            timeline_position,
            3
        )

        timeline_position += duration

        scene["output_end"] = round(
            timeline_position,
            3
        )

    edit["duration"] = round(
        timeline_position,
        3
    )

    edit["number_of_scenes"] = len(
        edit["scenes"]
    )

    source_start = min(
        scene["start"]

        for scene in edit["scenes"]
    )

    source_end = max(
        scene["end"]

        for scene in edit["scenes"]
    )

    source_span = (
        source_end - source_start
    )

    edit["source_span_seconds"] = round(
        source_span,
        3
    )

    edit["removed_duration_seconds"] = round(
        max(
            0,
            source_span - timeline_position
        ),
        3
    )

    return edit


# ==========================================
# VOLLSTÄNDIGEN SCHNITTPLAN VALIDIEREN
# ==========================================

def validate_revised_edit(
    edit,
    video_duration,
    category
):

    scenes = validate_scenes(
        edit["scenes"],
        video_duration
    )

    if not 3 <= len(scenes) <= 8:

        raise ValueError(
            "Ungültige Anzahl an Szenen."
        )

    total_duration = sum(
        scene["duration"]
        for scene in scenes
    )

    if not (
        MIN_VIDEO_DURATION
        <= total_duration
        <= MAX_VIDEO_DURATION
    ):

        raise ValueError(
            "Gesamtdauer liegt außerhalb "
            "der erlaubten Videolänge."
        )

    for scene in scenes:

        if not (
            MIN_SCENE_DURATION
            <= scene["duration"]
            <= MAX_SCENE_DURATION
        ):

            raise ValueError(
                "Ungültige Szenendauer "
                "nach Revision."
            )

    if str(category).lower() == "sports":

        starts = [
            scene["start"]
            for scene in scenes
        ]

        if starts != sorted(starts):

            raise ValueError(
                "Chronologische Reihenfolge "
                "wurde verletzt."
            )

    chronological = sorted(
        scenes,
        key=lambda scene: scene["start"]
    )

    gaps = [
        current["start"] - previous["end"]

        for previous, current in zip(
            chronological,
            chronological[1:]
        )
    ]

    if not any(
        gap >= 1.0
        for gap in gaps
    ):

        raise ValueError(
            "Kein gültiger Multi-Scene Edit."
        )

    return True


# ==========================================
# EDIT REVISION SERVICE
# ==========================================

def revise_edit(
    project_name,
    edit_id
):

    start_time = time.time()

    print("\n===================================")
    print("AI CLIP FACTORY")
    print("EDIT REVISION SERVICE")
    print("===================================")

    # ======================================
    # DATEIEN EINLESEN
    # ======================================

    plan_path = (
        EDIT_PLAN_DIR
        / f"{project_name}_edit_plan.json"
    )

    transcript_path = (
        TRANSCRIPT_DIR
        / f"{project_name}.json"
    )

    report_path = (
        REPORT_DIR
        / f"{project_name}_edit_"
        f"{edit_id:02d}_visual_report.json"
    )

    edit_plan = load_json(plan_path)

    transcript = load_json(
        transcript_path
    )

    visual_report = load_json(
        report_path
    )

    source_video = edit_plan["source_video"]

    if not (
        source_video
        == transcript.get("source_video")
        == visual_report.get("source_video")
    ):

        raise ValueError(
            "Die Dateien gehören nicht "
            "zum selben Originalvideo."
        )

    if visual_report.get("project") != project_name:

        raise ValueError(
            "Der Bericht gehört zu "
            "einem anderen Projekt."
        )

    if visual_report.get("edit_id") != edit_id:

        raise ValueError(
            "Der Bericht gehört zu "
            "einem anderen Creative Edit."
        )

    report_status = visual_report.get(
        "report",
        {}
    ).get("status")

    if report_status not in [
        "approved",
        "needs_revision"
    ]:

        raise ValueError(
            "Der visuelle Bericht enthält "
            "keine ausreichende Freigabe "
            "für eine Revision."
        )

    original_edit = next(
        (
            edit

            for edit in edit_plan["edits"]

            if edit["id"] == edit_id
        ),
        None
    )

    if original_edit is None:

        raise ValueError(
            f"Creative Edit {edit_id} "
            "wurde nicht gefunden."
        )

    if (
        visual_report.get("title")
        != original_edit.get("title")
    ):

        raise ValueError(
            "Titel des Schnittplans und "
            "Qualitätsberichts stimmen nicht überein."
        )

    video_path = (
        INPUT_DIR
        / Path(source_video).name
    )

    video_info = get_video_info(
        video_path
    )

    original_words = extract_words(
        transcript
    )

    if not original_words:

        raise ValueError(
            "Keine Wort-Zeitstempel vorhanden."
        )

    print(f"Video: {source_video}")

    print(f"Creative Edit: {edit_id}")

    print(
        f"Titel: {original_edit['title']}"
    )

    print(
        f"Bisherige Dauer: "
        f"{original_edit['duration']} Sekunden"
    )

    print(
        f"Visueller Score: "
        f"{visual_report['report'].get('overall_score')}"
        "/100"
    )

    # ======================================
    # SCHNITTKORREKTUREN ANWENDEN
    # ======================================

    (
        revised_edit,
        changes,
        skipped_changes

    ) = apply_revisions(
        original_edit,
        visual_report,
        transcript,
        video_info["duration"]
    )

    if not changes:

        print(
            "\nKeine gültigen Schnittkorrekturen "
            "vorhanden."
        )

        print(
            "Das ursprüngliche Video "
            "bleibt unverändert."
        )

        return None

    revised_edit = rebuild_timeline(
        revised_edit
    )

    validate_revised_edit(
        revised_edit,
        video_info["duration"],
        edit_plan.get("category")
    )

    revised_words = [
        word

        for word in original_words

        if any(
            word["end"] > scene["start"]
            and word["start"] < scene["end"]

            for scene in revised_edit["scenes"]
        )
    ]

    if not revised_words:

        raise ValueError(
            "Der überarbeitete Schnitt "
            "enthält keine Untertitel-Wörter."
        )

    print("\n===================================")
    print("NEUE TIMELINE")
    print("===================================")

    for scene in revised_edit["scenes"]:

        print(
            f"Szene {scene['id']}: "
            f"{scene['output_start']:.3f}s - "
            f"{scene['output_end']:.3f}s"
        )

    print(
        f"\nAlte Videolänge: "
        f"{original_edit['duration']:.3f}s"
    )

    print(
        f"Neue Videolänge: "
        f"{revised_edit['duration']:.3f}s"
    )

    # ======================================
    # VERSIONIERUNG
    # ======================================

    revision_root = (
        OUTPUT_DIR
        / project_name
        / "creative"
        / "revisions"
        / f"edit_{edit_id:02d}"
    )

    version = get_next_version(
        revision_root
    )

    revision_folder = (
        revision_root / f"v{version}"
    )

    landscape_folder = (
        revision_folder / "landscape"
    )

    vertical_folder = (
        revision_folder / "vertical"
    )

    final_folder = (
        revision_folder / "final"
    )

    for folder in [
        landscape_folder,
        vertical_folder,
        final_folder
    ]:

        folder.mkdir(
            parents=True,
            exist_ok=False
        )

    revised_edit["version"] = version

    revised_edit["quality_status"] = (
        "pending_visual_review"
    )

    revised_plan = {
        **edit_plan,
        "mode": "creative_edit_revision",
        "version": version,
        "number_of_edits": 1,
        "edits": [revised_edit],
        "revision_changes": changes,
        "skipped_changes": skipped_changes,
        "quality_status": (
            "pending_visual_review"
        ),
        "original_report": str(report_path)
    }

    revised_plan_path = (
        revision_folder / "revised_edit_plan.json"
    )

    save_json(
        revised_plan_path,
        revised_plan
    )

    # ======================================
    # SCHRITT 1: NEUER VIDEOSCHNITT
    # ======================================

    print("\n===================================")
    print("SCHRITT 1/3")
    print("VERBESSERTEN SCHNITT RENDERN")
    print("===================================")

    rendered_edit = render_creative_edit(
        video_path=video_path,
        edit=revised_edit,
        video_info=video_info,
        output_folder=landscape_folder
    )

    if rendered_edit is None:

        raise RuntimeError(
            "Rendering des verbesserten "
            "Schnitts fehlgeschlagen."
        )

    landscape_video = (
        landscape_folder
        / rendered_edit["output_file"]
    )

    # ======================================
    # SCHRITT 2: HOCHFORMAT
    # ======================================

    print("\n===================================")
    print("SCHRITT 2/3")
    print("HOCHFORMAT RENDERN")
    print("===================================")

    vertical_metadata = render_vertical_video(
        video_path=landscape_video,
        output_folder=vertical_folder,
        mode=REFRAMING_MODE
    )

    vertical_video = (
        vertical_folder
        / vertical_metadata["output_file"]
    )

    # ======================================
    # SCHRITT 3: UNTERTITEL
    # ======================================

    print("\n===================================")
    print("SCHRITT 3/3")
    print("UNTERTITEL NEU RENDERN")
    print("===================================")

    final_metadata = process_clip(
        video_path=vertical_video,
        edit=revised_edit,
        original_words=original_words,
        output_folder=final_folder,
        show_title=SHOW_TITLE
    )

    final_video = (
        final_folder
        / final_metadata["output_file"]
    )

    # ======================================
    # METADATEN SPEICHERN
    # ======================================

    elapsed_time = (
        time.time() - start_time
    )

    metadata = {
        "project": project_name,
        "source_video": source_video,
        "edit_id": edit_id,
        "title": revised_edit["title"],
        "version": version,
        "status": "rendered",
        "quality_status": (
            "pending_visual_review"
        ),
        "original_duration": (
            original_edit["duration"]
        ),
        "revised_duration": (
            revised_edit["duration"]
        ),
        "duration_change": round(
            revised_edit["duration"]
            - original_edit["duration"],
            3
        ),
        "original_visual_score": (
            visual_report["report"].get(
                "overall_score"
            )
        ),
        "revised_visual_score": None,
        "changes": changes,
        "skipped_changes": skipped_changes,
        "landscape": rendered_edit,
        "vertical": vertical_metadata,
        "final": final_metadata,
        "final_video_path": str(final_video),
        "revised_plan_path": str(
            revised_plan_path
        ),
        "runtime_seconds": round(
            elapsed_time,
            2
        ),
        "additional_api_cost_usd": 0.0
    }

    save_json(
        revision_folder / "metadata.json",
        metadata
    )

    # ======================================
    # ZUSAMMENFASSUNG
    # ======================================

    print("\n===================================")
    print("EDIT REVISION ABGESCHLOSSEN")
    print("===================================")

    print(
        f"Creative Edit: {edit_id}"
    )

    print(f"Neue Version: V{version}")

    print(
        f"Übernommene Korrekturen: "
        f"{len(changes)}"
    )

    print(
        f"Übersprungene Korrekturen: "
        f"{len(skipped_changes)}"
    )

    print(
        f"Ursprüngliche Dauer: "
        f"{original_edit['duration']:.2f}s"
    )

    print(
        f"Neue geplante Dauer: "
        f"{revised_edit['duration']:.2f}s"
    )

    print(
        f"Tatsächliche Dauer: "
        f"{final_metadata['actual_duration']:.2f}s"
    )

    print(
        f"Laufzeit: {elapsed_time:.2f} Sekunden"
    )

    print(
        "Zusätzliche API-Kosten: $0.00"
    )

    print(
        "Qualitätsstatus: "
        "Erneute visuelle Prüfung ausstehend"
    )

    print(
        "\nOriginalvideo bleibt unverändert."
    )

    print("\nFertiges Video:")

    print(final_video)

    print("\nErgebnisordner:")

    print(final_folder)

    return metadata


# ==========================================
# HAUPTPROGRAMM
# ==========================================

def main():

    parser = argparse.ArgumentParser(
        description=(
            "AI Clip Factory "
            "Edit Revision Service"
        )
    )

    parser.add_argument(
        "--project",
        default="test"
    )

    parser.add_argument(
        "--edit",
        type=int,
        default=1
    )

    args = parser.parse_args()

    try:

        revise_edit(
            project_name=args.project,
            edit_id=args.edit
        )

    except Exception as error:

        print("\n===================================")
        print("REVISION FEHLGESCHLAGEN")
        print("===================================")

        print(str(error))

        raise


if __name__ == "__main__":
    main()