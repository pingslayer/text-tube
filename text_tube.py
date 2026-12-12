#!/usr/bin/env python3
"""text-tube: Fetch a YouTube video's plain-text transcript, copy it to the clipboard, and save it."""

from __future__ import annotations

import argparse
import html
import re
import shlex
import sys
from collections.abc import Iterable
from pathlib import Path
from urllib.parse import parse_qs, urlparse

try:
    import readline  # noqa: F401 - enables line editing & history in interactive mode
except ImportError:
    pass

import pyperclip
import requests
from requests import RequestException
from youtube_transcript_api import YouTubeTranscriptApi
from youtube_transcript_api._errors import (
    AgeRestricted,
    InvalidVideoId,
    IpBlocked,
    NoTranscriptFound,
    RequestBlocked,
    TranscriptsDisabled,
    VideoUnavailable,
    VideoUnplayable,
    YouTubeRequestFailed,
    YouTubeTranscriptApiException,
)

VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtube-nocookie.com",
    "www.youtube-nocookie.com",
}
SHORT_HOSTS = {"youtu.be", "www.youtu.be"}
PATH_PREFIXES = {"shorts", "embed", "live", "v", "e"}
DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parent / "transcripts"
OEMBED_URL = "https://www.youtube.com/oembed"
INVALID_FS_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
SENTENCE_END_RE = re.compile(r'[.!?]["\')\]]*$')
PAUSE_GAP_SECONDS = 1.5
CHUNK_MIN_WORDS = 20
CHUNK_TARGET_WORDS = 80
CHUNK_MAX_WORDS = 120
CHUNK_WINDOW_SECONDS = 45.0


def extract_video_id(source: str) -> str:
    """Extract and validate an 11-character YouTube video ID from a URL or raw ID."""
    value = source.strip()
    if not value:
        raise ValueError("Empty input. Provide a YouTube URL or 11-character video ID.")

    if VIDEO_ID_RE.fullmatch(value):
        return value

    url_candidate = value if "://" in value else f"https://{value}"
    parsed = urlparse(url_candidate)
    host = (parsed.hostname or "").lower()
    segments = [seg for seg in parsed.path.split("/") if seg]

    video_id: str | None = None
    if host in SHORT_HOSTS:
        if segments:
            video_id = segments[0]
    elif host in YOUTUBE_HOSTS:
        query_v = parse_qs(parsed.query).get("v")
        if query_v:
            video_id = query_v[0]
        elif len(segments) >= 2 and segments[0] in PATH_PREFIXES:
            video_id = segments[1]
    else:
        raise ValueError(
            f"Invalid YouTube URL or video ID: '{source}'. "
            "Expected a youtube.com / youtu.be URL or an 11-character video ID."
        )

    if not video_id or not VIDEO_ID_RE.fullmatch(video_id):
        raise ValueError(
            f"Could not extract a valid YouTube video ID from: '{source}'."
        )

    return video_id


