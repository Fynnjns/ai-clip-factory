import argparse
import json
import math
import subprocess
import tempfile
import time
from pathlib import Path

import cv2
import numpy as np


# ==========================================
# KONFIGURATION
# ==========================================

BASE_DIR = Path(__file__).resolve().parent.parent

OUTPUT_DIR = BASE_DIR / "videos" / "output"

TARGET_WIDTH = 1080
TARGET_HEIGHT = 1920
TARGET_FPS = 30

VIDEO_CODEC = "libx264"
AUDIO_CODEC = "aac"

CRF = 20
PRESET = "fast"

DEFAULT_MODE = "blur"

ANALYSIS_WIDTH = 320
SMOOTHING = 0.85
MOTION_THRESHOLD = 18


# ==========================================
# VIDEOINFORMATIONEN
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

    stream = next(
        stream
        for stream in data["streams"]
        if stream["codec_type"] == "video"
    )

    return {
        "width": int(stream["width"]),
        "height": int(stream["height"]),
        "duration": float(data["format"]["duration"])
    }


# ==========================================
# SMART CROP
# BEWEGUNGSANALYSE MIT OPENCV
# ==========================================

def analyze_motion(video_path, crop_width):

    print("Analysiere Bewegungen im Video ...")

    cap = cv2.VideoCapture(str(video_path))

    if not cap.isOpened():
        raise RuntimeError("Video konnte nicht geöffnet werden.")

    fps = cap.get(cv2.CAP_PROP_FPS)

    if not math.isfinite(fps) or fps <= 0:
        cap.release()
        raise RuntimeError("Ungültige Video-Framerate.")

    original_width = int(
        cap.get(cv2.CAP_PROP_FRAME_WIDTH)
    )

    original_height = int(
        cap.get(cv2.CAP_PROP_FRAME_HEIGHT)
    )

    if original_width <= 0 or original_height <= 0:
        cap.release()
        raise RuntimeError("Ungültige Videoauflösung.")

    total_frames = int(
        cap.get(cv2.CAP_PROP_FRAME_COUNT)
    )

    analysis_height = max(
        1,
        int(
            original_height
            * ANALYSIS_WIDTH
            / original_width
        )
    )

    previous_gray = None

    center_x = original_width / 2

    positions = []

    frame_index = 0

    try:

        while True:

            success, frame = cap.read()

            if not success:
                break

            small_frame = cv2.resize(
                frame,
                (ANALYSIS_WIDTH, analysis_height)
            )

            gray = cv2.cvtColor(
                small_frame,
                cv2.COLOR_BGR2GRAY
            )

            gray = cv2.GaussianBlur(
                gray,
                (5, 5),
                0
            )

            if previous_gray is not None:

                difference = cv2.absdiff(
                    gray,
                    previous_gray
                )

                # Große Bildwechsel erkennen.
                # Bei einem Szenenwechsel wird der
                # Bildausschnitt zurückgesetzt.

                scene_change = (
                    float(np.mean(difference)) > 40
                )

                if scene_change:

                    center_x = original_width / 2

                else:

                    _, motion = cv2.threshold(
                        difference,
                        MOTION_THRESHOLD,
                        255,
                        cv2.THRESH_BINARY
                    )

                    # Kleine Bildstörungen entfernen.

                    kernel = np.ones(
                        (3, 3),
                        dtype=np.uint8
                    )

                    motion = cv2.morphologyEx(
                        motion,
                        cv2.MORPH_OPEN,
                        kernel
                    )

                    # Untere und obere Bildränder
                    # weniger stark berücksichtigen.

                    top = int(analysis_height * 0.10)
                    bottom = int(analysis_height * 0.90)

                    motion[:top, :] = 0
                    motion[bottom:, :] = 0

                    moments = cv2.moments(motion)

                    minimum_motion = (
                        ANALYSIS_WIDTH
                        * analysis_height
                        * 255
                        * 0.002
                    )

                    if moments["m00"] > minimum_motion:

                        motion_center = (
                            moments["m10"]
                            / moments["m00"]
                        )

                        target_x = (
                            motion_center
                            / ANALYSIS_WIDTH
                            * original_width
                        )

                        # Leichte Gewichtung der
                        # Bildmitte zur Stabilisierung.

                        target_x = (
                            target_x * 0.85
                            + original_width / 2 * 0.15
                        )

                        center_x = (
                            SMOOTHING * center_x
                            + (1 - SMOOTHING) * target_x
                        )

            crop_x = center_x - crop_width / 2

            crop_x = max(
                0,
                min(
                    crop_x,
                    original_width - crop_width
                )
            )

            # Gerade Pixelkoordinaten für H.264.

            crop_x = int(crop_x / 2) * 2

            timestamp = frame_index / fps

            positions.append({
                "time": timestamp,
                "x": crop_x
            })

            previous_gray = gray

            frame_index += 1

            if (
                total_frames > 0
                and frame_index % 150 == 0
            ):

                progress = (
                    frame_index / total_frames * 100
                )

                print(
                    f"\rBildanalyse: {progress:.1f}%",
                    end="",
                    flush=True
                )

    finally:
        cap.release()

    print("\nBildanalyse abgeschlossen.")

    if not positions:
        raise RuntimeError("Keine Frames analysiert.")

    return positions


