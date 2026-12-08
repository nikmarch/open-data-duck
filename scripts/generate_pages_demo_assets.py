from __future__ import annotations

import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEMO_DIR = ROOT / "site" / "assets" / "demo"
TEXT = DEMO_DIR / "odd-noaa-join-video.txt"
VIDEO = DEMO_DIR / "odd-noaa-join.webm"
FONT = Path("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf")


def main() -> None:
    if not TEXT.exists():
        raise SystemExit(f"missing demo text: {TEXT}")
    if not FONT.exists():
        raise SystemExit(f"missing font: {FONT}")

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
            "color=c=0x081424:s=1280x720:d=16:r=24",
            "-vf",
            f"drawtext=fontfile={FONT}:textfile={TEXT}:fontcolor=0x8fe3d8:fontsize=34:x=64:y=64:line_spacing=12",
            "-c:v",
            "libvpx-vp9",
            "-b:v",
            "0",
            "-crf",
            "44",
            "-an",
            str(VIDEO),
        ],
        check=True,
    )


if __name__ == "__main__":
    main()