def sanitize_name(name: str, max_length: int = 80) -> str:
    """Sanitize a video title or channel name for safe, readable file/folder paths."""
    cleaned = html.unescape(name)
    cleaned = INVALID_FS_CHARS_RE.sub(" ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if len(cleaned) > max_length:
        truncated = cleaned[:max_length].rsplit(" ", 1)[0].strip(" .-_")
        cleaned = truncated or cleaned[:max_length].strip(" .-_")
    if cleaned in {"", ".", ".."}:
        return ""
    return cleaned


def fetch_video_metadata(video_id: str) -> tuple[str | None, str | None]:
    """Fetch (title, channel_name) via YouTube oEmbed; return (None, None) on failure."""
    try:
        response = requests.get(
            OEMBED_URL,
            params={
                "url": f"https://www.youtube.com/watch?v={video_id}",
                "format": "json",
            },
            timeout=5,
        )
        if response.ok:
            data = response.json()
            title = data.get("title")
            channel = data.get("author_name")
            return (
                title.strip() if isinstance(title, str) and title.strip() else None,
                channel.strip() if isinstance(channel, str) and channel.strip() else None,
            )
    except (RequestException, ValueError):
        pass
    return None, None


def format_transcript_chunks(snippets: Iterable[object]) -> str:
    """Group caption snippets into readable paragraphs using pauses, punctuation, and length."""
    paragraphs: list[str] = []
    current_parts: list[str] = []
    current_words = 0
    chunk_start: float | None = None
    prev_end: float | None = None

    def flush() -> None:
        nonlocal current_parts, current_words, chunk_start
        if current_parts:
            paragraph = re.sub(r"\s+", " ", " ".join(current_parts)).strip()
            if paragraph:
                paragraphs.append(paragraph)
        current_parts = []
        current_words = 0
        chunk_start = None

    for snippet in snippets:
        text = re.sub(r"\s+", " ", html.unescape(snippet.text)).strip()
        if not text:
            continue

        start = float(getattr(snippet, "start", 0.0))
        duration = float(getattr(snippet, "duration", 0.0))

        if text.startswith(">>"):
            text = text.lstrip(">").strip()
            if not text:
                continue
            flush()

        if (
            prev_end is not None
            and current_words >= CHUNK_MIN_WORDS
            and (start - prev_end) >= PAUSE_GAP_SECONDS
        ):
            flush()

        if chunk_start is None:
            chunk_start = start

        current_parts.append(text)
        current_words += len(text.split())
        prev_end = start + duration
        elapsed = prev_end - chunk_start

        ends_sentence = bool(SENTENCE_END_RE.search(text))
        if ends_sentence and (
            current_words >= CHUNK_TARGET_WORDS
            or (elapsed >= CHUNK_WINDOW_SECONDS and current_words >= CHUNK_MIN_WORDS)
        ):
            flush()
        elif current_words >= CHUNK_MAX_WORDS or (
            elapsed >= CHUNK_WINDOW_SECONDS * 1.5 and current_words >= CHUNK_TARGET_WORDS
        ):
            flush()

    flush()
    return "\n\n".join(paragraphs)


def fetch_transcript(video_id: str, chunks: bool = False) -> str:
    """Fetch a video's transcript and clean it into timestamp-free plain text."""
    api = YouTubeTranscriptApi()

    try:
        fetched = api.fetch(video_id)
    except NoTranscriptFound:
        transcript_list = api.list(video_id)
        available = list(transcript_list)
        if not available:
            raise
        english_variant = next(
            (t for t in available if t.language_code.lower().startswith("en")),
            available[0],
        )
        fetched = english_variant.fetch()

    if chunks:
        cleaned = format_transcript_chunks(fetched)
    else:
        raw_text = " ".join(html.unescape(snippet.text) for snippet in fetched)
        cleaned = re.sub(r"\s+", " ", raw_text).strip()

    if not cleaned:
        raise ValueError("Transcript was retrieved, but contained no readable text.")
    return cleaned


def copy_to_clipboard(text: str) -> None:
    """Copy text to the system clipboard via pyperclip."""
    try:
        pyperclip.copy(text)
    except pyperclip.PyperclipException as exc:
        raise RuntimeError(
            f"Failed to copy transcript to clipboard: {exc}"
        ) from exc


def save_transcript(
    video_id: str,
    text: str,
    title: str | None = None,
    channel: str | None = None,
    output_dir: Path | None = None,
) -> Path:
    """Save the transcript under <output_dir>/<Channel>/<Video Title> [<video_id>].txt."""
    base_dir = output_dir or DEFAULT_OUTPUT_DIR
    safe_channel = sanitize_name(channel, max_length=60) if channel else ""
    channel_dir = base_dir / (safe_channel or "Uncategorized")
    channel_dir.mkdir(parents=True, exist_ok=True)

    safe_title = sanitize_name(title, max_length=80) if title else ""
    filename = f"{safe_title} [{video_id}].txt" if safe_title else f"text-tube-{video_id}.txt"

    output_path = channel_dir / filename
    output_path.write_text(text + "\n", encoding="utf-8")
    return output_path


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="text-tube",
        description=(
            "Fetch a YouTube video's plain-text transcript, copy it to your clipboard, "
            "and save it under an organized transcripts/ folder."
        ),
    )
    parser.add_argument(
        "source",
        nargs="?",
        help=(
            "YouTube URL (youtube.com, youtu.be, shorts, etc.) or 11-character video ID. "
            "Omit to start interactive mode."
        ),
    )
    parser.add_argument(
        "-c",
        "--chunks",
        "--paragraphs",
        dest="chunks",
        action="store_true",
        help="Format transcript into readable paragraph chunks using pauses, punctuation, and length",
    )
    parser.add_argument(
        "-s",
        "--save",
        dest="save",
        action="store_true",
        default=True,
        help="Save transcript to disk (enabled by default)",
    )
    parser.add_argument(
        "--no-save",
        dest="save",
        action="store_false",
        help="Copy to clipboard only without saving a file",
    )
    parser.add_argument(
        "-o",
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help=f"Root folder for saved transcripts (default: {DEFAULT_OUTPUT_DIR})",
    )
    parser.add_argument(
        "-i",
        "--interactive",
        action="store_true",
        help="Run in interactive prompt mode",
    )
    return parser.parse_args(argv)


