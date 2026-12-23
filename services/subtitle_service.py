import argparse
import bisect
import json
import math
import subprocess
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


# ==========================================
# KONFIGURATION
# ==========================================

BASE_DIR = Path(__file__).resolve().parent.parent

TRANSCRIPT_DIR = BASE_DIR / "transcripts"
OUTPUT_DIR = BASE_DIR / "videos" / "output"

WIDTH = 1080
HEIGHT = 1920
FPS = 30

MAX_WORDS = 4
MAX_CHARACTERS = 32
MAX_WORD_GAP = 0.65

SUBTITLE_FONT_SIZE = 76
TITLE_FONT_SIZE = 88

TITLE_HEIGHT = 280
TITLE_Y = 220

SUBTITLE_HEIGHT = 220
SUBTITLE_Y = 1320

TEXT_COLOR = "#FFFFFF"
HIGHLIGHT_COLOR = "#FFDC35"
OUTLINE_COLOR = "#101010"

STROKE_WIDTH = 5
UPPERCASE = True

VIDEO_CODEC = "libx264"
CRF = 19
PRESET = "fast"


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


def get_font(size):

    font_paths = [
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Black.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
        "/Library/Fonts/Arial Bold.ttf"
    ]

    for path in font_paths:

        if Path(path).exists():

            return ImageFont.truetype(
                path,
                size
            )

    return ImageFont.load_default(size=size)


def get_video_duration(video_path):

    result = subprocess.run(
        [
            "ffprobe",
            "-v", "error",
            "-show_entries", "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(video_path)
        ],
        capture_output=True,
        text=True,
        check=True
    )

    return float(result.stdout.strip())


# ==========================================
# WHISPER-WÖRTER EXTRAHIEREN
# ==========================================

def extract_words(transcript):

    words = []

    for segment in transcript.get("segments", []):

        for word in segment.get("words", []):

            try:

                text = word["word"].strip()

                start = float(word["start"])
                end = float(word["end"])

                if not text:
                    continue

                if not (
                    math.isfinite(start)
                    and math.isfinite(end)
                    and 0 <= start < end
                ):
                    continue

                words.append({
                    "text": text,
                    "start": start,
                    "end": end
                })

            except (KeyError, ValueError, TypeError):

                continue

    return sorted(
        words,
        key=lambda word: word["start"]
    )


# ==========================================
# ZEITSTEMPEL AUF NEUE TIMELINE ÜBERTRAGEN
# ==========================================

def remap_words(original_words, scenes):

    remapped_words = []

    timeline_position = 0.0

    for scene_index, scene in enumerate(scenes):

        source_start = float(scene["start"])
        source_end = float(scene["end"])

        scene_duration = (
            source_end - source_start
        )

        output_start = float(
            scene.get(
                "output_start",
                timeline_position
            )
        )

        output_end = (
            output_start + scene_duration
        )

        for word in original_words:

            # Wörter außerhalb der Szene ignorieren.

            if word["end"] <= source_start:
                continue

            if word["start"] >= source_end:
                break

            clipped_start = max(
                word["start"],
                source_start
            )

            clipped_end = min(
                word["end"],
                source_end
            )

            if clipped_end <= clipped_start:
                continue

            new_start = (
                output_start
                + clipped_start
                - source_start
            )

            new_end = (
                output_start
                + clipped_end
                - source_start
            )

            remapped_words.append({
                "text": word["text"],
                "start": round(new_start, 4),
                "end": round(new_end, 4),
                "scene": scene_index,
                "scene_end": output_end
            })

        timeline_position = output_end

    return sorted(
        remapped_words,
        key=lambda word: word["start"]
    )


# ==========================================
# WÖRTER ZU UNTERTITELN GRUPPIEREN
# ==========================================