# ==========================================
# FFMPEG FILTER: BLUR BACKGROUND
# ==========================================

def build_blur_filter():

    return (
        "[0:v]setsar=1,split=2[bg][fg];"

        "[bg]"
        f"scale={TARGET_WIDTH}:{TARGET_HEIGHT}:"
        "force_original_aspect_ratio=increase,"
        f"crop={TARGET_WIDTH}:{TARGET_HEIGHT},"
        "gblur=sigma=30,"
        "eq=brightness=-0.12:saturation=0.85"
        "[background];"

        "[fg]"
        f"scale={TARGET_WIDTH}:{TARGET_HEIGHT}:"
        "force_original_aspect_ratio=decrease:"
        "force_divisible_by=2"
        "[foreground];"

        "[background][foreground]"
        "overlay=(W-w)/2:(H-h)/2,"
        f"fps={TARGET_FPS},"
        "setsar=1,"
        "format=yuv420p"
        "[outv]"
    )


# ==========================================
# FFMPEG FILTER: CENTER CROP
# ==========================================

def build_center_crop_filter():

    return (
        "[0:v]"
        "setsar=1,"
        f"scale={TARGET_WIDTH}:{TARGET_HEIGHT}:"
        "force_original_aspect_ratio=increase:"
        "force_divisible_by=2,"
        f"crop={TARGET_WIDTH}:{TARGET_HEIGHT},"
        f"fps={TARGET_FPS},"
        "setsar=1,"
        "format=yuv420p"
        "[outv]"
    )


# ==========================================
# FFMPEG FILTER: SMART CROP
# ==========================================

def build_smart_crop_filter(
    video_path,
    video_info,
    temp_dir
):

    source_width = video_info["width"]
    source_height = video_info["height"]

    crop_width = int(
        source_height
        * TARGET_WIDTH
        / TARGET_HEIGHT
    )

    crop_width = max(
        2,
        crop_width // 2 * 2
    )

    crop_height = (
        source_height // 2 * 2
    )

    # Bei bereits schmalen Videos
    # reicht eine normale Konvertierung.

    if crop_width >= source_width:

        return build_center_crop_filter()

    positions = analyze_motion(
        video_path,
        crop_width
    )

    commands_path = (
        Path(temp_dir) / "crop_commands.txt"
    )

    # FFmpeg erhält zeitabhängige
    # Anweisungen zur Crop-Position.

    with open(
        commands_path,
        "w",
        encoding="utf-8"
    ) as file:

        previous_x = None

        for position in positions:

            x = position["x"]

            if x == previous_x:
                continue

            timestamp = position["time"]

            file.write(
                f"{timestamp:.6f} "
                f"crop@tracking x {x};\n"
            )

            previous_x = x

    initial_x = positions[0]["x"]

    return (
        "[0:v]"
        "setsar=1,"
        "sendcmd=f=crop_commands.txt,"
        f"crop@tracking="
        f"w={crop_width}:"
        f"h={crop_height}:"
        f"x={initial_x}:y=0,"
        f"scale={TARGET_WIDTH}:{TARGET_HEIGHT},"
        f"fps={TARGET_FPS},"
        "setsar=1,"
        "format=yuv420p"
        "[outv]"
    )


