from __future__ import annotations

import argparse
import csv
import ctypes
import json
import re
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from scene_composer import write_scene_composition_plan

WIDTH = 1080
HEIGHT = 1920
DEFAULT_MIN_SECONDS = 20.0
DEFAULT_MAX_SECONDS = 50.0
DEFAULT_MAX_CLIPS = 5


@dataclass
class Segment:
    start: float
    end: float
    text: str


@dataclass
class Candidate:
    rank: int
    score: int
    start: float
    end: float
    duration: float
    word_count: int
    text: str
    reasons: list[str]


def run_capture(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, capture_output=True, text=True, check=False, encoding="utf-8", errors="replace")


def require_tool(name: str) -> str:
    found = shutil.which(name)
    if not found:
        raise RuntimeError(f"{name} was not found in PATH. Run check_setup.bat and confirm FFmpeg is installed.")
    return found


def windows_free_memory_mb() -> float | None:
    """Return approximate available physical memory on Windows, if available."""
    if sys.platform != "win32":
        return None
    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]
    status = MEMORYSTATUSEX()
    status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    try:
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return status.ullAvailPhys / (1024 * 1024)
    except Exception:
        return None
    return None


def format_time(seconds: float, srt: bool = False) -> str:
    milliseconds = max(0, int(round(seconds * 1000)))
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    secs, millis = divmod(remainder, 1000)
    separator = "," if srt else "."
    return f"{hours:02d}:{minutes:02d}:{secs:02d}{separator}{millis:03d}"


def parse_timestamp(value: str) -> float:
    value = value.strip().replace(",", ".")
    parts = value.split(":")
    if len(parts) == 2:
        minutes, seconds = parts
        return int(minutes) * 60 + float(seconds)
    if len(parts) == 3:
        hours, minutes, seconds = parts
        return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    raise ValueError(f"Unsupported subtitle timestamp: {value}")


def clean_subtitle_text(text: str) -> str:
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"\{\\[^}]+\}", "", text)
    text = text.replace("♪", " ").replace("\ufeff", " ")
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def parse_srt(path: Path) -> list[Segment]:
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    blocks = re.split(r"\r?\n\s*\r?\n", raw.strip())
    segments: list[Segment] = []
    time_pattern = re.compile(
        r"(?P<start>\d{2}:\d{2}:\d{2}[,.]\d{1,3})\s*-->\s*(?P<end>\d{2}:\d{2}:\d{2}[,.]\d{1,3})"
    )
    for block in blocks:
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        timing_index = next((i for i, line in enumerate(lines) if time_pattern.search(line)), None)
        if timing_index is None:
            continue
        match = time_pattern.search(lines[timing_index])
        assert match is not None
        start = parse_timestamp(match.group("start"))
        end = parse_timestamp(match.group("end"))
        text = clean_subtitle_text(" ".join(lines[timing_index + 1:]))
        if end > start and text:
            segments.append(Segment(start, end, text))
    segments.sort(key=lambda item: (item.start, item.end))
    if not segments:
        raise RuntimeError(f"No usable timed subtitle entries were found in {path.name}.")
    return segments


def parse_vtt(path: Path) -> list[Segment]:
    """Parse a WebVTT (.vtt) subtitle file into timed Segment objects."""
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    blocks = re.split(r"\r?\n\s*\r?\n", raw.strip())
    segments: list[Segment] = []
    time_pattern = re.compile(
        r"(?P<start>(?:\d{1,2}:)?\d{2}:\d{2}\.\d{1,3})\s*-->\s*(?P<end>(?:\d{1,2}:)?\d{2}:\d{2}\.\d{1,3})"
    )
    for block in blocks:
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if not lines or lines[0].upper().startswith(("NOTE", "STYLE", "REGION")):
            continue
        timing_index = next((i for i, line in enumerate(lines) if time_pattern.search(line)), None)
        if timing_index is None:
            continue
        match = time_pattern.search(lines[timing_index])
        assert match is not None
        start = parse_timestamp(match.group("start"))
        end = parse_timestamp(match.group("end"))
        text = clean_subtitle_text(" ".join(lines[timing_index + 1:]))
        if end > start and text:
            segments.append(Segment(start, end, text))
    segments.sort(key=lambda item: (item.start, item.end))
    if not segments:
        raise RuntimeError(f"No usable timed WebVTT entries were found in {path.name}.")
    return segments


def parse_subtitles(path: Path) -> list[Segment]:
    """Parse either SRT or WebVTT subtitle files based on extension."""
    if path.suffix.lower() == ".vtt":
        return parse_vtt(path)
    return parse_srt(path)


def _parse_fps(raw_rate: Any) -> float | None:
    if not raw_rate or not isinstance(raw_rate, str) or raw_rate in {"0/0", "N/A"}:
        return None
    if "/" in raw_rate:
        num_s, den_s = raw_rate.split("/", 1)
        try:
            num, den = float(num_s), float(den_s)
            return round(num / den, 3) if den > 0 and num > 0 else None
        except ValueError:
            return None
    try:
        val = float(raw_rate)
        return round(val, 3) if val > 0 else None
    except ValueError:
        return None


