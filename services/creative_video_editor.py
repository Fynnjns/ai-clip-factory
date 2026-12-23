import json
import re
import math
import time
import subprocess
from pathlib import Path


# ==========================================
# KONFIGURATION
# ==========================================

BASE_DIR = Path(__file__).resolve().parent.parent

INPUT_DIR = BASE_DIR / "videos" / "input"
OUTPUT_DIR = BASE_DIR / "videos" / "output"
EDIT_PLAN_DIR = BASE_DIR / "edit_plans"

VIDEO_CODEC = "libx264"
AUDIO_CODEC = "aac"

CRF = 18
PRESET = "fast"

FPS = 30
AUDIO_SAMPLE_RATE = 48000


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
            ensure_ascii=False,
            indent=4
        )


def sanitize_filename(title):

    title = re.sub(
        r"[^a-zA-Z0-9\s_-]",
        "",
        title
    )

    title = re.sub(
        r"\s+",
        "_",
        title
    )

    return title.strip("_")[:80] or "creative_edit"


# ==========================================
# VIDEOINFORMATIONEN ERMITTELN
# ==========================================

def get_video_info(video_path):

    command = [
        "ffprobe",
        "-v", "error",
        "-show_format",
        "-show_streams",
        "-of", "json",
        str(video_path)
    ]

    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        check=True
    )

    data = json.loads(result.stdout)

    video_streams = [
        stream
        for stream in data["streams"]
        if stream["codec_type"] == "video"
    ]

    if not video_streams:
        raise ValueError("Keine Videospur gefunden.")

    video_stream = video_streams[0]

    has_audio = any(
        stream["codec_type"] == "audio"
        for stream in data["streams"]
    )

    return {
        "duration": float(data["format"]["duration"]),
        "width": int(video_stream["width"]),
        "height": int(video_stream["height"]),
        "has_audio": has_audio
    }


# ==========================================
# SCHNITTPLAN VALIDIEREN
# ==========================================

def validate_scenes(scenes, video_duration):

    if not scenes:

        raise ValueError(
            "Der Schnittplan enthält keine Szenen."
        )

    validated = []

    for index, scene in enumerate(scenes, start=1):

        start = float(scene["start"])
        end = float(scene["end"])

        if not (
            math.isfinite(start)
            and math.isfinite(end)
            and 0 <= start < end <= video_duration
        ):

            raise ValueError(
                f"Ungültige Zeitstempel in Szene {index}: "
                f"{start} - {end}"
            )

        duration = end - start

        overlapping = any(
            start < previous["end"]
            and end > previous["start"]
            for previous in validated
        )

        if overlapping:

            raise ValueError(
                f"Szene {index} überschneidet sich "
                "mit einer anderen Szene."
            )

        validated.append({
            **scene,
            "start": start,
            "end": end,
            "duration": duration
        })

    return validated


# ==========================================
# FFMPEG FILTER ERSTELLEN
# ==========================================

def build_filter_complex(scenes, has_audio):

    filters = []

    concat_inputs = []

    for index, scene in enumerate(scenes):

        duration = scene["duration"]

        video_filter = (
            f"[{index}:v:0]"
            f"trim=duration={duration:.6f},"
            "setpts=PTS-STARTPTS,"
            "scale=trunc(iw/2)*2:trunc(ih/2)*2,"
            "setsar=1,"
            f"fps={FPS},"
            "format=yuv420p"
            f"[v{index}]"
        )

        filters.append(video_filter)

        if has_audio:

            audio_filter = (
                f"[{index}:a:0]"
                f"atrim=duration={duration:.6f},"
                "asetpts=PTS-STARTPTS,"
                f"aresample={AUDIO_SAMPLE_RATE},"
                "aformat=channel_layouts=stereo"
                f"[a{index}]"
            )

            filters.append(audio_filter)

            concat_inputs.append(
                f"[v{index}][a{index}]"
            )

        else:

            concat_inputs.append(
                f"[v{index}]"
            )

    if has_audio:

        concat_filter = (
            "".join(concat_inputs)
            + f"concat=n={len(scenes)}:v=1:a=1"
            + "[outv][outa]"
        )

    else:

        concat_filter = (
            "".join(concat_inputs)
            + f"concat=n={len(scenes)}:v=1:a=0"
            + "[outv]"
        )

    filters.append(concat_filter)

    return ";".join(filters)