def create_caption_groups(words):

    groups = []
    current = []

    def finish_group():

        if not current:
            return

        groups.append({
            "start": current[0]["start"],
            "end": min(
                current[-1]["end"] + 0.15,
                current[-1]["scene_end"]
            ),
            "words": current.copy()
        })

        current.clear()

    for word in words:

        if current:

            previous = current[-1]

            gap = (
                word["start"]
                - previous["end"]
            )

            character_count = len(
                " ".join(
                    item["text"]
                    for item in current + [word]
                )
            )

            should_split = (
                len(current) >= MAX_WORDS
                or gap > MAX_WORD_GAP
                or word["scene"] != previous["scene"]
                or character_count > MAX_CHARACTERS
                or previous["text"].endswith(
                    (".", "!", "?")
                )
            )

            if should_split:
                finish_group()

        current.append(word)

    finish_group()

    # Überlappungen zwischen Gruppen vermeiden.

    for index in range(len(groups) - 1):

        groups[index]["end"] = min(
            groups[index]["end"],
            groups[index + 1]["start"]
        )

    return groups


# ==========================================
# TITEL RENDERN
# ==========================================

def wrap_title(text, font, max_width):

    image = Image.new("RGBA", (WIDTH, TITLE_HEIGHT))
    draw = ImageDraw.Draw(image)

    lines = []
    current_line = ""

    for word in text.split():

        candidate = (
            f"{current_line} {word}"
        ).strip()

        if (
            current_line
            and draw.textlength(
                candidate,
                font=font
            ) > max_width
        ):

            lines.append(current_line)
            current_line = word

        else:

            current_line = candidate

    if current_line:
        lines.append(current_line)

    return lines


def render_title(title, output_path):

    image = Image.new(
        "RGBA",
        (WIDTH, TITLE_HEIGHT),
        (0, 0, 0, 0)
    )

    if not title:

        image.save(output_path)
        return

    draw = ImageDraw.Draw(image)

    title = title.upper()

    font_size = TITLE_FONT_SIZE

    while True:

        font = get_font(font_size)

        lines = wrap_title(
            title,
            font,
            WIDTH - 140
        )

        if len(lines) <= 3 or font_size <= 36:
            break

        font_size -= 4

    line_height = int(font_size * 1.20)

    total_height = len(lines) * line_height

    y = max(
        10,
        (TITLE_HEIGHT - total_height) / 2
    )

    for index, line in enumerate(lines):

        color = (
            HIGHLIGHT_COLOR
            if index == len(lines) - 1
            else TEXT_COLOR
        )

        text_width = draw.textlength(
            line,
            font=font
        )

        x = (
            WIDTH - text_width
        ) / 2

        draw.text(
            (x, y),
            line,
            font=font,
            fill=color,
            stroke_width=STROKE_WIDTH,
            stroke_fill=OUTLINE_COLOR,
            anchor="lt"
        )

        y += line_height

    image.save(output_path)


# ==========================================
# ANIMIERTE UNTERTITEL RENDERN
# ==========================================

def render_caption(group, active_index):

    image = Image.new(
        "RGBA",
        (WIDTH, SUBTITLE_HEIGHT),
        (0, 0, 0, 0)
    )

    draw = ImageDraw.Draw(image)

    texts = [
        word["text"].upper()
        if UPPERCASE
        else word["text"]

        for word in group["words"]
    ]

    font_size = SUBTITLE_FONT_SIZE

    # Schriftgröße an verfügbare Breite anpassen.

    while True:

        font = get_font(font_size)

        space_width = draw.textlength(
            " ",
            font=font
        )

        widths = [
            draw.textlength(
                text,
                font=font
            )
            for text in texts
        ]

        total_width = (
            sum(widths)
            + space_width * (len(texts) - 1)
        )

        if (
            total_width <= WIDTH - 140
            or font_size <= 28
        ):
            break

        font_size -= 3

    x = (
        WIDTH - total_width
    ) / 2

    y = (
        SUBTITLE_HEIGHT - font_size
    ) / 2

    for index, text in enumerate(texts):

        color = (
            HIGHLIGHT_COLOR
            if index == active_index
            else TEXT_COLOR
        )

        draw.text(
            (x, y),
            text,
            font=font,
            fill=color,
            stroke_width=STROKE_WIDTH,
            stroke_fill=OUTLINE_COLOR,
            anchor="lt"
        )

        x += widths[index] + space_width

    return image.tobytes()