def probe_video(ffprobe: str, video_path: Path) -> dict[str, Any]:
    command = [
        ffprobe, "-v", "error",
        "-show_entries",
        "format=duration:stream=codec_type,codec_name,width,height,avg_frame_rate,r_frame_rate,sample_rate,channels:stream_tags=language,title",
        "-of", "json", str(video_path),
    ]
    result = run_capture(command)
    if result.returncode != 0:
        raise RuntimeError(f"FFprobe could not read the video:\n{result.stderr.strip()}")
    data = json.loads(result.stdout)
    streams = data.get("streams", [])
    video_stream = next((item for item in streams if item.get("codec_type") == "video"), None)
    if not video_stream:
        raise RuntimeError("No video stream was found in the selected file.")
    audio_streams_raw = [item for item in streams if item.get("codec_type") == "audio"]
    audio_streams = [
        {
            "codec": item.get("codec_name", "unknown"),
            "sample_rate": int(item["sample_rate"]) if item.get("sample_rate") else None,
            "channels": int(item["channels"]) if item.get("channels") else None,
            "language": item.get("tags", {}).get("language", "und"),
        }
        for item in audio_streams_raw
    ]
    fps = _parse_fps(video_stream.get("avg_frame_rate")) or _parse_fps(video_stream.get("r_frame_rate"))
    return {
        "duration": float(data.get("format", {}).get("duration", 0) or 0),
        "width": int(video_stream.get("width", 0) or 0),
        "height": int(video_stream.get("height", 0) or 0),
        "fps": fps,
        "video_codec": video_stream.get("codec_name"),
        "has_audio": bool(audio_streams),
        "audio_codec": audio_streams[0]["codec"] if audio_streams else None,
        "audio_streams": audio_streams,
        # These are selectable subtitle streams, not subtitles permanently drawn into pixels.
        "subtitle_streams": [
            {
                "codec": item.get("codec_name", "unknown"),
                "language": item.get("tags", {}).get("language", "und"),
                "title": item.get("tags", {}).get("title", ""),
            }
            for item in streams if item.get("codec_type") == "subtitle"
        ],
    }


def find_whisper_assets(project_dir: Path) -> tuple[Path, Path]:
    exe_candidates = list((project_dir / "tools").rglob("whisper-cli.exe"))
    if not exe_candidates:
        exe_candidates = list(project_dir.rglob("whisper-cli.exe"))
    model_candidates = list((project_dir / "models").glob("ggml-tiny.en-q5_1.bin"))
    if not exe_candidates:
        raise RuntimeError(
            "Local transcription is not installed yet. Double-click setup_transcriber.bat in the project folder, "
            "then run this program again."
        )
    if not model_candidates:
        raise RuntimeError(
            "The Whisper model is missing. Double-click setup_transcriber.bat in the project folder, "
            "then run this program again."
        )
    return exe_candidates[0], model_candidates[0]


def build_whisper_command(whisper_exe: Path, model_path: Path, wav_path: Path, output_prefix: Path) -> list[str]:
    """Build a CPU-only Whisper command with experimental word-level timestamps."""
    return [
        str(whisper_exe), "-m", str(model_path), "-f", str(wav_path),
        "-l", "en", "-ng", "-t", "2", "-ml", "1", "-osrt", "-of", str(output_prefix),
    ]


def transcribe_video(ffmpeg: str, video_path: Path, project_dir: Path, workspace_dir: Path) -> Path:
    whisper_exe, model_path = find_whisper_assets(project_dir)
    wav_path = workspace_dir / f"{video_path.stem}_audio_16k.wav"
    transcript_prefix = workspace_dir / f"{video_path.stem}_transcript"
    transcript_srt = transcript_prefix.with_suffix(".srt")

    print("\n[1/3] Extracting audio for local transcription...")
    audio_command = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(video_path),
        "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav_path),
    ]
    audio_result = run_capture(audio_command)
    if audio_result.returncode != 0:
        raise RuntimeError(f"FFmpeg could not extract audio:\n{audio_result.stderr.strip()}")

    free_mb = windows_free_memory_mb()
    if free_mb is not None:
        print(f"Available RAM before transcription: about {free_mb:.0f} MB")
        if free_mb < 450:
            print("WARNING: Available RAM is low. Close browsers and other apps before transcription.")

    print("\n[2/3] Transcribing locally with Whisper tiny.en (CPU, 2 threads)...")
    command = build_whisper_command(whisper_exe, model_path, wav_path, transcript_prefix)
    process = subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace",
    )
    assert process.stdout is not None
    for line in process.stdout:
        text = line.strip()
        if text:
            print(text[:180])
    code = process.wait()
    if code != 0:
        raise RuntimeError("Whisper transcription failed. Review the console output and check that the model is present.")
    if not transcript_srt.exists():
        possible = list(workspace_dir.glob(f"{video_path.stem}_transcript*.srt"))
        if possible:
            transcript_srt = possible[0]
    if not transcript_srt.exists():
        raise RuntimeError("Whisper finished but did not create an SRT transcript. Check the whisper-cli output format.")
    return transcript_srt


HOOK_PATTERNS = [
    r"^why\b", r"^how\b", r"^what happens\b", r"^what if\b", r"^the reason\b",
    r"^the biggest\b", r"^most people\b", r"^one thing\b", r"^here(?:'| i)s\b",
    r"^you (?:need|should|must|do not|don't)\b", r"^do not\b", r"^don't\b", r"^never\b",
    r"^stop\b", r"^the difference\b", r"^this is\b", r"^if you\b", r"^when you\b",
]
VALUE_TERMS = {
    "because", "reason", "example", "mistake", "important", "understand", "learn", "lesson",
    "risk", "avoid", "strategy", "difference", "instead", "actually", "remember", "never",
    "always", "first", "second", "step", "problem", "solution", "explain", "means", "market",
    "liquidity", "volume", "wallet", "holder", "holders", "narrative", "token", "memecoin",
    "coin", "crypto", "pump", "dump", "rug", "scam", "developer", "dev", "buy", "sell",
    "price", "marketcap", "market-cap", "capitalization", "community", "attention", "caller",
}
TOPIC_TERMS = {
    "memecoin", "memecoins", "meme", "coin", "coins", "crypto", "token", "tokens", "solana",
    "wallet", "wallets", "liquidity", "volume", "market", "cap", "holder", "holders", "dev",
    "developer", "pump", "dump", "narrative", "trading", "trade", "trader", "buy", "sell",
    "dex", "dexscreener", "raydium", "pumpfun", "pump.fun", "chain", "onchain", "on-chain",
}
FILLER_WORDS = {"um", "uh", "erm", "like", "basically", "actually", "youknow", "okay", "yeah", "right"}
BAD_OPENERS = {"so", "and", "but", "because", "then", "uh", "um", "yeah", "okay", "alright", "right"}
BAD_ENDINGS = {"and", "but", "because", "so", "if", "when", "which", "that", "to", "of", "for", "with", "the", "a", "an"}


