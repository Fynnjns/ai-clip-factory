import argparse
import copy
import json
import math
import subprocess
import tempfile
import time
import sys
from pathlib import Path

from PIL import Image, ImageDraw


# ==========================================
# PROJEKTPFAD UND BESTEHENDE SERVICES
# ==========================================

BASE_DIR = Path(__file__).resolve().parent.parent

sys.path.insert(0, str(BASE_DIR))

from services.subtitle_service import (
    extract_words,
    remap_words,
    create_caption_groups,
    render_subtitled_video,
    get_video_duration,
    get_font
)


# ==========================================
# KONFIGURATION
# ==========================================

OUTPUT_DIR = BASE_DIR / "videos" / "output"
TRANSCRIPT_DIR = BASE_DIR / "transcripts"

WIDTH = 1080
HEIGHT = 1920
FPS = 30

VIDEO_CODEC = "libx264"
PRESET = "fast"
CRF = 19

# Maximaler Zoom: 2,5 Prozent
ZOOM_STRENGTH = 0.025
ZOOM_DURATION = 2.5

# Slow Motion
SLOW_MOTION_SPEED = 0.75
SLOW_MOTION_DURATION = 2.0

# Flash
FLASH_DURATION = 0.10
FLASH_INTENSITY = 0.18

# Impact Text
IMPACT_DURATION = 2.5
IMPACT_FONT_SIZE = 110
IMPACT_COLOR = "#FFDC35"
IMPACT_Y = 480
IMPACT_HEIGHT = 170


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


def run_ffmpeg(command):

    result = subprocess.run(
        command,
        capture_output=True,
        text=True
    )

    if result.returncode != 0:

        raise RuntimeError(
            result.stderr
        )


def has_audio(video_path):

    result = subprocess.run(
        [
            "ffprobe",
            "-v", "error",
            "-select_streams", "a:0",
            "-show_entries", "stream=index",
            "-of", "csv=p=0",
            str(video_path)
        ],
        capture_output=True,
        text=True,
        check=True
    )

    return bool(result.stdout.strip())


# ==========================================
# EFFECT PLAN ERSTELLEN
# ==========================================

def create_effect_plan(
    edit,
    duration,
    mode,
    impact_text
):

    scenes = edit["scenes"]

    # Letzte Szene als besonderer Höhepunkt.
    # Dies ist eine feste Testregel, keine KI-Analyse.

    payoff_scene = scenes[-1]

    payoff_start = float(
        payoff_scene["output_start"]
    )

    scene_starts = [
        float(scene["output_start"])
        for scene in scenes[1:]
    ]

    effects = []

    if mode in ["zoom", "all"]:

        effects.append({
            "type": "zoom",
            "start": payoff_start,
            "end": min(
                payoff_start + ZOOM_DURATION,
                duration
            ),
            "strength": ZOOM_STRENGTH
        })

    if mode in ["slow", "all"]:

        slow_start = payoff_start

        slow_end = min(
            slow_start + SLOW_MOTION_DURATION,
            duration
        )

        if slow_end > slow_start:

            effects.append({
                "type": "slow_motion",
                "start": slow_start,
                "end": slow_end,
                "speed": SLOW_MOTION_SPEED
            })

    if mode in ["flash", "all"]:

        for timestamp in scene_starts:

            if timestamp + FLASH_DURATION <= duration:

                effects.append({
                    "type": "flash",
                    "start": timestamp,
                    "end": timestamp + FLASH_DURATION,
                    "intensity": FLASH_INTENSITY
                })

    if mode in ["impact", "all"]:

        effects.append({
            "type": "impact_text",
            "start": payoff_start,
            "end": min(
                payoff_start + IMPACT_DURATION,
                duration
            ),
            "text": impact_text
        })

    return effects


# ==========================================
# ZEITLUPEN-TIMELINE ERSTELLEN
# ==========================================