# ==========================================
# UNTERTITEL-ZUSTAND PRO FRAME BESTIMMEN
# ==========================================

def get_caption_state(
    timestamp,
    groups,
    group_starts
):

    group_index = (
        bisect.bisect_right(
            group_starts,
            timestamp
        ) - 1
    )

    if group_index < 0:
        return None

    group = groups[group_index]

    if timestamp >= group["end"]:
        return None

    active_index = -1

    for index, word in enumerate(
        group["words"]
    ):

        if (
            word["start"]
            <= timestamp
            < word["end"]
        ):

            active_index = index
            break

    return group_index, active_index


# ==========================================
# VIDEO MIT UNTERTITELN RENDERN
# ==========================================

def render_subtitled_video(
    video_path,
    output_path,
    title,
    groups
):

    duration = get_video_duration(
        video_path
    )

    total_frames = math.ceil(
        duration * FPS
    )

    group_starts = [
        group["start"]
        for group in groups
    ]

    blank_frame = Image.new(
        "RGBA",
        (WIDTH, SUBTITLE_HEIGHT),
        (0, 0, 0, 0)
    ).tobytes()

    temporary_path = (
        output_path.parent
        / f"{output_path.stem}.tmp.mp4"
    )

    with tempfile.TemporaryDirectory() as temp_dir:

        title_path = (
            Path(temp_dir) / "title.png"
        )

        render_title(
            title,
            title_path
        )

        filter_complex = (
            "[0:v]fps=30,setsar=1[base];"

            "[base][1:v]"
            f"overlay=0:{TITLE_Y}:"
            "eof_action=repeat"
            "[titled];"

            "[titled][2:v]"
            f"overlay=0:{SUBTITLE_Y}:"
            "eof_action=pass,"
            "format=yuv420p"
            "[outv]"
        )

        command = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel", "error",

            "-i", str(video_path),

            "-i", str(title_path),

            "-f", "rawvideo",
            "-pixel_format", "rgba",
            "-video_size",
            f"{WIDTH}x{SUBTITLE_HEIGHT}",
            "-framerate", str(FPS),
            "-i", "pipe:0",

            "-filter_complex",
            filter_complex,

            "-map", "[outv]",
            "-map", "0:a:0?",

            "-c:v", VIDEO_CODEC,
            "-preset", PRESET,
            "-crf", str(CRF),

            "-pix_fmt", "yuv420p",

            "-c:a", "copy",

            "-t", f"{duration:.6f}",

            "-movflags", "+faststart",

            str(temporary_path)
        ]

        with tempfile.TemporaryFile() as error_log:

            process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=error_log
            )

            previous_state = None
            previous_frame = blank_frame

            try:

                for frame_index in range(
                    total_frames
                ):

                    timestamp = (
                        frame_index / FPS
                    )

                    state = get_caption_state(
                        timestamp,
                        groups,
                        group_starts
                    )

                    # Nur bei Textänderungen neu zeichnen.

                    if state != previous_state:

                        if state is None:

                            previous_frame = blank_frame

                        else:

                            group_index, active_index = state

                            previous_frame = render_caption(
                                groups[group_index],
                                active_index
                            )

                        previous_state = state

                    process.stdin.write(
                        previous_frame
                    )

                    if frame_index % 90 == 0:

                        progress = (
                            frame_index
                            / total_frames
                            * 100
                        )

                        print(
                            f"\rRendering: {progress:.1f}%",
                            end="",
                            flush=True
                        )

                process.stdin.close()

                return_code = process.wait()

            except Exception:

                if process.stdin:

                    try:
                        process.stdin.close()
                    except Exception:
                        pass

                process.kill()
                process.wait()

                error_log.seek(0)

                error_message = error_log.read().decode(
                    errors="replace"
                )

                temporary_path.unlink(
                    missing_ok=True
                )

                if error_message:
                    print(error_message)

                raise

            if return_code != 0:

                error_log.seek(0)

                error_message = error_log.read().decode(
                    errors="replace"
                )

                temporary_path.unlink(
                    missing_ok=True
                )

                raise RuntimeError(
                    error_message
                )

    actual_duration = get_video_duration(
        temporary_path
    )

    if abs(actual_duration - duration) > 0.5:

        temporary_path.unlink(
            missing_ok=True
        )

        raise RuntimeError(
            "Die Videolänge hat sich unerwartet verändert."
        )

    temporary_path.replace(output_path)

    print("\rRendering: 100.0%")

    return actual_duration