# ==========================================
# CREATIVE EDIT RENDERN
# ==========================================

def render_creative_edit(
    video_path,
    edit,
    video_info,
    output_folder
):

    start_time = time.time()

    edit_id = int(edit["id"])

    title = sanitize_filename(
        edit.get("title", "Creative Edit")
    )

    scenes = validate_scenes(
        edit["scenes"],
        video_info["duration"]
    )

    expected_duration = sum(
        scene["duration"]
        for scene in scenes
    )

    output_path = output_folder / (
        f"creative_{edit_id:02d}_{title}.mp4"
    )

    temporary_path = output_folder / (
        f"creative_{edit_id:02d}_{title}.tmp.mp4"
    )

    print("\n===================================")
    print(f"CREATIVE EDIT {edit_id}")
    print("===================================")

    print(f"Titel: {edit.get('title', '')}")
    print(f"Szenen: {len(scenes)}")

    print(
        f"Geplante Videolänge: "
        f"{expected_duration:.2f} Sekunden"
    )

    print(
        f"Viral Score: "
        f"{edit.get('viral_score', 0)}/100"
    )

    # ======================================
    # VIDEOINPUTS ERSTELLEN
    # ======================================

    command = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel", "error"
    ]

    for index, scene in enumerate(scenes, start=1):

        print(f"\nSzene {index}")

        print(
            f"  Original: "
            f"{scene['start']:.2f}s - "
            f"{scene['end']:.2f}s"
        )

        print(
            f"  Dauer: "
            f"{scene['duration']:.2f}s"
        )

        print(
            f"  Rolle: "
            f"{scene.get('role', 'highlight')}"
        )

        command.extend([
            "-ss", f"{scene['start']:.6f}",
            "-t", f"{scene['duration']:.6f}",
            "-i", str(video_path)
        ])

    # ======================================
    # SZENEN ZUSAMMENFÜGEN
    # ======================================

    filter_complex = build_filter_complex(
        scenes,
        video_info["has_audio"]
    )

    command.extend([
        "-filter_complex", filter_complex,
        "-map", "[outv]"
    ])

    if video_info["has_audio"]:

        command.extend([
            "-map", "[outa]"
        ])

    # ======================================
    # VIDEO EXPORTIEREN
    # ======================================

    command.extend([
        "-c:v", VIDEO_CODEC,
        "-preset", PRESET,
        "-crf", str(CRF),
        "-pix_fmt", "yuv420p"
    ])

    if video_info["has_audio"]:

        command.extend([
            "-c:a", AUDIO_CODEC,
            "-b:a", "192k",
            "-ar", str(AUDIO_SAMPLE_RATE),
            "-ac", "2"
        ])

    command.extend([
        "-movflags", "+faststart",
        str(temporary_path)
    ])

    print("\nSchneide und kombiniere Szenen ...")

    result = subprocess.run(
        command,
        capture_output=True,
        text=True
    )

    if result.returncode != 0:

        print("\nFFmpeg-Fehler:")
        print(result.stderr)

        temporary_path.unlink(
            missing_ok=True
        )

        return None

    # ======================================
    # ERGEBNIS ÜBERPRÜFEN
    # ======================================

    if not temporary_path.exists():

        print("Keine Videodatei erstellt.")

        return None

    try:

        rendered_info = get_video_info(
            temporary_path
        )

        actual_duration = rendered_info["duration"]

        if actual_duration <= 0:

            raise ValueError(
                "Das exportierte Video ist leer."
            )

    except Exception:

        temporary_path.unlink(
            missing_ok=True
        )

        raise

    temporary_path.replace(output_path)

    elapsed_time = time.time() - start_time

    file_size_mb = (
        output_path.stat().st_size
        / (1024 * 1024)
    )

    duration_difference = abs(
        actual_duration - expected_duration
    )

    print("\n===================================")
    print("CREATIVE EDIT ERFOLGREICH")
    print("===================================")

    print(f"Datei: {output_path.name}")

    print(
        f"Geplante Länge: "
        f"{expected_duration:.2f} Sekunden"
    )

    print(
        f"Tatsächliche Länge: "
        f"{actual_duration:.2f} Sekunden"
    )

    print(
        f"Auflösung: "
        f"{rendered_info['width']}x"
        f"{rendered_info['height']}"
    )

    print(f"Dateigröße: {file_size_mb:.2f} MB")

    print(
        f"Renderzeit: "
        f"{elapsed_time:.2f} Sekunden"
    )

    if duration_difference > 0.5:

        print(
            "WARNUNG: Die Videolänge weicht "
            "vom Schnittplan ab."
        )

    return {
        **edit,
        "output_file": output_path.name,
        "expected_duration": round(
            expected_duration, 3
        ),
        "actual_duration": round(
            actual_duration, 3
        ),
        "duration_difference": round(
            duration_difference, 3
        ),
        "width": rendered_info["width"],
        "height": rendered_info["height"],
        "fps": FPS,
        "file_size_mb": round(file_size_mb, 2),
        "render_time_seconds": round(
            elapsed_time, 2
        ),
        "status": "rendered",
        "scenes": scenes
    }


