#!/usr/bin/env python3
"""Rewrite existing trailer.mp4 files with the moov atom at the front (+faststart).

Scans every immediate subfolder of a base directory (default: D:\\content\\v) for a
`trailer.mp4` and remuxes it in place so playback/streaming can start instantly.

This is a lossless remux (`-c copy`), NOT a re-encode — only the container is
rewritten, video/audio bitstreams are untouched. Files that already have faststart
are skipped unless --force is given. Each file is written to a temp file first and
only swapped in on success, so an interrupted run never destroys a trailer.

Usage:
    python scripts/remux_trailers_faststart.py
    python scripts/remux_trailers_faststart.py --base "D:\\content\\v"
    python scripts/remux_trailers_faststart.py --dry-run
    python scripts/remux_trailers_faststart.py --force
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

DEFAULT_BASE = r"D:\content\v"

# Windows consoles often default to cp866/cp1251 — force UTF-8 so the Cyrillic
# status messages don't raise UnicodeEncodeError or render as mojibake.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass


def has_faststart(path: Path) -> bool:
    """True if the moov atom appears before the mdat atom (i.e. already faststart)."""
    try:
        with path.open("rb") as f:
            head = f.read(64 * 1024)  # moov is small and near the start when faststart
    except OSError:
        return False
    moov = head.find(b"moov")
    mdat = head.find(b"mdat")
    # moov found early and before mdat (or mdat not in the head chunk at all)
    return moov != -1 and (mdat == -1 or moov < mdat)


def remux(path: Path) -> tuple[bool, str]:
    """Remux *path* in place with +faststart. Returns (changed, message)."""
    tmp = path.with_name(path.stem + ".faststart.tmp.mp4")
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-i", str(path),
        "-c", "copy",
        "-map", "0",
        "-movflags", "+faststart",
        str(tmp),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True)
    except FileNotFoundError:
        return False, "ffmpeg не найден в PATH"

    if proc.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        return False, (proc.stderr or "ffmpeg вернул ошибку").strip()[-300:]

    try:
        os.replace(tmp, path)  # atomic on the same volume
    except OSError as e:
        tmp.unlink(missing_ok=True)
        return False, f"не удалось заменить файл: {e}"
    return True, "ok"


def main() -> int:
    ap = argparse.ArgumentParser(description="Remux trailer.mp4 files with +faststart.")
    ap.add_argument("--base", default=DEFAULT_BASE,
                    help=fr"base directory containing per-video folders (default: {DEFAULT_BASE})")
    ap.add_argument("--force", action="store_true",
                    help="remux even if the file already looks like faststart")
    ap.add_argument("--dry-run", action="store_true",
                    help="only list what would be processed, change nothing")
    args = ap.parse_args()

    base = Path(args.base)
    if not base.is_dir():
        print(f"Базовая папка не найдена: {base}", file=sys.stderr)
        return 2

    trailers = sorted(base.glob("*/trailer.mp4"))
    if not trailers:
        print(f"trailer.mp4 не найдено в {base}\\*")
        return 0

    print(f"Найдено трейлеров: {len(trailers)} в {base}")
    done = skipped = failed = 0
    for i, t in enumerate(trailers, 1):
        label = f"[{i}/{len(trailers)}] {t.parent.name}"
        if not args.force and has_faststart(t):
            skipped += 1
            print(f"{label}: уже faststart — пропуск")
            continue
        if args.dry_run:
            print(f"{label}: будет перекодирован (dry-run)")
            continue
        changed, msg = remux(t)
        if changed:
            done += 1
            print(f"{label}: готово")
        else:
            failed += 1
            print(f"{label}: ОШИБКА — {msg}", file=sys.stderr)

    print("-" * 40)
    print(f"Обновлено: {done} | Пропущено: {skipped} | Ошибок: {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