# ==========================================
# VIDEO RENDERN
# ==========================================

def render_vertical_video(
    video_path,
    output_folder,
    mode
):

    start_time = time.time()

    video_info = get_video_info(video_path)

    output_path = output_folder / (
        f"{video_path.stem}_{mode}_vertical.mp4"
    )

    temporary_path = output_folder / (
        f"{video_path.stem}_{mode}.tmp.mp4"
    )

    print("\n===================================")
    print("SMART REFRAMING")
    print("===================================")

    print(f"Video: {video_path.name}")
    print(f"Modus: {mode}")

    print(
        f"Originalauflösung: "
        f"{video_info['width']}x"
        f"{video_info['height']}"
    )

    print(
        f"Zielauflösung: "
        f"{TARGET_WIDTH}x{TARGET_HEIGHT}"
    )

    with tempfile.TemporaryDirectory() as temp_dir:

        if mode == "blur":

            video_filter = build_blur_filter()

        elif mode == "center":

            video_filter = (
                build_center_crop_filter()
            )

        elif mode == "smart":

            video_filter = build_smart_crop_filter(
                video_path,
                video_info,
                temp_dir
            )

        else:

            raise ValueError(
                f"Unbekannter Modus: {mode}"
            )

        command = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel", "error",

            "-i", str(video_path.resolve()),

            "-filter_complex", video_filter,

            "-map", "[outv]",
            "-map", "0:a:0?",

            "-c:v", VIDEO_CODEC,
            "-preset", PRESET,
            "-crf", str(CRF),

            "-pix_fmt", "yuv420p",

            "-c:a", AUDIO_CODEC,
            "-b:a", "192k",

            "-movflags", "+faststart",

            str(temporary_path.resolve())
        ]

        print("\nRendere Hochformat-Video ...")

        result = subprocess.run(
            command,
            cwd=temp_dir,
            capture_output=True,
            text=True
        )

        if result.returncode != 0:

            temporary_path.unlink(
                missing_ok=True
            )

            raise RuntimeError(result.stderr)

    try:

        rendered_info = get_video_info(
            temporary_path
        )

        if (
            rendered_info["width"] != TARGET_WIDTH
            or rendered_info["height"] != TARGET_HEIGHT
        ):

            raise RuntimeError(
                "Falsche Ausgabeauflösung."
            )

        duration_difference = abs(
            rendered_info["duration"]
            - video_info["duration"]
        )

        if duration_difference > 0.5:

            raise RuntimeError(
                "Die Videolänge weicht zu stark ab."
            )

        temporary_path.replace(output_path)

    except Exception:

        temporary_path.unlink(
            missing_ok=True
        )

        raise

    elapsed_time = time.time() - start_time

    file_size = (
        output_path.stat().st_size
        / (1024 * 1024)
    )

    print("\n===================================")
    print("REFRAMING ERFOLGREICH")
    print("===================================")

    print(f"Datei: {output_path.name}")

    print(
        f"Dauer: "
        f"{rendered_info['duration']:.2f} Sekunden"
    )

    print(
        f"Auflösung: "
        f"{rendered_info['width']}x"
        f"{rendered_info['height']}"
    )

    print(f"Dateigröße: {file_size:.2f} MB")

    print(
        f"Verarbeitungszeit: "
        f"{elapsed_time:.2f} Sekunden"
    )

    print("Zusätzliche API-Kosten: $0.00")

    return {
        "source_file": video_path.name,
        "output_file": output_path.name,
        "mode": mode,
        "width": rendered_info["width"],
        "height": rendered_info["height"],
        "duration": rendered_info["duration"],
        "file_size_mb": round(file_size, 2),
        "processing_time_seconds": round(
            elapsed_time,
            2
        ),
        "status": "rendered"
    }