# ==========================================
# EINEN CLIP VERARBEITEN
# ==========================================

def process_clip(
    video_path,
    edit,
    original_words,
    output_folder,
    show_title
):

    start_time = time.time()

    print("\n===================================")
    print("AUTOMATISCHE UNTERTITEL")
    print("===================================")

    print(f"Video: {video_path.name}")
    print(f"Titel: {edit.get('title', '')}")

    remapped_words = remap_words(
        original_words,
        edit["scenes"]
    )

    if not remapped_words:

        raise ValueError(
            "Keine passenden Wort-Zeitstempel gefunden."
        )

    groups = create_caption_groups(
        remapped_words
    )

    print(
        f"Wörter: {len(remapped_words)}"
    )

    print(
        f"Untertitel-Gruppen: {len(groups)}"
    )

    output_path = output_folder / (
        f"{video_path.stem}_subtitled.mp4"
    )

    subtitle_json_path = output_folder / (
        f"{video_path.stem}_subtitles.json"
    )

    save_json(
        subtitle_json_path,
        {
            "source_file": video_path.name,
            "words": remapped_words,
            "groups": groups
        }
    )

    title = (
        edit.get("title", "")
        if show_title
        else ""
    )

    duration = render_subtitled_video(
        video_path,
        output_path,
        title,
        groups
    )

    elapsed_time = (
        time.time() - start_time
    )

    file_size_mb = (
        output_path.stat().st_size
        / (1024 * 1024)
    )

    print("\nUntertitel erfolgreich hinzugefügt.")

    print(f"Datei: {output_path.name}")
    print(f"Dauer: {duration:.2f} Sekunden")
    print(f"Dateigröße: {file_size_mb:.2f} MB")

    print(
        f"Laufzeit: {elapsed_time:.2f} Sekunden"
    )

    print("Zusätzliche API-Kosten: $0.00")

    return {
        **edit,
        "vertical_source_file": video_path.name,
        "output_file": output_path.name,
        "subtitle_file": subtitle_json_path.name,
        "subtitle_words": len(remapped_words),
        "subtitle_groups": len(groups),
        "actual_duration": duration,
        "file_size_mb": round(file_size_mb, 2),
        "render_time_seconds": round(
            elapsed_time,
            2
        ),
        "status": "rendered"
    }


# ==========================================
# ALLE CLIPS VERARBEITEN
# ==========================================

