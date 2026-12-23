import json
import re
import subprocess
import time
import math
from pathlib import Path


# ==========================================
# KONFIGURATION
# ==========================================

BASE_DIR = Path(__file__).resolve().parent.parent

INPUT_DIR = BASE_DIR / "videos" / "input"
OUTPUT_DIR = BASE_DIR / "videos" / "output"
HIGHLIGHT_DIR = BASE_DIR / "highlights"

VIDEO_CODEC = "libx264"
AUDIO_CODEC = "aac"

CRF = 18
PRESET = "fast"


# ==========================================
# DATEINAMEN BEREINIGEN
# ==========================================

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

    return title.strip("_")[:80] or "highlight"


# ==========================================
# VIDEOLÄNGE ERMITTELN
# ==========================================

def get_video_duration(video_path):

    command = [
        "ffprobe",
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(video_path)
    ]

    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        check=True
    )

    return float(result.stdout.strip())


# ==========================================
# EINZELNEN CLIP SCHNEIDEN
# ==========================================

def create_clip(video_path, clip, output_folder):

    start = float(clip["start"])
    end = float(clip["end"])

    duration = end - start

    title = sanitize_filename(
        clip.get("title", "highlight")
    )

    clip_id = int(clip["id"])

    output_path = output_folder / (
        f"clip_{clip_id:02d}_{title}.mp4"
    )

    print("\n-----------------------------------")
    print(f"ERSTELLE CLIP {clip_id}")
    print("-----------------------------------")

    print(f"Titel: {clip.get('title', '')}")
    print(f"Start: {start:.2f} Sekunden")
    print(f"Ende: {end:.2f} Sekunden")
    print(f"Dauer: {duration:.2f} Sekunden")
    print(f"Viral Score: {clip.get('viral_score', 0)}/100")

    command = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel", "error",

        "-ss", str(start),
        "-i", str(video_path),

        "-t", str(duration),

        "-map", "0:v:0",
        "-map", "0:a:0?",

        "-c:v", VIDEO_CODEC,
        "-preset", PRESET,
        "-crf", str(CRF),

        "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
        "-pix_fmt", "yuv420p",

        "-c:a", AUDIO_CODEC,
        "-b:a", "192k",

        "-movflags", "+faststart",

        str(output_path)
    ]

    start_time = time.time()

    result = subprocess.run(
        command,
        capture_output=True,
        text=True
    )

    if result.returncode != 0:

        print("FFmpeg-Fehler:")
        print(result.stderr)

        output_path.unlink(missing_ok=True)

        return None

    elapsed_time = time.time() - start_time

    file_size = (
        output_path.stat().st_size
        / (1024 * 1024)
    )

    print("\nClip erfolgreich erstellt.")
    print(f"Datei: {output_path.name}")
    print(f"Dateigröße: {file_size:.2f} MB")
    print(f"Renderzeit: {elapsed_time:.2f} Sekunden")

    metadata = {
        **clip,
        "output_file": output_path.name,
        "file_size_mb": round(file_size, 2),
        "render_time_seconds": round(elapsed_time, 2)
    }

    return metadata


# ==========================================
# ALLE HIGHLIGHTS VERARBEITEN
# ==========================================

def process_highlights(highlight_path):

    total_start_time = time.time()

    with open(
        highlight_path,
        "r",
        encoding="utf-8"
    ) as file:

        highlights = json.load(file)

    source_name = Path(
        highlights["source_video"]
    ).name

    video_path = INPUT_DIR / source_name

    if not video_path.exists():

        print(f"Video nicht gefunden: {video_path}")
        return

    clips = highlights.get("clips", [])

    if not clips:

        print("Keine Highlights gefunden.")
        return

    video_duration = get_video_duration(video_path)

    output_folder = OUTPUT_DIR / video_path.stem

    output_folder.mkdir(
        parents=True,
        exist_ok=True
    )

    print("\n===================================")
    print("AI CLIP FACTORY")
    print("VIDEO EDITING SERVICE")
    print("===================================")

    print(f"Video: {video_path.name}")
    print(f"Videolänge: {video_duration:.2f} Sekunden")
    print(f"Highlights: {len(clips)}")
    print(f"Output: {output_folder}")

    successful_clips = []

    for clip in clips:

        try:

            start = float(clip["start"])
            end = float(clip["end"])

            if not (
                math.isfinite(start)
                and math.isfinite(end)
                and 0 <= start < end <= video_duration
            ):

                print("Ungültige Schnittzeitpunkte.")
                continue

            metadata = create_clip(
                video_path,
                clip,
                output_folder
            )

            if metadata is not None:

                successful_clips.append(metadata)

        except (KeyError, ValueError, TypeError) as error:

            print(f"Fehler beim Clip: {error}")

    total_elapsed_time = (
        time.time() - total_start_time
    )

    # ======================================
    # METADATEN SPEICHERN
    # ======================================

    output_metadata = {
        "source_video": video_path.name,
        "category": highlights.get("category"),
        "topic": highlights.get("topic"),
        "clips_requested": len(clips),
        "clips_created": len(successful_clips),
        "total_render_time_seconds": round(
            total_elapsed_time,
            2
        ),
        "clips": successful_clips
    }

    metadata_path = output_folder / "metadata.json"

    with open(
        metadata_path,
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            output_metadata,
            file,
            ensure_ascii=False,
            indent=4
        )

    print("\n===================================")
    print("VIDEO EDITING ABGESCHLOSSEN")
    print("===================================")

    print(
        f"Erstellte Clips: "
        f"{len(successful_clips)}/{len(clips)}"
    )

    print(
        f"Gesamtlaufzeit: "
        f"{total_elapsed_time:.2f} Sekunden"
    )

    print(f"Gespeichert unter: {output_folder}")
    print("Zusätzliche API-Kosten: $0.00")


# ==========================================
# HAUPTPROGRAMM
# ==========================================

def main():

    highlight_path = (
        HIGHLIGHT_DIR / "test_highlights.json"
    )

    if not highlight_path.exists():

        print("Highlight-Datei nicht gefunden.")
        print(highlight_path)

        return

    process_highlights(highlight_path)


if __name__ == "__main__":
    main()