def build_speed_sections(duration, effects):

    slow_effects = sorted(
        [
            effect
            for effect in effects
            if effect["type"] == "slow_motion"
        ],
        key=lambda effect: effect["start"]
    )

    sections = []

    position = 0.0

    for effect in slow_effects:

        start = float(effect["start"])
        end = float(effect["end"])
        speed = float(effect["speed"])

        if not (
            position <= start < end <= duration
        ):

            raise ValueError(
                "Ungültiger Slow-Motion-Bereich."
            )

        if not 0.5 <= speed <= 1.0:

            raise ValueError(
                "Ungültige Slow-Motion-Geschwindigkeit."
            )

        if start > position:

            sections.append({
                "start": position,
                "end": start,
                "speed": 1.0
            })

        sections.append({
            "start": start,
            "end": end,
            "speed": speed
        })

        position = end

    if position < duration:

        sections.append({
            "start": position,
            "end": duration,
            "speed": 1.0
        })

    return sections


# ==========================================
# ZEITSTEMPEL NACH ZEITLUPE UMBERECHNEN
# ==========================================

def transform_timestamp(timestamp, sections):

    timestamp = max(
        0.0,
        float(timestamp)
    )

    new_position = 0.0

    for section in sections:

        start = section["start"]
        end = section["end"]
        speed = section["speed"]

        if timestamp <= start:

            break

        consumed = min(
            timestamp,
            end
        ) - start

        new_position += consumed / speed

        if timestamp <= end:

            break

    return round(
        new_position,
        6
    )


def transform_words(words, sections):

    transformed = []

    for word in words:

        new_word = copy.deepcopy(word)

        for key in ["start", "end", "scene_end"]:

            if key in new_word:

                new_word[key] = transform_timestamp(
                    new_word[key],
                    sections
                )

        if new_word["end"] > new_word["start"]:

            transformed.append(new_word)

    return transformed


def transform_effects(effects, sections):

    transformed = []

    for effect in effects:

        if effect["type"] == "slow_motion":

            continue

        new_effect = copy.deepcopy(effect)

        new_effect["start"] = transform_timestamp(
            effect["start"],
            sections
        )

        new_effect["end"] = transform_timestamp(
            effect["end"],
            sections
        )

        if new_effect["end"] > new_effect["start"]:

            transformed.append(new_effect)

    return transformed


# ==========================================
# SLOW MOTION RENDERN
# ==========================================

def render_speed_effects(
    input_path,
    output_path,
    sections
):

    audio_available = has_audio(
        input_path
    )

    filters = []

    number_of_sections = len(sections)

    if number_of_sections > 1:

        video_labels = "".join(
            f"[vin{i}]"
            for i in range(number_of_sections)
        )

        filters.append(
            f"[0:v]split={number_of_sections}"
            f"{video_labels}"
        )

        if audio_available:

            audio_labels = "".join(
                f"[ain{i}]"
                for i in range(number_of_sections)
            )

            filters.append(
                f"[0:a]asplit={number_of_sections}"
                f"{audio_labels}"
            )

    concat_inputs = []

    for index, section in enumerate(sections):

        start = section["start"]
        end = section["end"]
        speed = section["speed"]

        video_input = (
            f"[vin{index}]"
            if number_of_sections > 1
            else "[0:v]"
        )

        filters.append(
            f"{video_input}"
            f"trim=start={start:.6f}:end={end:.6f},"
            f"setpts=(PTS-STARTPTS)/{speed},"
            "setsar=1"
            f"[v{index}]"
        )

        concat_inputs.append(
            f"[v{index}]"
        )

        if audio_available:

            audio_input = (
                f"[ain{index}]"
                if number_of_sections > 1
                else "[0:a]"
            )

            filters.append(
                f"{audio_input}"
                f"atrim=start={start:.6f}:end={end:.6f},"
                "asetpts=PTS-STARTPTS,"
                f"atempo={speed},"
                "aresample=48000"
                f"[a{index}]"
            )

            concat_inputs.append(
                f"[a{index}]"
            )

    if audio_available:

        filters.append(
            "".join(concat_inputs)
            + f"concat=n={number_of_sections}:v=1:a=1"
            + "[joinedv][outa]"
        )

    else:

        filters.append(
            "".join(concat_inputs)
            + f"concat=n={number_of_sections}:v=1:a=0"
            + "[joinedv]"
        )

    filters.append(
        f"[joinedv]fps={FPS},"
        "format=yuv420p[outv]"
    )

    command = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel", "error",

        "-i", str(input_path),

        "-filter_complex",
        ";".join(filters),

        "-map", "[outv]"
    ]

    if audio_available:

        command.extend([
            "-map", "[outa]"
        ])

    command.extend([
        "-c:v", VIDEO_CODEC,
        "-preset", PRESET,
        "-crf", str(CRF),

        "-c:a", "aac",
        "-b:a", "192k",

        "-movflags", "+faststart",

        str(output_path)
    ])

    run_ffmpeg(command)


