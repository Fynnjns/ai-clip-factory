import json
import subprocess
import tempfile
import time
from pathlib import Path

import mlx_whisper


# ==========================================
# KONFIGURATION
# ==========================================

BASE_DIR = Path(__file__).resolve().parent

INPUT_DIR = BASE_DIR / "videos" / "input"
TRANSCRIPT_DIR = BASE_DIR / "transcripts"

MODEL = "mlx-community/whisper-large-v3-turbo"


# ==========================================
# AUDIOSPUR EXTRAHIEREN
# ==========================================

def extract_audio(video_path, audio_path):

    print("Extrahiere Audiospur ...")

    command = [
        "ffmpeg",
        "-y",
        "-i", str(video_path),
        "-vn",
        "-ac", "1",
        "-ar", "16000",
        "-c:a", "pcm_s16le",
        str(audio_path)
    ]

    subprocess.run(
        command,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE
    )

    print("Audiospur erfolgreich extrahiert.")


# ==========================================
# VIDEO TRANSKRIBIEREN
# ==========================================

def transcribe_video(video_path):

    start_time = time.time()

    print("\n===================================")
    print("AI CLIP FACTORY")
    print("===================================")
    print(f"Video: {video_path.name}")
    print(f"Modell: {MODEL}")

    with tempfile.TemporaryDirectory() as temp_dir:

        audio_path = Path(temp_dir) / "audio.wav"

        extract_audio(video_path, audio_path)

        print("\nStarte lokale Transkription ...")

        result = mlx_whisper.transcribe(
            str(audio_path),
            path_or_hf_repo=MODEL,
            word_timestamps=True,
            verbose=False
        )

    transcript = {
        "source_video": video_path.name,
        "language": result["language"],
        "text": result["text"],
        "segments": []
    }

    for segment in result["segments"]:

        transcript["segments"].append({
            "id": segment["id"],
            "start": float(segment["start"]),
            "end": float(segment["end"]),
            "text": segment["text"].strip(),
            "words": [
                {
                    "word": word["word"],
                    "start": float(word["start"]),
                    "end": float(word["end"])
                }
                for word in segment.get("words", [])
            ]
        })

    output_path = (
        TRANSCRIPT_DIR / f"{video_path.stem}.json"
    )

    with open(output_path, "w", encoding="utf-8") as file:

        json.dump(
            transcript,
            file,
            ensure_ascii=False,
            indent=4
        )

    elapsed_time = time.time() - start_time

    print("\n===================================")
    print("TRANSKRIPTION ABGESCHLOSSEN")
    print("===================================")
    print(f"Sprache: {transcript['language']}")
    print(f"Segmente: {len(transcript['segments'])}")
    print(f"Laufzeit: {elapsed_time:.2f} Sekunden")
    print(f"Gespeichert: {output_path}")

    print("\nVorschau:")
    print(transcript["text"][:500])


# ==========================================
# HAUPTPROGRAMM
# ==========================================

def main():

    INPUT_DIR.mkdir(parents=True, exist_ok=True)
    TRANSCRIPT_DIR.mkdir(parents=True, exist_ok=True)

    videos = sorted(
        file for file in INPUT_DIR.iterdir()
        if file.is_file()
        and file.suffix.lower() in {
            ".mp4", ".mov", ".mkv", ".webm"
        }
    )

    if not videos:

        print("Keine Videos gefunden.")
        print(f"Lege ein Video hier ab: {INPUT_DIR}")

        return

    for video in videos:

        try:
            transcribe_video(video)

        except subprocess.CalledProcessError as error:

            print(f"FFmpeg-Fehler bei {video.name}:")
            print(error.stderr.decode(errors="replace"))

        except Exception as error:

            print(f"Fehler bei {video.name}: {error}")


if __name__ == "__main__":
    main()