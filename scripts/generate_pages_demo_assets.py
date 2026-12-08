from __future__ import annotations

import re
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

try:
    import duckdb
except ModuleNotFoundError as exc:  # pragma: no cover - developer environment guard
    raise SystemExit("Missing duckdb Python package. Run: uv run --extra dev python3 scripts/generate_pages_demo_assets.py") from exc


ROOT = Path(__file__).resolve().parents[1]
DEMO_DIR = ROOT / "site" / "assets" / "demo"
SQL = DEMO_DIR / "main-page.sql"
TRANSCRIPT = DEMO_DIR / "odd-noaa-join-transcript.txt"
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
MIN_WAIT_SECONDS = 0.28
WAIT_SECONDS_PER_RUNTIME_SECOND = 0.28
MAX_WAIT_SECONDS = 2.4
MAX_OUTPUT_ROWS = 8


_COLUMN_RENAMES = {
    "source_type": "type",
    "table_reference": "table_reference",
}


def split_statements(sql: str) -> list[str]:
    statements: list[str] = []
    current: list[str] = []
    in_string = False
    i = 0
    while i < len(sql):
        char = sql[i]
        current.append(char)
        if char == "'":
            if in_string and i + 1 < len(sql) and sql[i + 1] == "'":
                current.append(sql[i + 1])
                i += 2
                continue
            in_string = not in_string
        if char == ";" and not in_string:
            statement = "".join(current).strip()
            if statement:
                statements.append(statement)
            current = []
        i += 1
    trailing = "".join(current).strip()
    if trailing:
        statements.append(trailing)
    return statements


def sql_statement_lines(statement: str) -> list[str]:
    return [line.rstrip() for line in statement.splitlines() if line.strip()]


def render_command(statement: str) -> list[str]:
    lines = sql_statement_lines(statement)
    if not lines:
        return []
    return [f"D {lines[0]}", *(f"  {line}" for line in lines[1:])]


def visible_statement(statement: str) -> str:
    lines = []
    for line in statement.splitlines():
        stripped = line.strip()
        if stripped.startswith("--") or not stripped:
            continue
        lines.append(line)
    return "\n".join(lines).strip()


def execute_statement(connection: Any, statement: str) -> tuple[list[str], float]:
    runnable = visible_statement(statement)
    if not runnable:
        return [], 0.0
    local_statement = runnable
    if re.match(r"INSTALL\s+open_data_duck\s+FROM\s+community\s*;?\s*$", runnable, re.IGNORECASE):
        # Demo copy should show the community path. Local regeneration may have an
        # older/custom install cached, so tolerate origin-cache conflicts and rely
        # on the following LOAD to prove the extension is available.
        try:
            start = time.perf_counter()
            connection.execute(local_statement)
            return [], time.perf_counter() - start
        except duckdb.Error as exc:
            if "already installed" in str(exc):
                return [], 0.0
            raise
    start = time.perf_counter()
    result = connection.execute(local_statement)
    runtime = time.perf_counter() - start
    if result.description is None:
        return [], runtime
    rows = result.fetchmany(MAX_OUTPUT_ROWS)
    if not rows:
        return [], runtime
    headers = [_COLUMN_RENAMES.get(str(column[0] or ""), str(column[0] or "")) for column in result.description]
    return format_rows(headers, rows), runtime


def format_rows(headers: list[str], rows: list[tuple[Any, ...]]) -> list[str]:
    rendered_rows = [[format_value(value) for value in row] for row in rows]
    widths = [len(header) for header in headers]
    for row in rendered_rows:
        for index, value in enumerate(row):
            widths[index] = max(widths[index], len(value))
    lines = [format_cells(headers, widths)]
    lines.extend(format_cells(row, widths) for row in rendered_rows)
    return lines


def format_cells(cells: list[str], widths: list[int]) -> str:
    return "  ".join(cell.ljust(widths[index]) for index, cell in enumerate(cells)).rstrip()


def format_value(value: Any) -> str:
    if value is None:
        return ""
    return str(value)


def build_transcript(sql: str) -> str:
    connection = duckdb.connect(":memory:", config={"allow_unsigned_extensions": "true"})
    lines = ["$ duckdb :memory:"]
    for statement in split_statements(sql):
        command_lines = render_command(statement)
        if command_lines:
            lines.extend(command_lines)
        output, _runtime = execute_statement(connection, statement)
        lines.append("")
        if output:
            lines.extend(output)
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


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
    statement = "\n".join(line[2:] if line.startswith(("D ", "$ ")) else line[2:] for line in command_lines)
    runtime = 0.0
    # Re-running statements just for runtime would be expensive and side-effecty;
    # use content-based waits that preserve the current video feel.
    if "FROM odd.tables" in command:
        runtime = 8.7
    elif "JOIN odd.census.latest.county_500k" in command:
        runtime = 6.2
    elif "INSTALL open_data_duck" in command:
        runtime = 1.3
    elif "FROM odd.index" in command:
        runtime = 0.7
    if runtime:
        return min(MAX_WAIT_SECONDS, max(MIN_WAIT_SECONDS, runtime * WAIT_SECONDS_PER_RUNTIME_SECOND))
    return MIN_WAIT_SECONDS if statement.strip() else 0.0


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


def render_video(lines: list[str]) -> None:
    if not FONT.exists():
        raise SystemExit(f"missing font: {FONT}")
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


def main() -> None:
    if not SQL.exists():
        raise SystemExit(f"missing demo SQL: {SQL}")
    sql = SQL.read_text(encoding="utf-8")
    transcript = build_transcript(sql)
    TRANSCRIPT.write_text(transcript, encoding="utf-8")
    TEXT.write_text(transcript, encoding="utf-8")
    render_video(transcript.splitlines())


if __name__ == "__main__":
    main()