# ==========================================
# IMPACT TEXT ALS PNG RENDERN
# ==========================================

def render_impact_text(text, image_path):

    image = Image.new(
        "RGBA",
        (WIDTH, IMPACT_HEIGHT),
        (0, 0, 0, 0)
    )

    draw = ImageDraw.Draw(image)

    text = text.upper().strip()

    font_size = IMPACT_FONT_SIZE

    while True:

        font = get_font(font_size)

        text_width = draw.textlength(
            text,
            font=font
        )

        if text_width <= WIDTH - 100:

            break

        font_size -= 4

        if font_size < 24:

            raise ValueError(
                "Impact-Text ist zu lang."
            )

    draw.text(
        (WIDTH / 2, IMPACT_HEIGHT / 2),
        text,
        font=font,
        fill=IMPACT_COLOR,
        stroke_width=7,
        stroke_fill="#111111",
        anchor="mm"
    )

    image.save(image_path)


# ==========================================
# ZOOM-FILTER
# ==========================================

def build_zoom_filter(effect):

    start = effect["start"]
    end = effect["end"]
    strength = effect["strength"]

    duration = end - start

    # Sinuskurve:
    # Beginnt bei 1.0, zoomt langsam hinein
    # und kehrt sanft zum Original zurück.

    expression = (
        f"1+{strength}*"
        f"if(between(on/{FPS},{start},{end}),"
        f"sin(PI*(on/{FPS}-{start})/{duration}),0)"
    )

    return (
        "zoompan="
        f"z='{expression}':"
        "x='iw/2-iw/zoom/2':"
        "y='ih/2-ih/zoom/2':"
        "d=1:"
        f"s={WIDTH}x{HEIGHT}:"
        f"fps={FPS}"
    )


# ==========================================
# VISUELLE EFFEKTE RENDERN
# ==========================================

def render_visual_effects(
    input_path,
    output_path,
    effects,
    temp_dir
):

    duration = get_video_duration(
        input_path
    )

    command = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel", "error",

        "-i", str(input_path)
    ]

    impact_effects = [
        effect
        for effect in effects
        if effect["type"] == "impact_text"
    ]

    for index, effect in enumerate(impact_effects):

        image_path = (
            Path(temp_dir)
            / f"impact_{index}.png"
        )

        render_impact_text(
            effect["text"],
            image_path
        )

        command.extend([
            "-loop", "1",
            "-framerate", str(FPS),
            "-i", str(image_path)
        ])

    video_filters = [
        f"fps={FPS}",
        "setsar=1"
    ]

    # ======================================
    # ZOOM
    # ======================================

    for effect in effects:

        if effect["type"] == "zoom":

            video_filters.append(
                build_zoom_filter(effect)
            )

    # ======================================
    # FLASH AN SZENENGRENZEN
    # ======================================

    for effect in effects:

        if effect["type"] == "flash":

            start = effect["start"]
            end = effect["end"]
            intensity = effect["intensity"]

            video_filters.append(
                "drawbox="
                "x=0:y=0:w=iw:h=ih:"
                f"color=white@{intensity}:"
                "t=fill:"
                f"enable='between(t,{start},{end})'"
            )

    filters = [
        "[0:v]"
        + ",".join(video_filters)
        + "[base]"
    ]

    current_label = "[base]"

    # ======================================
    # ANIMIERTER IMPACT TEXT
    # ======================================

    for index, effect in enumerate(impact_effects):

        input_index = index + 1

        start = effect["start"]
        end = effect["end"]

        fade_duration = min(
            0.25,
            (end - start) / 3
        )

        fade_out_start = (
            end - fade_duration
        )

        filters.append(
            f"[{input_index}:v]"
            "format=rgba,"
            f"fade=t=in:st={start}:"
            f"d={fade_duration}:alpha=1,"
            f"fade=t=out:st={fade_out_start}:"
            f"d={fade_duration}:alpha=1"
            f"[impact{index}]"
        )

        next_label = f"[overlay{index}]"

        filters.append(
            f"{current_label}[impact{index}]"
            f"overlay=0:{IMPACT_Y}:"
            "shortest=1:"
            f"enable='between(t,{start},{end})'"
            f"{next_label}"
        )

        current_label = next_label

    filters.append(
        f"{current_label}"
        "format=yuv420p[outv]"
    )

    command.extend([
        "-filter_complex",
        ";".join(filters),

        "-map", "[outv]",
        "-map", "0:a:0?",

        "-c:v", VIDEO_CODEC,
        "-preset", PRESET,
        "-crf", str(CRF),

        "-c:a", "copy",

        "-t", f"{duration:.6f}",

        "-movflags", "+faststart",

        str(output_path)
    ])

    run_ffmpeg(command)


