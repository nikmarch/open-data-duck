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
SECONDS_PER_LINE = 0.58
FINAL_HOLD_SECONDS = 3.0
VISIBLE_LINES = 18


def ass_time(seconds: float) -> str:
    centiseconds = int(round(seconds * 100))
    hours, remainder = divmod(centiseconds, 360000)
    minutes, remainder = divmod(remainder, 6000)
    whole_seconds, centiseconds = divmod(remainder, 100)
    return f"{hours}:{minutes:02d}:{whole_seconds:02d}.{centiseconds:02d}"


def escape_ass(text: str) -> str:
    return text.replace("\\", r"\\").replace("{", r"\{").replace("}", r"\}")


def event_text(lines: list[str], index: int) -> str:
    visible = lines[max(0, index - VISIBLE_LINES + 1) : index + 1]
    if visible and visible[-1] and not visible[-1].startswith("--"):
        visible[-1] = f"{visible[-1]} █"
    return r"\N".join(escape_ass(line) for line in visible)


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
    events: list[str] = []
    for index in range(len(lines)):
        start = index * SECONDS_PER_LINE
        end = (index + 1) * SECONDS_PER_LINE
        if index == len(lines) - 1:
            end += FINAL_HOLD_SECONDS
        events.append(
            "Dialogue: 0,"
            f"{ass_time(start)},{ass_time(end)},Terminal,,0,0,0,,"
            f"{event_text(lines, index)}"
        )
    return header + "\n".join(events) + "\n"


def main() -> None:
    if not TEXT.exists():
        raise SystemExit(f"missing demo text: {TEXT}")
    if not FONT.exists():
        raise SystemExit(f"missing font: {FONT}")

    lines = TEXT.read_text(encoding="utf-8").splitlines()
    duration = len(lines) * SECONDS_PER_LINE + FINAL_HOLD_SECONDS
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