# ==========================================
# ALLE CREATIVE EDITS VERARBEITEN
# ==========================================

def process_edit_plan(edit_plan_path):

    start_time = time.time()

    edit_plan = load_json(edit_plan_path)

    source_name = Path(
        edit_plan["source_video"]
    ).name

    video_path = INPUT_DIR / source_name

    if not video_path.exists():

        print(
            f"Originalvideo nicht gefunden: "
            f"{video_path}"
        )

        return

    edits = edit_plan.get("edits", [])

    if not edits:

        print("Keine gültigen Schnittpläne vorhanden.")

        return

    video_info = get_video_info(video_path)

    output_folder = (
        OUTPUT_DIR
        / video_path.stem
        / "creative"
    )

    output_folder.mkdir(
        parents=True,
        exist_ok=True
    )

    print("\n===================================")
    print("AI CLIP FACTORY")
    print("CREATIVE VIDEO EDITOR")
    print("===================================")

    print(f"Originalvideo: {video_path.name}")

    print(
        f"Videolänge: "
        f"{video_info['duration']:.2f} Sekunden"
    )

    print(
        f"Auflösung: "
        f"{video_info['width']}x"
        f"{video_info['height']}"
    )

    print(f"Schnittpläne: {len(edits)}")
    print(f"Output: {output_folder}")

    successful_edits = []
    failed_edits = []

    for edit in edits:

        try:

            rendered = render_creative_edit(
                video_path,
                edit,
                video_info,
                output_folder
            )

            if rendered is not None:

                successful_edits.append(
                    rendered
                )

            else:

                failed_edits.append({
                    "id": edit.get("id"),
                    "title": edit.get("title"),
                    "error": "Rendering failed."
                })

        except Exception as error:

            print(
                f"\nFehler bei Creative Edit "
                f"{edit.get('id')}: {error}"
            )

            failed_edits.append({
                "id": edit.get("id"),
                "title": edit.get("title"),
                "error": str(error)
            })

    total_render_time = (
        time.time() - start_time
    )

    # ======================================
    # METADATEN SPEICHERN
    # ======================================

    metadata = {
        "source_video": video_path.name,
        "category": edit_plan.get("category"),
        "topic": edit_plan.get("topic"),
        "mode": "creative_edit",
        "requested_edits": len(edits),
        "rendered_edits": len(successful_edits),
        "failed_edits": failed_edits,
        "total_render_time_seconds": round(
            total_render_time,
            2
        ),
        "additional_api_cost_usd": 0.0,
        "edits": successful_edits
    }

    metadata_path = (
        output_folder / "metadata.json"
    )

    save_json(metadata_path, metadata)

    # ======================================
    # ZUSAMMENFASSUNG
    # ======================================

    print("\n===================================")
    print("CREATIVE RENDERING ABGESCHLOSSEN")
    print("===================================")

    print(
        f"Erstellte Videos: "
        f"{len(successful_edits)}/{len(edits)}"
    )

    print(
        f"Fehlgeschlagene Videos: "
        f"{len(failed_edits)}"
    )

    print(
        f"Gesamtlaufzeit: "
        f"{total_render_time:.2f} Sekunden"
    )

    print("Zusätzliche API-Kosten: $0.00")

    print(f"\nGespeichert unter: {output_folder}")

    return metadata


# ==========================================
# HAUPTPROGRAMM
# ==========================================

def main():

    edit_plan_path = (
        EDIT_PLAN_DIR / "test_edit_plan.json"
    )

    if not edit_plan_path.exists():

        print("Schnittplan nicht gefunden.")
        print(edit_plan_path)

        return

    process_edit_plan(edit_plan_path)


if __name__ == "__main__":
    main()