# ==========================================
# DYNAMIC EFFECTS SERVICE
# ==========================================

def process_edit(
    project_name,
    edit_id,
    mode,
    impact_text
):

    start_time = time.time()

    creative_folder = (
        OUTPUT_DIR
        / project_name
        / "creative"
    )

    vertical_folder = (
        creative_folder
        / "vertical"
        / "blur"
    )

    transcript = load_json(
        TRANSCRIPT_DIR / f"{project_name}.json"
    )

    creative_metadata = load_json(
        creative_folder / "metadata.json"
    )

    vertical_metadata = load_json(
        vertical_folder / "metadata.json"
    )

    edit = next(
        (
            item
            for item in creative_metadata["edits"]
            if item["id"] == edit_id
        ),
        None
    )

    if edit is None:

        raise ValueError(
            f"Creative Edit {edit_id} nicht gefunden."
        )

    vertical_entry = next(
        (
            item
            for item in vertical_metadata["videos"]
            if item["source_file"] == edit["output_file"]
        ),
        None
    )

    if vertical_entry is None:

        raise ValueError(
            "Kein passendes Blur-Video gefunden. "
            "Zuerst smart_reframing.py ausführen."
        )

    input_path = (
        vertical_folder
        / Path(vertical_entry["output_file"]).name
    )

    if not input_path.exists():

        raise FileNotFoundError(input_path)

    duration = get_video_duration(
        input_path
    )

    if not math.isfinite(duration) or duration <= 0:

        raise ValueError(
            "Ungültige Videolänge."
        )

    impact_text = (
        impact_text
        or edit.get("title", "HIGHLIGHT")
    )

    output_folder = (
        creative_folder
        / "effects"
        / f"edit_{edit_id:02d}"
        / mode
    )

    output_folder.mkdir(
        parents=True,
        exist_ok=True
    )

    print("\n===================================")
    print("AI CLIP FACTORY")
    print("DYNAMIC EFFECTS SERVICE")
    print("===================================")

    print(f"Creative Edit: {edit_id}")
    print(f"Titel: {edit['title']}")
    print(f"Modus: {mode}")
    print(f"Originaldauer: {duration:.2f}s")

    # ======================================
    # EFFECT PLAN
    # ======================================

    effects = create_effect_plan(
        edit,
        duration,
        mode,
        impact_text
    )

    print("\nGeplante Effekte:")

    for effect in effects:

        print(
            f"  {effect['type']}: "
            f"{effect['start']:.2f}s - "
            f"{effect['end']:.2f}s"
        )

    sections = build_speed_sections(
        duration,
        effects
    )

    expected_duration = sum(
        (
            section["end"]
            - section["start"]
        ) / section["speed"]

        for section in sections
    )

    adjusted_effects = transform_effects(
        effects,
        sections
    )

    # ======================================
    # WORT-ZEITSTEMPEL ANPASSEN
    # ======================================

    original_words = extract_words(
        transcript
    )

    remapped_words = remap_words(
        original_words,
        edit["scenes"]
    )

    adjusted_words = transform_words(
        remapped_words,
        sections
    )

    if not adjusted_words:

        raise ValueError(
            "Keine Untertitel-Wörter vorhanden."
        )

    caption_groups = create_caption_groups(
        adjusted_words
    )

    output_path = output_folder / (
        f"creative_{edit_id:02d}_{mode}_final.mp4"
    )

    # ======================================
    # RENDERING
    # ======================================

    with tempfile.TemporaryDirectory() as temp_dir:

        temp_dir = Path(temp_dir)

        working_video = input_path

        if any(
            effect["type"] == "slow_motion"
            for effect in effects
        ):

            print("\nSCHRITT 1: Slow Motion rendern ...")

            speed_video = (
                temp_dir / "speed_video.mp4"
            )

            render_speed_effects(
                working_video,
                speed_video,
                sections
            )

            working_video = speed_video

        else:

            print("\nSCHRITT 1: Keine Zeitlupe notwendig.")

        # Kleine Abweichungen durch Frame-Rundung
        # sind möglich, größere werden abgelehnt.

        speed_duration = get_video_duration(
            working_video
        )

        if abs(
            speed_duration - expected_duration
        ) > 0.5:

            raise RuntimeError(
                "Unerwartete Dauer nach Zeitanpassung."
            )

        # ==================================
        # VISUELLE EFFEKTE
        # ==================================

        if adjusted_effects:

            print(
                "\nSCHRITT 2: Visuelle Effekte rendern ..."
            )

            effects_video = (
                temp_dir / "effects_video.mp4"
            )

            render_visual_effects(
                working_video,
                effects_video,
                adjusted_effects,
                temp_dir
            )

            working_video = effects_video

        else:

            print(
                "\nSCHRITT 2: Keine zusätzlichen Effekte."
            )

        # ==================================
        # UNTERTITEL UND TITEL
        # ==================================

        print(
            "\nSCHRITT 3: Untertitel rendern ..."
        )

        actual_duration = render_subtitled_video(
            video_path=working_video,
            output_path=output_path,
            title=edit.get("title", ""),
            groups=caption_groups
        )

    # ======================================
    # METADATEN SPEICHERN
    # ======================================

    elapsed_time = (
        time.time() - start_time
    )

    metadata = {
        "project": project_name,
        "edit_id": edit_id,
        "title": edit["title"],
        "mode": mode,
        "source_file": input_path.name,
        "output_file": output_path.name,
        "original_duration": round(
            duration, 3
        ),
        "expected_duration": round(
            expected_duration, 3
        ),
        "actual_duration": round(
            actual_duration, 3
        ),
        "effects": effects,
        "adjusted_effects": adjusted_effects,
        "speed_sections": sections,
        "subtitle_words": len(adjusted_words),
        "subtitle_groups": len(caption_groups),
        "runtime_seconds": round(
            elapsed_time, 2
        ),
        "additional_api_cost_usd": 0.0
    }

    save_json(
        output_folder / "metadata.json",
        metadata
    )

    save_json(
        output_folder / "subtitles.json",
        {
            "words": adjusted_words,
            "groups": caption_groups
        }
    )

    print("\n===================================")
    print("DYNAMIC EFFECTS ABGESCHLOSSEN")
    print("===================================")

    print(f"Effekte: {len(effects)}")
    print(f"Originaldauer: {duration:.2f}s")

    print(
        f"Neue Dauer: {actual_duration:.2f}s"
    )

    print(
        f"Laufzeit: {elapsed_time:.2f}s"
    )

    print("Zusätzliche API-Kosten: $0.00")

    print("\nFertiges Video:")
    print(output_path)

    return metadata


# ==========================================
# HAUPTPROGRAMM
# ==========================================

def main():

    parser = argparse.ArgumentParser(
        description="AI Clip Factory Dynamic Effects"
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

    parser.add_argument(
        "--mode",
        choices=[
            "zoom",
            "slow",
            "flash",
            "impact",
            "all"
        ],
        default="all"
    )

    parser.add_argument(
        "--impact",
        default=None
    )

    args = parser.parse_args()

    process_edit(
        project_name=args.project,
        edit_id=args.edit,
        mode=args.mode,
        impact_text=args.impact
    )


if __name__ == "__main__":
    main()