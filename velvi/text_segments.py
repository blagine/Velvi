"""Markdown cleanup, abbreviation-safe sentence segmentation, and audio word alignment."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
import numpy as np

from .config import SAMPLE_RATE

_ABBREVIATIONS = {
    "dr", "mr", "mrs", "ms", "prof", "sr", "jr", "st", "vs", "etc",
    "e.g", "i.e", "cf", "al", "fig", "no", "vol", "pp", "inc", "ltd", "co",
    "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec",
}

_URL_RE = re.compile(r"https?://\S+")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]+\)")
_CODE_FENCE_RE = re.compile(r"```[a-zA-Z0-9_+-]*\n?(.*?)```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`([^`]+)`")
_BOLD_ITALIC_RE = re.compile(r"(\*{1,3}|_{1,3})(.+?)\1")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+", re.MULTILINE)
_BLOCKQUOTE_RE = re.compile(r"^\s{0,3}>\s?", re.MULTILINE)
_BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+", re.MULTILINE)
_HRULE_RE = re.compile(r"^\s*[-*_]{3,}\s*$", re.MULTILINE)
_MULTI_SPACE_RE = re.compile(r"[ \t\f\v]+")
_WORD_RE = re.compile(r"\S+")


@dataclass
class WordSpan:
    text: str
    start_char: int
    end_char: int
    weight: float
    start_s: float = 0.0
    end_s: float = 0.0


@dataclass
class TextSegment:
    index: int
    display_text: str
    speak_text: str
    normalized_text: str = ""
    words: list[WordSpan] = field(default_factory=list)
    estimated_duration_s: float = 1.0
    actual_duration_s: float | None = None
    paragraph_break_before: bool = False

    @property
    def duration_s(self) -> float:
        return self.actual_duration_s if self.actual_duration_s is not None else self.estimated_duration_s


def clean_for_speech(text: str) -> str:
    """Strip markdown formatting noise while preserving prose, math, numbers, and punctuation."""
    s = text.replace("\r\n", "\n").replace("\r", "\n")
    s = _HRULE_RE.sub("", s)
    s = _MD_IMAGE_RE.sub(lambda m: m.group(1), s)
    s = _MD_LINK_RE.sub(lambda m: m.group(1), s)
    s = _CODE_FENCE_RE.sub(lambda m: m.group(1).strip(), s)
    s = _INLINE_CODE_RE.sub(lambda m: m.group(1), s)
    # Apply bold/italic stripping twice to catch nested formatting like ***text***
    for _ in range(2):
        s = _BOLD_ITALIC_RE.sub(lambda m: m.group(2), s)
    s = _HEADING_RE.sub("", s)
    s = _BLOCKQUOTE_RE.sub("", s)
    s = _BULLET_RE.sub("", s)
    # Simplify bare URLs to domain so speech stays natural
    s = _URL_RE.sub(lambda m: _shorten_url(m.group(0)), s)
    s = _MULTI_SPACE_RE.sub(" ", s)
    return s.strip()


def _shorten_url(url: str) -> str:
    cleaned = re.sub(r"^https?://(?:www\.)?", "", url)
    domain = cleaned.split("/", 1)[0].rstrip(".,;:!?)")
    return domain or url


def _count_syllables(word: str) -> int:
    core = re.sub(r"[^a-zA-Z0-9]", "", word).lower()
    if not core:
        return 1
    if any(ch.isdigit() for ch in core):
        return max(1, min(6, len(core)))
    if len(core) <= 3:
        return 1
    core = re.sub(r"(?:[^laeiouy]es|ed|[^laeiouy]e)$", "", core)
    core = re.sub(r"^y", "", core)
    groups = re.findall(r"[aeiouy]{1,2}", core)
    return max(1, len(groups))


def _word_weight(word: str) -> float:
    syllables = _count_syllables(word)
    base = 0.65 + 0.55 * syllables
    # Longer words or math/symbol tokens take slightly longer when spoken
    if re.search(r"[=+*/<>≤≥≠∈±×÷%$£€₹@#&]", word):
        base += 0.9
    if word.endswith((".", "!", "?")):
        base += 0.95
    elif word.endswith((";", ":")):
        base += 0.55
    elif word.endswith((",", "—", "–")):
        base += 0.4
    return base


def _is_sentence_boundary(text: str, dot_idx: int) -> bool:
    """Return True if punctuation at dot_idx ends a sentence (avoiding abbreviations/decimals/URLs)."""
    ch = text[dot_idx]
    if ch in "!?":
        # Skip repeated punctuation like "!!" or "?!"
        if dot_idx + 1 < len(text) and text[dot_idx + 1] in "!?":
            return False
        return True
    if ch != ".":
        return False

    # Ellipsis "..."
    if (dot_idx > 0 and text[dot_idx - 1] == ".") or (dot_idx + 1 < len(text) and text[dot_idx + 1] == "."):
        return False

    # Decimal number or version string like 3.14 or v1.2
    prev_ch = text[dot_idx - 1] if dot_idx > 0 else ""
    next_ch = text[dot_idx + 1] if dot_idx + 1 < len(text) else ""
    if prev_ch.isdigit() and next_ch.isdigit():
        return False

    # Must be followed by whitespace/quote/end-of-string
    after = dot_idx + 1
    while after < len(text) and text[after] in "\"')]}":
        after += 1
    if after < len(text) and not text[after].isspace():
        return False

    # Extract token immediately before the period
    start = dot_idx
    while start > 0 and (text[start - 1].isalnum() or text[start - 1] == "."):
        start -= 1
    token = text[start:dot_idx].lower()
    if not token:
        return False
    if token in _ABBREVIATIONS:
        return False
    # Single-letter initial like "A." or "U.S."
    if len(token) == 1 and token.isalpha():
        return False
    if re.fullmatch(r"v\d+(?:\.\d+)*", token):
        return False
    # Inside an e.g. / i.e. token with internal period
    if re.fullmatch(r"(?:[a-z]\.)+[a-z]", token):
        return False
    return True


def _split_sentences(paragraph: str) -> list[str]:
    sentences: list[str] = []
    start = 0
    n = len(paragraph)
    i = 0
    while i < n:
        ch = paragraph[i]
        if ch in ".!?" and _is_sentence_boundary(paragraph, i):
            end = i + 1
            while end < n and paragraph[end] in "\"')]}":
                end += 1
            chunk = paragraph[start:end].strip()
            if chunk:
                sentences.append(chunk)
            start = end
            while start < n and paragraph[start].isspace():
                start += 1
            i = start
            continue
        i += 1
    tail = paragraph[start:].strip()
    if tail:
        sentences.append(tail)
    return sentences


def _split_long_sentence(sentence: str, max_chars: int, max_words: int) -> list[str]:
    """Sub-split overly long sentences cleanly at clause boundaries, then word boundaries."""
    words = sentence.split()
    if len(sentence) <= max_chars and len(words) <= max_words:
        return [sentence]

    # First try splitting on clause delimiters keeping delimiters attached
    parts = re.split(r"(?<=[;:,—–])\s+", sentence)
    chunks: list[str] = []
    current = ""
    for part in parts:
        part = part.strip()
        if not part:
            continue
        if not current:
            current = part
        elif len(current) + 1 + len(part) <= max_chars and len(current.split()) + len(part.split()) <= max_words:
            current = f"{current} {part}"
        else:
            chunks.append(current)
            current = part
    if current:
        chunks.append(current)

    # Hard-wrap any remaining oversized clause on word boundaries
    final: list[str] = []
    for chunk in chunks:
        cwords = chunk.split()
        if len(chunk) <= max_chars and len(cwords) <= max_words:
            final.append(chunk)
            continue
        buf: list[str] = []
        buf_len = 0
        for w in cwords:
            add_len = len(w) + (1 if buf else 0)
            if buf and (buf_len + add_len > max_chars or len(buf) + 1 > max_words):
                final.append(" ".join(buf))
                buf = [w]
                buf_len = len(w)
            else:
                buf.append(w)
                buf_len += add_len
        if buf:
            final.append(" ".join(buf))
    return final


def _build_word_spans(display_text: str) -> list[WordSpan]:
    spans: list[WordSpan] = []
    for match in _WORD_RE.finditer(display_text):
        word = match.group(0)
        spans.append(
            WordSpan(
                text=word,
                start_char=match.start(),
                end_char=match.end(),
                weight=_word_weight(word),
            )
        )
    return spans


def segment_text(raw: str, max_chars: int = 210, max_words: int = 38) -> list[TextSegment]:
    """Split arbitrary text into synthesis-safe TextSegments with paragraph & word metadata."""
    if not raw or not raw.strip():
        return []

    normalized_newlines = raw.replace("\r\n", "\n").replace("\r", "\n").strip()
    raw_paragraphs = re.split(r"\n\s*\n+", normalized_newlines)
    segments: list[TextSegment] = []

    for p_idx, raw_para in enumerate(raw_paragraphs):
        # Preserve single-line bullet/list items as separate lines if needed
        para_lines = [line.strip() for line in raw_para.split("\n") if line.strip()]
        if not para_lines:
            continue
        joined = " ".join(para_lines)
        cleaned_para = clean_for_speech(joined)
        if not cleaned_para:
            continue

        sentences = _split_sentences(cleaned_para)
        first_in_para = True
        for sent in sentences:
            for chunk in _split_long_sentence(sent, max_chars=max_chars, max_words=max_words):
                chunk = chunk.strip()
                if not chunk:
                    continue
                words = _build_word_spans(chunk)
                if not words:
                    continue
                total_weight = sum(w.weight for w in words)
                # Empirical ~2.6 words/sec (~4.3 weight units/sec) baseline before synthesis
                est_dur = max(0.55, total_weight * 0.21)
                seg = TextSegment(
                    index=len(segments),
                    display_text=chunk,
                    speak_text=chunk,
                    words=words,
                    estimated_duration_s=est_dur,
                    paragraph_break_before=(p_idx > 0 and first_in_para),
                )
                # Populate initial estimated word times
                cursor = 0.0
                for w in words:
                    dur = est_dur * (w.weight / max(total_weight, 1e-6))
                    w.start_s = cursor
                    w.end_s = cursor + dur
                    cursor += dur
                segments.append(seg)
                first_in_para = False

    return segments


def align_words_to_audio(
    segment: TextSegment,
    pcm_48k: np.ndarray,
    sample_rate: int = SAMPLE_RATE,
) -> None:
    """Detect vocalized boundaries via 20 ms RMS envelope and map word spans proportionally."""
    n_samples = int(pcm_48k.shape[0])
    total_s = n_samples / float(sample_rate)
    segment.actual_duration_s = total_s

    words = segment.words
    if not words:
        return
    if n_samples <= 0 or total_s <= 0.02:
        for w in words:
            w.start_s = 0.0
            w.end_s = max(0.0, total_s)
        return

    win = max(1, int(sample_rate * 0.02))  # 20 ms window
    n_wins = n_samples // win
    active_start_s = 0.0
    active_end_s = total_s

    if n_wins >= 3:
        framed = pcm_48k[: n_wins * win].reshape(n_wins, win)
        rms = np.sqrt(np.mean(framed * framed, axis=1))
        peak = float(np.max(rms)) if rms.size else 0.0
        if peak > 1e-5:
            threshold = max(peak * 0.06, 0.004)
            voiced = np.flatnonzero(rms >= threshold)
            if voiced.size:
                active_start_s = max(0.0, (int(voiced[0]) * win) / sample_rate)
                active_end_s = min(total_s, ((int(voiced[-1]) + 1) * win) / sample_rate)

    if active_end_s <= active_start_s + 0.05:
        active_start_s = 0.0
        active_end_s = total_s

    span_s = active_end_s - active_start_s
    total_weight = sum(w.weight for w in words) or float(len(words))
    cursor = active_start_s
    for i, w in enumerate(words):
        dur = span_s * (w.weight / total_weight)
        w.start_s = cursor
        w.end_s = active_end_s if i == len(words) - 1 else cursor + dur
        cursor = w.end_s
