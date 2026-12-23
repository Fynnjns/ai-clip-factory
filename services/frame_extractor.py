import base64
import math
import json
import subprocess
from pathlib import Path

import cv2


# ==========================================
# KONFIGURATION
# ==========================================

BASE_DIR = Path(__file__).resolve().parent.parent

INPUT_DIR = BASE_DIR / "videos" / "input"
FRAME_DIR = BASE_DIR / "frames"

MAX_IMAGE_WIDTH = 768
JPEG_QUALITY = 85

MAX_FRAMES_PER_CALL = 4


# ==========================================
# VIDEOINFORMATIONEN
# ==========================================

def get_video_info(video_path):

    video_path = Path(video_path)

    if not video_path.exists():

        raise FileNotFoundError(video_path)

    result = subprocess.run(
        [
            "ffprobe",
            "-v", "error",
            "-show_format",
            "-show_streams",
            "-of", "json",
            str(video_path)
        ],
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

    fps_raw = stream.get(
        "avg_frame_rate",
        "30/1"
    )

    numerator, denominator = map(
        float,
        fps_raw.split("/")
    )

    fps = (
        numerator / denominator
        if denominator
        else 30.0
    )

    return {
        "filename": video_path.name,
        "duration": float(data["format"]["duration"]),
        "width": int(stream["width"]),
        "height": int(stream["height"]),
        "fps": round(fps, 3)
    }


# ==========================================
# EINZELBILDER EXTRAHIEREN
# ==========================================

def extract_frames(
    video_path,
    timestamps,
    save_images=True
):

    video_path = Path(video_path)

    if not isinstance(timestamps, list):

        raise ValueError(
            "Timestamps must be a list."
        )

    if not 1 <= len(timestamps) <= MAX_FRAMES_PER_CALL:

        raise ValueError(
            f"Request between 1 and "
            f"{MAX_FRAMES_PER_CALL} timestamps."
        )

    video_info = get_video_info(
        video_path
    )

    duration = video_info["duration"]

    validated_timestamps = []

    for timestamp in timestamps:

        timestamp = float(timestamp)

        if not math.isfinite(timestamp):

            raise ValueError(
                "Invalid timestamp."
            )

        if not 0 <= timestamp < duration:

            raise ValueError(
                f"Timestamp {timestamp} is outside "
                f"the video duration of {duration:.2f}s."
            )

        validated_timestamps.append(timestamp)

    output_folder = (
        FRAME_DIR / video_path.stem
    )

    if save_images:

        output_folder.mkdir(
            parents=True,
            exist_ok=True
        )

    cap = cv2.VideoCapture(
        str(video_path)
    )

    if not cap.isOpened():

        raise RuntimeError(
            "Video could not be opened."
        )

    extracted_frames = []

    try:

        for timestamp in validated_timestamps:

            cap.set(
                cv2.CAP_PROP_POS_MSEC,
                timestamp * 1000
            )

            success, frame = cap.read()

            if not success:

                print(
                    f"Frame at {timestamp:.2f}s "
                    "could not be extracted."
                )

                continue

            height, width = frame.shape[:2]

            if width > MAX_IMAGE_WIDTH:

                scale = MAX_IMAGE_WIDTH / width

                frame = cv2.resize(
                    frame,
                    (
                        MAX_IMAGE_WIDTH,
                        max(1, int(height * scale))
                    ),
                    interpolation=cv2.INTER_AREA
                )

            success, encoded = cv2.imencode(
                ".jpg",
                frame,
                [
                    cv2.IMWRITE_JPEG_QUALITY,
                    JPEG_QUALITY
                ]
            )

            if not success:
                continue

            image_bytes = encoded.tobytes()

            filename = (
                f"frame_{timestamp:010.3f}.jpg"
            )

            image_path = (
                output_folder / filename
            )

            if save_images:

                image_path.write_bytes(
                    image_bytes
                )

            image_base64 = (
                base64.b64encode(image_bytes)
                .decode("utf-8")
            )

            extracted_frames.append({
                "timestamp": timestamp,
                "width": frame.shape[1],
                "height": frame.shape[0],
                "filename": filename,
                "image_url": (
                    "data:image/jpeg;base64,"
                    + image_base64
                )
            })

            print(
                f"Frame extrahiert: "
                f"{timestamp:.3f}s"
            )

    finally:

        cap.release()

    return extracted_frames


# ==========================================
# LOKALER TEST
# ==========================================

def main():

    video_path = (
        INPUT_DIR / "test.mp4"
    )

    info = get_video_info(
        video_path
    )

    print("\n===================================")
    print("FRAME EXTRACTION SERVICE")
    print("===================================")

    print(
        json.dumps(
            info,
            indent=4
        )
    )

    timestamps = [
        145.28,
        150.0,
        155.0,
        161.0
    ]

    frames = extract_frames(
        video_path,
        timestamps
    )

    print(
        f"\nExtrahierte Frames: {len(frames)}"
    )

    print(
        f"Gespeichert unter: "
        f"{FRAME_DIR / video_path.stem}"
    )

    print("API-Kosten: $0.00")


if __name__ == "__main__":
    main()