# ==========================================
# ALLE CLIPS VERARBEITEN
# ==========================================

def process_videos(
    source_folder,
    mode,
    limit=None
):

    start_time = time.time()

    source_folder = Path(
        source_folder
    ).resolve()

    if not source_folder.is_dir():

        print(
            f"Ordner nicht gefunden: "
            f"{source_folder}"
        )

        return

    videos = sorted(
        file
        for file in source_folder.iterdir()
        if file.is_file()
        and file.suffix.lower() == ".mp4"
        and not file.name.endswith(".tmp.mp4")
    )

    if not videos:

        print("Keine MP4-Videos gefunden.")

        return

    if limit is not None:

        videos = videos[:limit]

    output_folder = (
        source_folder / "vertical" / mode
    )

    output_folder.mkdir(
        parents=True,
        exist_ok=True
    )

    successful = []
    failed = []

    print("\n===================================")
    print("AI CLIP FACTORY")
    print("SMART REFRAMING SERVICE")
    print("===================================")

    print(f"Videos: {len(videos)}")
    print(f"Modus: {mode}")
    print(f"Output: {output_folder}")

    for video in videos:

        try:

            metadata = render_vertical_video(
                video,
                output_folder,
                mode
            )

            successful.append(metadata)

        except Exception as error:

            print(
                f"\nFehler bei {video.name}: "
                f"{error}"
            )

            failed.append({
                "file": video.name,
                "error": str(error)
            })

    total_time = time.time() - start_time

    metadata = {
        "mode": mode,
        "aspect_ratio": "9:16",
        "target_width": TARGET_WIDTH,
        "target_height": TARGET_HEIGHT,
        "target_fps": TARGET_FPS,
        "requested_videos": len(videos),
        "rendered_videos": len(successful),
        "failed_videos": failed,
        "total_processing_time_seconds": round(
            total_time,
            2
        ),
        "additional_api_cost_usd": 0.0,
        "videos": successful
    }

    metadata_path = (
        output_folder / "metadata.json"
    )

    with open(
        metadata_path,
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            metadata,
            file,
            indent=4,
            ensure_ascii=False
        )

    print("\n===================================")
    print("SMART REFRAMING ABGESCHLOSSEN")
    print("===================================")

    print(
        f"Erstellte Videos: "
        f"{len(successful)}/{len(videos)}"
    )

    print(f"Fehlgeschlagen: {len(failed)}")

    print(
        f"Gesamtlaufzeit: "
        f"{total_time:.2f} Sekunden"
    )

    print(f"Gespeichert unter: {output_folder}")
    print("Zusätzliche API-Kosten: $0.00")

    return metadata


# ==========================================
# HAUPTPROGRAMM
# ==========================================

def main():

    parser = argparse.ArgumentParser(
        description="AI Clip Factory Smart Reframing"
    )

    parser.add_argument(
        "--mode",
        choices=["blur", "center", "smart"],
        default=DEFAULT_MODE
    )

    parser.add_argument(
        "--source",
        default=str(
            OUTPUT_DIR / "test" / "creative"
        )
    )

    parser.add_argument(
        "--limit",
        type=int,
        default=None
    )

    args = parser.parse_args()

    if args.limit is not None and args.limit < 1:
        parser.error("--limit muss mindestens 1 sein.")

    process_videos(
        args.source,
        args.mode,
        args.limit
    )


if __name__ == "__main__":
    main()