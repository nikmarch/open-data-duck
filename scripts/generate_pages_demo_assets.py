from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEMO_DIR = ROOT / "site" / "assets" / "demo"
TEXT = DEMO_DIR / "odd-noaa-join-video.txt"
VIDEO = DEMO_DIR / "odd-noaa-join.webm"
FONT = Path("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf")
WIDTH = 1280
HEIGHT = 720
FPS = 24
TYPE_STEP_SECONDS = 0.035
CHARS_PER_STEP = 2
ENTER_PAUSE_SECONDS = 0.18
OUTPUT_LINE_SECONDS = 0.16
FINAL_HOLD_SECONDS = 3.0
VISIBLE_LINES = 18
RUN_WAIT_SECONDS = {
    "INSTALL open_data_duck": 0.9,
    "FROM odd.index": 0.7,
    "FROM odd.tables": 2.4,
    "JOIN odd.noaa.latest.storm_events_fatalities": 1.8,
}


def ass_time(seconds: float) -> str:
    centiseconds = int(round(seconds * 100))
    hours, remainder = divmod(centiseconds, 360000)
    minutes, remainder = divmod(remainder, 6000)
    whole_seconds, centiseconds = divmod(remainder, 100)
    return f"{hours}:{minutes:02d}:{whole_seconds:02d}.{centiseconds:02d}"


def escape_ass(text: str) -> str:
    return text.replace("\\", r"\\").replace("{", r"\{").replace("}", r"\}")


def is_typed_line(line: str, in_command: bool) -> bool:
    if line.startswith(("$ ", "D ")):
        return True
    return in_command and line.startswith(" ")


def wait_for_command(command_lines: list[str]) -> float:
    command = "\n".join(command_lines)
    for marker, seconds in RUN_WAIT_SECONDS.items():
        if marker in command:
            return seconds
    return 0.28 if command.strip() else 0.0


def screen_text(lines: list[str], current: str | None = None, *, cursor: bool = False) -> str:
    visible = list(lines)
    if current is not None:
        visible.append(f"{current}{' █' if cursor else ''}")
    visible = visible[-VISIBLE_LINES:]
    return r"\N".join(escape_ass(line) for line in visible)


def add_state(states: list[tuple[float, str]], duration: float, text: str) -> None:
    if duration <= 0:
        return
    start = states[-1][0] if states else 0.0
    states.append((start + duration, text))


def build_states(lines: list[str]) -> list[tuple[float, str]]:
    states: list[tuple[float, str]] = [(0.0, "")]
    committed: list[str] = []
    command_buffer: list[str] = []
    in_command = False

    def type_line(line: str) -> None:
        nonlocal committed
        for width in range(CHARS_PER_STEP, len(line) + CHARS_PER_STEP, CHARS_PER_STEP):
            partial = line[: min(width, len(line))]
            add_state(states, TYPE_STEP_SECONDS, screen_text(committed, partial, cursor=True))
        committed.append(line)
        add_state(states, ENTER_PAUSE_SECONDS, screen_text(committed))

    for line in lines:
        if is_typed_line(line, in_command):
            in_command = True
            command_buffer.append(line)
            type_line(line)
            continue

        if line == "" and in_command:
            wait = wait_for_command(command_buffer)
            if wait:
                add_state(states, wait, screen_text(committed))
            committed.append(line)
            add_state(states, OUTPUT_LINE_SECONDS, screen_text(committed))
            command_buffer = []
            in_command = False
            continue

        committed.append(line)
        add_state(states, OUTPUT_LINE_SECONDS, screen_text(committed))

    add_state(states, FINAL_HOLD_SECONDS, screen_text(committed))
    return states


def build_ass(lines: list[str]) -> str:
    if not lines:
        raise SystemExit(f"empty demo text: {TEXT}")

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {WIDTH}
PlayResY: {HEIGHT}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Terminal, DejaVu Sans Mono, 28, &H00D8E38F, &H00D8E38F, &H00101808, &HAA101808, 0, 0, 0, 0, 100, 100, 0, 0, 3, 0, 0, 7, 48, 48, 44, 1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    states = build_states(lines)
    events: list[str] = []
    for (start, text), (end, _) in zip(states, states[1:]):
        events.append(
            "Dialogue: 0,"
            f"{ass_time(start)},{ass_time(end)},Terminal,,0,0,0,,"
            f"{text}"
        )
    return header + "\n".join(events) + "\n"


def main() -> None:
    if not TEXT.exists():
        raise SystemExit(f"missing demo text: {TEXT}")
    if not FONT.exists():
        raise SystemExit(f"missing font: {FONT}")

    lines = TEXT.read_text(encoding="utf-8").splitlines()
    duration = build_states(lines)[-1][0]
    with tempfile.TemporaryDirectory(prefix="odd-demo-video-") as tmp:
        subtitles = Path(tmp) / "odd-noaa-join.ass"
        subtitles.write_text(build_ass(lines), encoding="utf-8")
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"color=c=0x081424:s={WIDTH}x{HEIGHT}:d={duration:.2f}:r={FPS}",
                "-vf",
                f"subtitles={subtitles}",
                "-c:v",
                "libvpx-vp9",
                "-b:v",
                "0",
                "-crf",
                "38",
                "-pix_fmt",
                "yuv420p",
                "-an",
                str(VIDEO),
            ],
            check=True,
        )


if __name__ == "__main__":
    main()