def tokenize(text: str) -> list[str]:
    return re.findall(r"[a-zA-Z0-9]+(?:['’-][a-zA-Z0-9]+)?", text.lower())


def join_transcript_parts(parts: list[str]) -> str:
    """Join Whisper word fragments without inserting spaces before punctuation."""
    output = ""
    closing_punctuation = set(",.!?:;%)]}”’")
    opening_punctuation = set("([{“‘")
    for raw in parts:
        token = raw.strip()
        if not token:
            continue
        if not output:
            output = token
        elif token[0] in closing_punctuation:
            output += token
        elif output[-1] in opening_punctuation:
            output += token
        else:
            output += " " + token
    return output


def _is_sentence_end(text: str) -> bool:
    return bool(re.search(r"[.!?][\"')\]]?$", text.strip()))


def _is_natural_start(segments: list[Segment], index: int, min_pause: float = 0.45) -> bool:
    if index <= 0:
        return True
    prev = segments[index - 1]
    if _is_sentence_end(prev.text):
        return True
    return (segments[index].start - prev.end) >= min_pause


def score_candidate(start: float, end: float, text: str, min_seconds: float, max_seconds: float) -> tuple[int, list[str]]:
    words = tokenize(text)
    if not words:
        return 0, ["No transcript words found"]

    normalized = re.sub(r"\s+", " ", text.lower()).strip()
    duration = max(0.1, end - start)
    reasons: list[str] = []
    score = 0.0

    hook_match = any(re.search(pattern, normalized) for pattern in HOOK_PATTERNS)
    early_question = "?" in text[: max(35, len(text) // 4)]
    if hook_match or early_question:
        score += 22
        reasons.append("opens with a question or strong statement")
    elif words[0] not in BAD_OPENERS:
        score += 12
        reasons.append("has a reasonably clean opening")
    else:
        score += 3
        reasons.append("opening may need a tighter edit")

    value_count = sum(1 for word in words if word in VALUE_TERMS)
    topic_count = sum(1 for word in words if word in TOPIC_TERMS)
    score += min(22, value_count * 2.7)
    if value_count >= 3:
        reasons.append("contains explanation, lesson, or risk-related language")
    score += min(16, topic_count * 2.2)
    if topic_count >= 2:
        reasons.append("contains crypto or memecoin-relevant language")

    filler_ratio = sum(1 for word in words if word in FILLER_WORDS) / max(len(words), 1)
    clarity = max(0, 14 - filler_ratio * 70)
    score += clarity
    if filler_ratio < 0.04:
        reasons.append("low filler-word density")

    last_word = words[-1] if words else ""
    has_terminal_punctuation = _is_sentence_end(text)
    if has_terminal_punctuation and last_word not in BAD_ENDINGS:
        score += 13
        reasons.append("ends near a complete sentence")
    elif last_word not in BAD_ENDINGS:
        score += 8
        reasons.append("has a usable ending")
    else:
        score += 1
        reasons.append("ending may feel cut off")

    if words[0] in BAD_OPENERS:
        score -= 5
    if len(words) > 1 and words[0] in {"it", "they", "them", "this", "that", "these", "those"} and not hook_match:
        score -= 4

    target = min(max_seconds, max(min_seconds, 36.0))
    length_points = max(0.0, 8.0 - abs(duration - target) * 0.35)
    score += length_points

    expected_words = duration * 2.15
    density_penalty = min(12.0, abs(len(words) - expected_words) * 0.18)
    score -= density_penalty
    if len(words) < 35:
        score -= 7
    if len(words) > 125:
        score -= 5

    intro_outro_phrases = ["welcome to", "in this video", "thanks for watching", "subscribe", "like and subscribe"]
    if any(phrase in normalized[:100] for phrase in intro_outro_phrases):
        score -= 14
        reasons.append("may contain an intro or channel housekeeping")

    score = int(round(max(0, min(100, score))))
    if not reasons:
        reasons.append("ranked by transcript structure and timing")
    return score, reasons


def _collect_raw_candidates(
    segments: list[Segment], min_seconds: float, max_seconds: float, start_indices: Iterable[int]
) -> list[Candidate]:
    raw_candidates: list[Candidate] = []
    count = len(segments)
    for i in start_indices:
        start = segments[i].start
        collected: list[str] = []
        for j in range(i, count):
            if j > i and segments[j].start - segments[j - 1].end > 4.0:
                break
            collected.append(segments[j].text)
            end = segments[j].end
            duration = end - start
            if duration > max_seconds:
                break
            if duration < min_seconds:
                continue
            text = join_transcript_parts(collected).strip()
            score, reasons = score_candidate(start, end, text, min_seconds, max_seconds)
            if _is_natural_start(segments, i):
                score = min(100, score + 4)
            raw_candidates.append(Candidate(0, score, start, end, duration, len(tokenize(text)), text, reasons))
    return raw_candidates


def _select_non_overlapping(raw_candidates: list[Candidate], max_clips: int) -> list[Candidate]:
    raw_candidates.sort(key=lambda item: (item.score, item.word_count, -abs(item.duration - 36.0)), reverse=True)
    chosen: list[Candidate] = []
    for candidate in raw_candidates:
        overlaps = False
        for existing in chosen:
            intersection = max(0.0, min(candidate.end, existing.end) - max(candidate.start, existing.start))
            overlap_ratio = intersection / max(0.1, min(candidate.duration, existing.duration))
            if overlap_ratio >= 0.45:
                overlaps = True
                break
        if not overlaps:
            chosen.append(candidate)
        if len(chosen) >= max_clips:
            break
    return chosen


def build_candidates(
    segments: list[Segment], min_seconds: float, max_seconds: float, max_clips: int
) -> list[Candidate]:
    count = len(segments)
    natural_indices = [i for i in range(count) if _is_natural_start(segments, i)]
    chosen = _select_non_overlapping(
        _collect_raw_candidates(segments, min_seconds, max_seconds, natural_indices),
        max_clips,
    )
    if len(chosen) < max_clips and len(natural_indices) < count:
        fallback = _collect_raw_candidates(segments, min_seconds, max_seconds, range(count))
        for candidate in sorted(fallback, key=lambda item: (item.score, item.word_count, -abs(item.duration - 36.0)), reverse=True):
            if len(chosen) >= max_clips:
                break
            overlaps = any(
                max(0.0, min(candidate.end, existing.end) - max(candidate.start, existing.start))
                / max(0.1, min(candidate.duration, existing.duration)) >= 0.45
                for existing in chosen
            )
            if not overlaps:
                chosen.append(candidate)

    # Keep the chosen candidates in descending score order so rank #1 is always
    # the highest-scoring non-overlapping moment, not simply the earliest one.
    for rank, item in enumerate(chosen, start=1):
        item.rank = rank
    return chosen


def write_analysis_files(
    output_dir: Path, source: Path, segments: list[Segment], candidates: list[Candidate],
    min_seconds: float, max_seconds: float,
) -> tuple[Path, Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    transcript_path = output_dir / f"{source.stem}_transcript.txt"
    transcript_words, _estimated = normalize_word_segments(segments)
    readable_chunks: list[str] = []
    current_chunk: list[Segment] = []
    current_chars = 0
    for word in transcript_words:
        extra = len(word.text) + (1 if current_chunk else 0)
        pause = word.start - current_chunk[-1].end if current_chunk else 0.0
        if current_chunk and (current_chars + extra > 105 or pause > 1.0 or re.search(r"[.!?][\"')\]]?$", current_chunk[-1].text)):
            readable_chunks.append(
                f"[{format_time(current_chunk[0].start)} - {format_time(current_chunk[-1].end)}] "
                + join_transcript_parts([item.text for item in current_chunk])
            )
            current_chunk = []
            current_chars = 0
            extra = len(word.text)
        current_chunk.append(word)
        current_chars += extra
    if current_chunk:
        readable_chunks.append(
            f"[{format_time(current_chunk[0].start)} - {format_time(current_chunk[-1].end)}] "
            + join_transcript_parts([item.text for item in current_chunk])
        )
    transcript_path.write_text("\n".join(readable_chunks), encoding="utf-8")

    csv_path = output_dir / f"{source.stem}_clip_candidates.csv"
    with csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=["rank", "score", "start", "end", "duration_seconds", "word_count", "reasons", "transcript"])
        writer.writeheader()
        for item in candidates:
            writer.writerow({
                "rank": item.rank, "score": item.score,
                "start": format_time(item.start), "end": format_time(item.end),
                "duration_seconds": round(item.duration, 2), "word_count": item.word_count,
                "reasons": "; ".join(item.reasons), "transcript": item.text,
            })

    plan_path = output_dir / f"{source.stem}_clip_plan.json"
    payload = {
        "source_video": str(source),
        "created": datetime.now().astimezone().isoformat(timespec="seconds"),
        "selection_method": "transparent transcript heuristics; not an LLM judgement",
        "target_duration_seconds": {"minimum": min_seconds, "maximum": max_seconds},
        "candidates": [
            {**asdict(item), "start_time": format_time(item.start), "end_time": format_time(item.end)}
            for item in candidates
        ],
    }
    plan_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return transcript_path, csv_path, plan_path


def ass_timestamp(seconds: float) -> str:
    """Convert seconds to ASS h:mm:ss.cc time format."""
    centiseconds = max(0, int(round(seconds * 100)))
    hours, remainder = divmod(centiseconds, 360000)
    minutes, remainder = divmod(remainder, 6000)
    whole_seconds, cs = divmod(remainder, 100)
    return f"{hours}:{minutes:02d}:{whole_seconds:02d}.{cs:02d}"


def ass_escape_text(text: str) -> str:
    """Escape user/transcript text so it cannot be interpreted as ASS tags."""
    return text.replace("\\", r"\\").replace("{", r"\{").replace("}", r"\}")


def wrap_caption_words(words: list[str], max_chars: int) -> list[list[str]]:
    lines: list[list[str]] = []
    current: list[str] = []
    current_length = 0
    for word in words:
        extra = len(word) + (1 if current else 0)
        if current and current_length + extra > max_chars:
            lines.append(current)
            current = [word]
            current_length = len(word)
        else:
            current.append(word)
            current_length += extra
    if current:
        lines.append(current)
    return lines


def normalize_word_segments(segments: list[Segment]) -> tuple[list[Segment], bool]:
    """Convert transcript segments to timed words.

    Whisper.cpp -ml 1 normally supplies one word/token per subtitle entry. If a
    user-supplied transcript contains whole phrases, split its time span across
    words as a fallback and report that those timings are estimated.
    """
    words: list[Segment] = []
    estimated = False
    token_pattern = re.compile(r"[\w$]+(?:['’][\w]+)?|[^\w\s]", re.UNICODE)

    for segment in segments:
        tokens = token_pattern.findall(clean_subtitle_text(segment.text))
        if not tokens or segment.end <= segment.start:
            continue
        if len(tokens) > 1:
            estimated = True
            weights = [max(1, len(token)) for token in tokens]
            total_weight = sum(weights)
            duration = segment.end - segment.start
            cursor = segment.start
            for token, weight in zip(tokens, weights):
                token_end = cursor + duration * (weight / total_weight)
                if re.fullmatch(r"[^\w\s]", token) and words:
                    words[-1].text += token
                    words[-1].end = max(words[-1].end, token_end)
                else:
                    words.append(Segment(cursor, token_end, token))
                cursor = token_end
        else:
            token = tokens[0]
            if re.fullmatch(r"[^\w\s]", token) and words:
                words[-1].text += token
                words[-1].end = max(words[-1].end, segment.end)
            else:
                words.append(Segment(segment.start, segment.end, token))

    words.sort(key=lambda item: (item.start, item.end))
    return words, estimated


def group_caption_words(
    word_segments: list[Segment], candidate: Candidate,
    max_words: int = 5, max_chars: int = 31, max_pause: float = 0.48,
) -> list[list[Segment]]:
    """Create short readable caption phrases while retaining per-word timing."""
    clipped: list[Segment] = []
    for word in word_segments:
        start = max(word.start, candidate.start)
        end = min(word.end, candidate.end)
        if end - start >= 0.025 and word.text.strip():
            clipped.append(Segment(start, end, word.text.strip()))

    groups: list[list[Segment]] = []
    current: list[Segment] = []
    current_chars = 0
    for word in clipped:
        token = word.text
        extra = len(token) + (1 if current else 0)
        previous_ends_sentence = bool(current and re.search(r"[.!?][\"')\]]?$", current[-1].text))
        pause = word.start - current[-1].end if current else 0.0
        should_break = bool(current) and (
            len(current) >= max_words
            or current_chars + extra > max_chars
            or pause > max_pause
            or previous_ends_sentence
        )
        if should_break:
            groups.append(current)
            current = []
            current_chars = 0
            extra = len(token)
        current.append(word)
        current_chars += extra
    if current:
        groups.append(current)
    return groups


def make_dynamic_caption_text(words: list[str], active_index: int) -> tuple[str, int]:
    """Render a phrase with exactly one currently spoken word highlighted."""
    raw_length = len(" ".join(words))
    max_chars = 25 if raw_length <= 34 else 29
    font_size = 66 if raw_length <= 25 else 60 if raw_length <= 38 else 54
    lines = wrap_caption_words(words, max_chars)
    if len(lines) > 2:
        max_chars = 34
        font_size = 50
        lines = wrap_caption_words(words, max_chars)

    rendered_lines: list[str] = []
    cursor = 0
    for line in lines:
        rendered_words: list[str] = []
        for word in line:
            safe_word = ass_escape_text(word)
            color = r"{\c&H0000D7FF&}" if cursor == active_index else r"{\c&H00FFFFFF&}"
            rendered_words.append(color + safe_word + r"{\c&H00FFFFFF&}")
            cursor += 1
        rendered_lines.append(" ".join(rendered_words))
    return r"\N".join(rendered_lines), font_size


def write_clip_ass(segments: list[Segment], candidate: Candidate, ass_path: Path) -> int:
    """Create word-by-word karaoke-style captions from timed transcript words.

    The full short phrase remains visible, while the currently spoken word
    changes to yellow. Each word state has its own exact ASS event interval.
    """
    ass_path.parent.mkdir(parents=True, exist_ok=True)
    word_segments, estimated = normalize_word_segments(segments)
    groups = group_caption_words(word_segments, candidate)

    header = r"""[Script Info]
ScriptType: v4.00+
WrapStyle: 2
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709
PlayResX: 1080
PlayResY: 1920

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,Arial,62,&H00FFFFFF,&H0000D7FF,&H00101010,&H00000000,-1,0,0,0,100,100,0,0,1,5,3,2,72,72,270,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    dialogue_rows: list[str] = []
    for group in groups:
        if not group:
            continue
        phrase_words = [word.text for word in group]
        phrase_end = group[-1].end
        for active_index, word in enumerate(group):
            event_start = group[0].start if active_index == 0 else word.start
            if active_index < len(group) - 1:
                event_end = max(event_start + 0.04, group[active_index + 1].start)
            else:
                event_end = phrase_end
            event_end = min(event_end, phrase_end)
            if event_end - event_start < 0.025:
                continue

            caption_text, font_size = make_dynamic_caption_text(phrase_words, active_index)
            if not caption_text:
                continue

            animation = r"{\an2\pos(540,1585)\bord5\shad3\q2\fs" + str(font_size) + "}"
            if active_index == 0:
                animation = r"{\an2\pos(540,1585)\bord5\shad3\q2\fs" + str(font_size) + r"\fscx94\fscy94\fad(100,0)\t(0,130,\fscx100\fscy100)}"
            if active_index == len(group) - 1:
                animation = animation[:-1] + r"\fad(0,110)}"
            relative_start = max(0.0, event_start - candidate.start)
            relative_end = max(relative_start + 0.03, event_end - candidate.start)
            dialogue_rows.append(
                f"Dialogue: 0,{ass_timestamp(relative_start)},{ass_timestamp(relative_end)},Caption,,0,0,0,,{animation}{caption_text}"
            )

    if not dialogue_rows:
        raise RuntimeError(f"No timed word captions overlap candidate clip at {ass_path.name}.")
    ass_path.write_text(header + "\n".join(dialogue_rows) + "\n", encoding="utf-8-sig")
    return len(dialogue_rows)


def has_ffmpeg_ass_filter(ffmpeg: str) -> bool:
    result = run_capture([ffmpeg, "-hide_banner", "-filters"])
    return result.returncode == 0 and re.search(r"\bass\s+V->V", result.stdout) is not None


def build_video_filter(mode: str, caption_ass_name: str | None = None, duration: float | None = None) -> str:
    if mode == "blur":
        graph = (
            "[0:v]split=2[bgsrc][fgsrc];"
            "[bgsrc]scale=360:640:force_original_aspect_ratio=increase,crop=360:640,boxblur=12:3,scale=1080:1920[bg];"
            "[fgsrc]scale=1080:1920:force_original_aspect_ratio=decrease[fg];"
            "[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1,fps=30"
        )
    else:
        graph = (
            "[0:v]scale=1080:1920:force_original_aspect_ratio=decrease,"
            "pad=1080:1920:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,fps=30"
        )
    # Short fade handles avoid a hard visual jump at the first/last frame.
    if duration and duration > 0.6:
        fade_out_start = max(0.0, duration - 0.24)
        graph += f",fade=t=in:st=0:d=0.24,fade=t=out:st={fade_out_start:.3f}:d=0.24"
    if caption_ass_name:
        # Run FFmpeg from the output directory and pass only a safe basename here.
        safe_name = Path(caption_ass_name).name.replace("'", "")
        graph += f",ass=filename='{safe_name}'"
    graph += ",format=yuv420p[v]"
    return graph


def build_audio_filter(duration: float, normalize_audio: bool = True) -> str:
    """Build lightweight voice-clarity, loudness normalization, and fade filters."""
    filters: list[str] = []
    if normalize_audio:
        filters.extend([
            "highpass=f=80",
            "acompressor=threshold=-18dB:ratio=2.5:attack=15:release=120",
            "loudnorm=I=-14:TP=-1.5:LRA=11",
        ])
    if duration > 0.6:
        fade_out_start = max(0.0, duration - 0.24)
        filters.append("afade=t=in:st=0:d=0.12")
        filters.append(f"afade=t=out:st={fade_out_start:.3f}:d=0.24")
    return ",".join(filters)


def render_candidate(
    ffmpeg: str, source: Path, candidate: Candidate, output_path: Path, mode: str,
    caption_ass_name: str | None = None, has_audio: bool = True, normalize_audio: bool = True,
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    command = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-stats_period", "1",
        "-ss", f"{candidate.start:.3f}", "-i", str(source), "-t", f"{candidate.duration:.3f}",
        "-filter_complex", build_video_filter(mode, caption_ass_name, candidate.duration), "-map", "[v]", "-map", "0:a:0?",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "21", "-threads", "2",
        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart",
        "-progress", "pipe:1", "-nostats", str(output_path.resolve()),
    ]
    if has_audio:
        audio_filter = build_audio_filter(candidate.duration, normalize_audio=normalize_audio)
        if audio_filter:
            command.extend(["-af", audio_filter])
    print(f"\nRendering clip {candidate.rank} ({candidate.duration:.1f}s) with {('dynamic word-highlight captions' if caption_ass_name else 'no burned-in captions')}...")
    process = subprocess.Popen(
        command, cwd=str(output_path.parent.resolve()), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
    )
    assert process.stdout is not None
    last_percent = -1
    error_lines: list[str] = []
    for line in process.stdout:
        line = line.strip()
        if line:
            error_lines.append(line)
            if len(error_lines) > 30:
                error_lines.pop(0)
        if line.startswith("out_time="):
            try:
                timestamp = parse_timestamp(line.partition("=")[2])
                percent = min(100, int(timestamp / max(candidate.duration, 0.001) * 100))
                if percent != last_percent:
                    print(f"\rClip {candidate.rank} progress: {percent:3d}%", end="", flush=True)
                    last_percent = percent
            except ValueError:
                pass
        elif line == "progress=end":
            print(f"\rClip {candidate.rank} progress: 100%")
    code = process.wait()
    if code != 0:
        raise RuntimeError("FFmpeg failed to render a candidate:\n" + "\n".join(error_lines[-12:]))
    if not output_path.exists() or output_path.stat().st_size < 1024:
        raise RuntimeError(f"FFmpeg finished but the output file is missing or unexpectedly small: {output_path}")


def write_clip_srt(segments: list[Segment], candidate: Candidate, srt_path: Path) -> None:
    rows: list[str] = []
    index = 1
    word_segments, _estimated = normalize_word_segments(segments)
    for group in group_caption_words(word_segments, candidate):
        if not group:
            continue
        start = max(group[0].start, candidate.start)
        end = min(group[-1].end, candidate.end)
        if end <= start:
            continue
        text = join_transcript_parts([word.text for word in group])
        rows.extend([
            str(index),
            f"{format_time(start - candidate.start, srt=True)} --> {format_time(end - candidate.start, srt=True)}",
            text,
            "",
        ])
        index += 1
    srt_path.write_text("\r\n".join(rows), encoding="utf-8-sig")


def prompt_yes_no(prompt: str, default_yes: bool = True) -> bool:
    suffix = "[Y/n]" if default_yes else "[y/N]"
    answer = input(f"{prompt} {suffix}: ").strip().lower()
    if not answer:
        return default_yes
    return answer in {"y", "yes"}


def should_burn_generated_captions(no_captions: bool, source_has_burned_subtitles: bool) -> bool:
    """Avoid a second caption layer when the source already has hardcoded subtitles."""
    return not no_captions and not source_has_burned_subtitles


def prompt_caption_source() -> bool:
    """Ask explicitly; default to skipping generated captions when source status is uncertain.

    Returns True when the original contains permanently visible subtitles.
    """
    print("\nSUBTITLE CHECK — choose the state of the ORIGINAL picture:")
    print("  1. Subtitles are already visible permanently in the video (keep them; do NOT add another layer).")
    print("  2. There are NO visible subtitles (add our styled captions).")
    print("  3. I am not sure (safe option: do NOT add another caption layer).")
    while True:
        answer = input("Choose 1, 2 or 3 [3]: ").strip()
        if answer in {"", "3"}:
            return True
        if answer == "1":
            return True
        if answer == "2":
            return False
        print("Please type 1, 2 or 3.")


def add_boundary_handles(
    candidate: Candidate,
    source_duration: float,
    segments: list[Segment] | None = None,
    pre_roll: float = 0.55,
    post_roll: float = 0.25,
    max_seconds: float | None = None,
) -> Candidate:
    """Add natural breathing room and snap to sentence boundaries when segments exist.

    When transcript segments are provided, keeps starts aligned to the beginning
    of the sentence (without pulling in the previous sentence's final word) and
    expands endings to finish the current sentence within a small search window.
    Falls back to fixed padding when no segments are supplied.
    """
    if segments:
        start_idx = len(segments) - 1
        for i, seg in enumerate(segments):
            if seg.start <= candidate.start < seg.end:
                start_idx = i
                break
            if seg.start > candidate.start:
                start_idx = max(0, i - 1)
                break

        end_idx = len(segments) - 1
        for i, seg in enumerate(segments):
            if seg.start < candidate.end <= seg.end:
                end_idx = i
                break
            if seg.start >= candidate.end:
                end_idx = max(0, i - 1)
                break

        search_pre = max(pre_roll, 1.5)
        search_post = max(post_roll, 1.5)

        if start_idx > 0 and _is_sentence_end(segments[start_idx - 1].text):
            gap = max(0.0, segments[start_idx].start - segments[start_idx - 1].end)
            new_start = max(0.0, segments[start_idx].start - min(0.18, gap * 0.5))
        else:
            new_start = candidate.start
            for i in range(start_idx - 1, -1, -1):
                if segments[i].start < max(0.0, candidate.start - search_pre):
                    break
                if _is_sentence_end(segments[i].text):
                    new_start = segments[i + 1].start
                    break
                new_start = segments[i].start

        if _is_sentence_end(segments[end_idx].text):
            next_gap = (
                max(0.0, segments[end_idx + 1].start - segments[end_idx].end)
                if end_idx + 1 < len(segments)
                else post_roll
            )
            new_end = min(source_duration, segments[end_idx].end + min(post_roll, max(0.08, next_gap * 0.5)))
        else:
            new_end = candidate.end
            for i in range(end_idx, len(segments)):
                if segments[i].end > min(source_duration, candidate.end + search_post):
                    break
                new_end = segments[i].end
                if _is_sentence_end(segments[i].text):
                    break

        start = max(0.0, new_start)
        end = min(source_duration, new_end)
        if max_seconds is not None and end - start > max_seconds:
            end = min(source_duration, start + max_seconds)
    else:
        start = max(0.0, candidate.start - pre_roll)
        end = min(source_duration, candidate.end + post_roll)

    return replace(candidate, start=start, end=end, duration=max(0.0, end - start))


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Transcribe a supplied video locally, rank self-contained moments, and render smoother vertical clips."
    )
    parser.add_argument("video", nargs="?", help="Path to the source video")
    parser.add_argument("--transcript", help="Use an existing .srt or .vtt transcript instead of local Whisper")
    parser.add_argument("--min-seconds", type=float, default=DEFAULT_MIN_SECONDS)
    parser.add_argument("--max-seconds", type=float, default=DEFAULT_MAX_SECONDS)
    parser.add_argument("--max-clips", type=int, default=DEFAULT_MAX_CLIPS)
    parser.add_argument("--mode", choices=["blur", "black"], default="blur")
    parser.add_argument("--no-render", action="store_true", help="Create candidate reports only; do not render videos")
    parser.add_argument("--no-captions", action="store_true", help="Render without adding captions (no SRT sidecar created)")
    parser.add_argument(
        "--source-has-burned-subtitles", action="store_true",
        help="Tell the agent the source already has subtitles permanently visible in the picture; do not burn a second caption layer.",
    )
    parser.add_argument("--yes", action="store_true", help="Render candidate clips without asking")
    parser.add_argument(
        "--scene-threshold", type=float, default=4.0,
        help="FFmpeg scene-change sensitivity (lower detects more changes; default 4.0).",
    )
    parser.add_argument(
        "--no-scene-plan", action="store_true",
        help="Skip the V1.4 scene storyboard and composition plan.",
    )
    parser.add_argument(
        "--no-audio-polish", action="store_true",
        help="Disable voice compression and loudness normalization on rendered clips.",
    )
    args = parser.parse_args()

    raw_video = args.video or input("Paste or drag your FULL video here, then press Enter: ").strip().strip('"').strip("'")
    source = Path(raw_video).expanduser().resolve()
    if not source.is_file():
        print(f"ERROR: Video file not found: {source}")
        return 1
    if args.min_seconds <= 0 or args.max_seconds <= args.min_seconds or args.max_clips < 1:
        print("ERROR: Check the minimum/maximum duration and clip count settings.")
        return 1

    project_dir = Path(__file__).resolve().parent
    workspace_dir = project_dir / "workspace"
    output_dir = project_dir / "output" / source.stem
    workspace_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    try:
        ffmpeg = require_tool("ffmpeg")
        ffprobe = require_tool("ffprobe")
        info = probe_video(ffprobe, source)
        print("\nMEMECOIN CLIPPING AGENT — V1.4 SCENE COMPOSITION PLANNER + V1.3.3 CAPTIONS")
        print(f"Input: {source.name}")
        print(f"Duration: {info['duration']:.1f}s | Resolution: {info['width']}x{info['height']}")
        print(f"Target clip duration: {args.min_seconds:g}–{args.max_seconds:g}s")
        subtitle_streams = info.get("subtitle_streams", [])
        print(f"Selectable subtitle tracks detected: {len(subtitle_streams)}")
        if subtitle_streams:
            for track_index, track in enumerate(subtitle_streams, start=1):
                label = track.get("title") or track.get("language") or "metadata unavailable"
                print(f"  Track {track_index}: {track.get('codec', 'unknown')} ({label})")
            print("  Note: these are separate CC/subtitle tracks. The current MP4 renderer does not copy them; it can add fresh captions instead.")
        print("  Note: FFprobe cannot reliably detect subtitles permanently burned into the picture.")

        if args.transcript:
            transcript_path = Path(args.transcript).expanduser().resolve()
            if not transcript_path.is_file():
                raise RuntimeError(f"Transcript not found: {transcript_path}")
            print(f"\nUsing supplied transcript: {transcript_path.name}")
        else:
            if not info["has_audio"]:
                raise RuntimeError("The source video has no audio track to transcribe.")
            transcript_path = transcribe_video(ffmpeg, source, project_dir, workspace_dir)

        print("\n[3/3] Ranking possible moments from the transcript...")
        segments = parse_srt(transcript_path)
        candidates = build_candidates(segments, args.min_seconds, args.max_seconds, args.max_clips)
        if not candidates:
            raise RuntimeError(
                f"No complete candidate was found between {args.min_seconds:g} and {args.max_seconds:g} seconds. "
                "Try a shorter minimum duration or check that the transcript covers the whole video."
            )

        transcript_out, csv_out, plan_out = write_analysis_files(
            output_dir, source, segments, candidates, args.min_seconds, args.max_seconds,
        )
        scene_files: dict[str, Path] | None = None
        if not args.no_scene_plan:
            print("\n[Scene composition] Detecting source scene changes and building a visual storyboard...")
            try:
                scene_files = write_scene_composition_plan(
                    ffmpeg, source, output_dir, candidates, segments, project_dir,
                    threshold=args.scene_threshold,
                )
                print("Scene composition plan created:")
                print(f"  Storyboard: {scene_files['storyboard']}")
                print(f"  Scene labels CSV: {scene_files['csv']}")
                print(f"  Edit plan JSON: {scene_files['json']}")
                print(f"  Supporting asset manifest: {scene_files['assets_manifest']}")
            except RuntimeError as scene_error:
                print(f"WARNING: Scene composition planning was skipped: {scene_error}")
                print("The original clipping workflow can continue without the storyboard.")
        print(f"\nFound {len(candidates)} non-overlapping candidate moment(s):")
        for item in candidates:
            print("\n" + "=" * 72)
            print(f"RANK #{item.rank} | EDITORIAL SHORTLIST SCORE: {item.score}/100")
            print(f"Time: {format_time(item.start)} – {format_time(item.end)} ({item.duration:.1f}s)")
            print(f"Words: {item.word_count}")
            print("Why it ranked:")
            for reason in item.reasons:
                print(f"  - {reason}")
            print("Transcript preview:")
            preview = item.text if len(item.text) <= 500 else item.text[:497] + "..."
            print(f"  {preview}")

        print("\nAnalysis files saved:")
        print(f"  Transcript: {transcript_out}")
        print(f"  Candidate CSV: {csv_out}")
        print(f"  Clip plan: {plan_out}")
        print("\nIMPORTANT: Ranking is a transparent local heuristic, not a guarantee of virality or an LLM's understanding.")
        print("Scene note: V1.4 detects visual change points and creates a storyboard. It does not yet understand scene meaning or insert B-roll automatically.")
        print("Caption note: captions use Whisper.cpp word-level timestamps and a moving active-word highlight. Word-level timestamps are experimental; review sync and transcript accuracy. If source subtitles are already visible, V1.3.3 skips a second layer by default.")

        if args.no_render:
            print("\nCandidate analysis finished. Rendering was disabled by --no-render.")
            return 0
        should_render = args.yes or prompt_yes_no("Render these ranked candidate clips now?", default_yes=True)
        if not should_render:
            print("\nNo videos rendered. Candidate analysis has been saved for review.")
            return 0

        print("\nRendering the ranked moments as separate vertical videos...")
        source_has_burned_subtitles = args.source_has_burned_subtitles
        if not args.no_captions and not source_has_burned_subtitles:
            source_has_burned_subtitles = prompt_caption_source()
        burn_captions = should_burn_generated_captions(args.no_captions, source_has_burned_subtitles)
        if source_has_burned_subtitles:
            print("\nSafe subtitle mode: keeping the original picture unchanged and skipping a new burned-in caption layer.")
            print("This prevents duplicate subtitles when the source already contains visible text or when its subtitle status is uncertain.")
            print("No SRT sidecar is created when the source already has visible subtitles.")
        elif args.no_captions:
            print("\nCaption rendering disabled: no captions burned in and no SRT sidecar created.")
        if burn_captions and not has_ffmpeg_ass_filter(ffmpeg):
            raise RuntimeError("This FFmpeg build does not include the ASS/libass subtitle filter. Install a full FFmpeg build with libass, or rerun with --no-captions.")
        for item in candidates:
            output_path = output_dir / f"clip_{item.rank:02d}_{int(item.start):04d}s_vertical_1080x1920.mp4"
            ass_path = output_path.with_suffix(".ass")
            # Preserve a small amount of footage before/after the detected moment so
            # the clip does not start on the first syllable or stop on the last one.
            # Use transcript segments to find natural sentence boundaries.
            render_item = add_boundary_handles(
                item, info["duration"], segments, max_seconds=args.max_seconds + 0.8,
            )
            caption_count = write_clip_ass(segments, render_item, ass_path) if burn_captions else 0
            render_candidate(
                ffmpeg, source, render_item, output_path, args.mode,
                ass_path.name if burn_captions else None,
                has_audio=info["has_audio"],
                normalize_audio=not args.no_audio_polish,
            )
            rendered_info = probe_video(ffprobe, output_path)
            if (rendered_info["width"], rendered_info["height"]) != (WIDTH, HEIGHT):
                raise RuntimeError(f"Rendered clip has unexpected dimensions: {rendered_info['width']}x{rendered_info['height']}")
            if not (args.min_seconds - 1 <= rendered_info["duration"] <= args.max_seconds + 1):
                raise RuntimeError(f"Rendered clip duration is outside the expected range: {rendered_info['duration']:.1f}s")
            # Only create SRT sidecar when we burned NEW captions.
            # When source has burned-in subtitles or --no-captions, no sidecar is needed.
            if burn_captions:
                write_clip_srt(segments, render_item, output_path.with_suffix(".srt"))
            caption_note = f", {caption_count} dynamic word-highlight events burned in" if burn_captions else ", captions not burned in"
            print(f"Saved and verified: {output_path.name} ({rendered_info['width']}x{rendered_info['height']}, {rendered_info['duration']:.1f}s{caption_note})")

        print("\nSUCCESS — candidate clips have been rendered.")
        print(f"Output folder: {output_dir}")
        print("When new captions are burned in, an editable ASS sidecar and SRT sidecar are saved.")
        print("When source has existing subtitles or --no-captions is used, no SRT sidecar is created.")
        return 0
    except (RuntimeError, ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