def process_source(
    source: str,
    save: bool = True,
    output_dir: Path | None = None,
    chunks: bool = False,
) -> int:
    """Fetch transcript for a single URL/ID, copy to clipboard, and optionally save."""
    video_id = source
    try:
        video_id = extract_video_id(source)
        transcript = fetch_transcript(video_id, chunks=chunks)
        title, channel = fetch_video_metadata(video_id)
        copy_to_clipboard(transcript)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except TranscriptsDisabled:
        print(
            f"Error: Captions/transcripts are disabled for video '{video_id}'.",
            file=sys.stderr,
        )
        return 1
    except NoTranscriptFound:
        print(
            f"Error: No transcript is available for video '{video_id}'.",
            file=sys.stderr,
        )
        return 1
    except (VideoUnavailable, VideoUnplayable, InvalidVideoId):
        print(
            f"Error: Video '{video_id}' is unavailable or does not exist.",
            file=sys.stderr,
        )
        return 1
    except AgeRestricted:
        print(
            f"Error: Video '{video_id}' is age-restricted and its transcript cannot be fetched.",
            file=sys.stderr,
        )
        return 1
    except (RequestBlocked, IpBlocked):
        print(
            "Error: YouTube blocked the transcript request. Try again later.",
            file=sys.stderr,
        )
        return 1
    except (YouTubeRequestFailed, RequestException) as exc:
        print(f"Error: Network request to YouTube failed: {exc}", file=sys.stderr)
        return 1
    except YouTubeTranscriptApiException as exc:
        print(f"Error: Could not fetch transcript: {exc}", file=sys.stderr)
        return 1
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    word_count = len(transcript.split())
    label = f'"{title}" ({video_id})' if title else video_id
    if chunks:
        chunk_count = len(transcript.split("\n\n"))
        stats = f"{word_count} words, {chunk_count} chunks"
    else:
        stats = f"{word_count} words"
    print(f"Copied transcript for {label} to clipboard ({stats}).")

    if save:
        try:
            saved_path = save_transcript(
                video_id,
                transcript,
                title=title,
                channel=channel,
                output_dir=output_dir,
            )
        except OSError as exc:
            print(f"Error: Failed to save transcript file: {exc}", file=sys.stderr)
            return 1
        print(f"Saved transcript to {saved_path}")

    return 0


def run_interactive(
    default_save: bool = True,
    output_dir: Path | None = None,
    default_chunks: bool = False,
) -> int:
    """Run an interactive REPL for pasting YouTube URLs or video IDs."""
    auto_save = default_save
    use_chunks = default_chunks
    target_dir = output_dir or DEFAULT_OUTPUT_DIR
    print(
        f"text-tube interactive mode "
        f"(auto-save: {'on' if auto_save else 'off'}, chunks: {'on' if use_chunks else 'off'})"
    )
    print(f"Output folder: {target_dir}")
    print("Paste a YouTube URL or video ID. Commands: 'chunks', 'save', 'help', 'quit'.")

    while True:
        badges: list[str] = []
        if not auto_save:
            badges.append("no-save")
        if use_chunks:
            badges.append("chunks")
        prompt = f"text-tube [{', '.join(badges)}]> " if badges else "text-tube> "

        try:
            raw_line = input(prompt).strip()
        except (EOFError, KeyboardInterrupt):
            print("\nBye!")
            return 0

        if not raw_line:
            continue

        lowered = raw_line.lower()
        if lowered in {"q", "quit", "exit"}:
            print("Bye!")
            return 0
        if lowered == "save":
            auto_save = not auto_save
            print(f"Auto-save {'enabled' if auto_save else 'disabled'}.")
            continue
        if lowered in {"chunks", "chunk", "paragraphs"}:
            use_chunks = not use_chunks
            print(f"Readable chunks {'enabled' if use_chunks else 'disabled'}.")
            continue
        if lowered in {"help", "?"}:
            print("  <url or id>              Fetch, copy to clipboard, and save")
            print("  <url or id> -c           Format into readable paragraph chunks")
            print("  <url or id> --no-save    Fetch and copy only without saving a file")
            print("  chunks                   Toggle readable paragraph chunks on/off")
            print("  save                     Toggle automatic saving on/off")
            print("  quit (or Ctrl+C)         Exit interactive mode")
            continue

        try:
            tokens = shlex.split(raw_line)
        except ValueError as exc:
            print(f"Error: Could not parse input: {exc}", file=sys.stderr)
            continue

        save_this = auto_save
        chunks_this = use_chunks
        sources: list[str] = []
        for token in tokens:
            if token in {"-s", "--save"}:
                save_this = True
            elif token == "--no-save":
                save_this = False
            elif token in {"-c", "--chunks", "--paragraphs"}:
                chunks_this = True
            elif token == "--no-chunks":
                chunks_this = False
            else:
                sources.append(token)

        if len(sources) != 1:
            print(
                "Error: Provide a single YouTube URL or video ID "
                "(optionally with -c/--chunks, --no-chunks, -s/--save, or --no-save).",
                file=sys.stderr,
            )
            continue

        process_source(
            sources[0],
            save=save_this,
            output_dir=target_dir,
            chunks=chunks_this,
        )


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    if args.interactive or args.source is None:
        return run_interactive(
            default_save=args.save,
            output_dir=args.output_dir,
            default_chunks=args.chunks,
        )

    return process_source(
        args.source,
        save=args.save,
        output_dir=args.output_dir,
        chunks=args.chunks,
    )


if __name__ == "__main__":
    raise SystemExit(main())