def process_videos(
    project_name,
    limit=None,
    show_title=True
):

    start_time = time.time()

    creative_folder = (
        OUTPUT_DIR
        / project_name
        / "creative"
    )

    source_folder = (
        creative_folder
        / "vertical"
        / "blur"
    )

    output_folder = (
        creative_folder
        / "final"
    )

    transcript_path = (
        TRANSCRIPT_DIR
        / f"{project_name}.json"
    )

    creative_metadata_path = (
        creative_folder / "metadata.json"
    )

    vertical_metadata_path = (
        source_folder / "metadata.json"
    )

    required_files = [
        transcript_path,
        creative_metadata_path,
        vertical_metadata_path
    ]

    for path in required_files:

        if not path.exists():

            raise FileNotFoundError(
                f"Datei nicht gefunden: {path}"
            )

    transcript = load_json(
        transcript_path
    )

    creative_metadata = load_json(
        creative_metadata_path
    )

    vertical_metadata = load_json(
        vertical_metadata_path
    )

    original_words = extract_words(
        transcript
    )

    if not original_words:

        raise ValueError(
            "Das Transkript enthält keine Wort-Zeitstempel."
        )

    edit_map = {
        edit["output_file"]: edit

        for edit in creative_metadata.get(
            "edits",
            []
        )
    }

    available_videos = sorted(
        vertical_metadata.get(
            "videos",
            []
        ),
        key=lambda video: video["output_file"]
    )

    if limit is not None:

        available_videos = (
            available_videos[:limit]
        )

    output_folder.mkdir(
        parents=True,
        exist_ok=True
    )

    successful = []
    failed = []

    print("\n===================================")
    print("AI CLIP FACTORY")
    print("SUBTITLE SERVICE")
    print("===================================")

    print(
        f"Originalwörter: {len(original_words)}"
    )

    print(
        f"Videos: {len(available_videos)}"
    )

    print(
        f"Automatischer Titel: {show_title}"
    )

    for video in available_videos:

        try:

            source_name = video["source_file"]

            edit = edit_map.get(
                source_name
            )

            if edit is None:

                raise ValueError(
                    "Kein passender Schnittplan gefunden."
                )

            video_path = (
                source_folder
                / Path(video["output_file"]).name
            )

            if not video_path.exists():

                raise FileNotFoundError(
                    video_path
                )

            result = process_clip(
                video_path,
                edit,
                original_words,
                output_folder,
                show_title
            )

            successful.append(result)

        except Exception as error:

            print(f"\nFehler: {error}")

            failed.append({
                "file": video.get("output_file"),
                "error": str(error)
            })

    total_time = (
        time.time() - start_time
    )

    metadata = {
        "project": project_name,
        "mode": "blur_with_subtitles",
        "aspect_ratio": "9:16",
        "width": WIDTH,
        "height": HEIGHT,
        "fps": FPS,
        "requested_videos": len(available_videos),
        "rendered_videos": len(successful),
        "failed_videos": failed,
        "additional_api_cost_usd": 0.0,
        "runtime_seconds": round(total_time, 2),
        "videos": successful
    }

    save_json(
        output_folder / "metadata.json",
        metadata
    )

    print("\n===================================")
    print("SUBTITLE SERVICE ABGESCHLOSSEN")
    print("===================================")

    print(
        f"Erstellte Videos: "
        f"{len(successful)}/{len(available_videos)}"
    )

    print(
        f"Fehlgeschlagene Videos: {len(failed)}"
    )

    print(
        f"Gesamtlaufzeit: {total_time:.2f} Sekunden"
    )

    print(f"Gespeichert unter: {output_folder}")

    print("Zusätzliche API-Kosten: $0.00")

    return metadata


# ==========================================
# HAUPTPROGRAMM
# ==========================================

def main():

    parser = argparse.ArgumentParser(
        description="AI Clip Factory Subtitle Service"
    )

    parser.add_argument(
        "--project",
        default="test"
    )

    parser.add_argument(
        "--limit",
        type=int,
        default=None
    )

    parser.add_argument(
        "--no-title",
        action="store_true"
    )

    args = parser.parse_args()

    if args.limit is not None and args.limit < 1:

        parser.error(
            "--limit muss mindestens 1 sein."
        )

    process_videos(
        project_name=args.project,
        limit=args.limit,
        show_title=not args.no_title
    )


if __name__ == "__main__":
    main()