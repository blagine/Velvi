"""Local English forced alignment of VelvetVoice speech to selected words."""

from __future__ import annotations

from dataclasses import replace
from difflib import SequenceMatcher
import logging
from pathlib import Path
import re
import unicodedata

import numpy as np

from .text_segments import TextSegment, align_words_to_audio

log = logging.getLogger("velvi.alignment")


def _key(text: str) -> str:
    return "".join(c for c in text.casefold() if c.isalnum())


def spoken_words(segment: TextSegment) -> list[tuple[int, str]]:
    """Keep display indices when the normalizer expands one token into many."""
    aliases = {"=": "equals", "&": "and", "+": "plus", "%": "percent", "@": "at"}
    source = []
    for index, word in enumerate(segment.words):
        for part in word.text.split("_"):
            key = aliases.get(part, _key(part))
            if key or part.strip(".,:;!?—–-()"):
                source.append((index, key))
    if not source:
        return []
    spoken = (segment.normalized_text or segment.speak_text).split()
    matcher = SequenceMatcher(None, [key for _, key in source], list(map(_key, spoken)), autojunk=False)
    result = []
    for _, i, end, j, stop in matcher.get_opcodes():
        # Keep standalone symbols when verbalized (e.g. '=' -> 'equals').
        owners = [index for index, _ in source[i:end]] or [source[max(0, i - 1)][0]]
        for pos in range(j, stop):
            owner = owners[(pos - j) * len(owners) // (stop - j)]
            text = unicodedata.normalize("NFKD", spoken[pos].upper().replace("’", "'"))
            if any(c.isdigit() for c in text):
                # Unexpanded numbers have no labels in this English alphabet.
                return []
            for token in re.findall(r"[A-Z]+(?:'[A-Z]+)*", text):
                result.append((owner, token))
    return result


def align_passage(aligner, segments: list[TextSegment], pcm: np.ndarray, rate: int):
    """Restore per-sentence seeks after one continuous performance.

    Work on copies until every boundary is verified. A failed alignment must
    leave the player's original estimates intact for single-sentence synthesis.
    """
    text = " ".join(s.normalized_text or s.speak_text for s in segments)
    words = [replace(w) for s in segments for w in s.words]
    passage = TextSegment(0, text, text, normalized_text=text, words=words)
    align_words_to_audio(passage, pcm, rate)
    if not aligner.align(passage, pcm, rate):
        return None

    # Cut in the quietest 10 ms just before the next onset. The slices
    # partition the original samples exactly, even across a breath.
    offsets = np.cumsum([0] + [len(s.words) for s in segments])
    cuts = [0]
    hop = rate // 100
    for offset in offsets[1:-1]:
        onset = round(words[offset].start_s * rate)
        lower = round(words[offset - 1].start_s * rate) + 3 * hop
        count = min(12, (onset - lower) // hop)
        if count < 1 or onset >= len(pcm):
            return None
        start = onset - count * hop
        frames = pcm[start:onset].reshape(count, hop)
        quietest = int(np.argmin(np.mean(frames * frames, axis=1)))
        cuts.append(start + quietest * hop + hop // 2)
    cuts.append(len(pcm))
    if any(b - a < rate * 0.10 for a, b in zip(cuts, cuts[1:])):
        return None

    clips = []
    for i, segment in enumerate(segments):
        start, end = cuts[i:i + 2]
        duration = (end - start) / rate
        for word, aligned in zip(segment.words, words[offsets[i]:offsets[i + 1]]):
            word.start_s = min(duration, max(0.0, aligned.start_s - start / rate))
            word.end_s = min(duration, max(word.start_s, aligned.end_s - start / rate))
        segment.actual_duration_s = duration
        clips.append(pcm[start:end])
    return clips


class WordAligner:
    def __init__(self):
        import torch
        import torchaudio

        bundle = torchaudio.pipelines.WAV2VEC2_ASR_BASE_960H
        # Map the installed checkpoint instead of initializing a full model
        # and then copying another 360 MiB of weights into it. Retain the
        # stock loader for other torchaudio versions or older checkpoints.
        try:
            path = Path(torch.hub.get_dir()) / "checkpoints" / Path(bundle._path).name
            with torch.device("meta"):
                model = torchaudio.models.wav2vec2_model(**bundle._params)
            weights = torch.load(path, weights_only=True, map_location="cpu", mmap=True)
            # Match the ASR bundle's removal of non-speech dictionary entries.
            for key in ("aux.weight", "aux.bias"):
                rows = weights[key]
                weights[key] = rows[[i for i in range(len(rows)) if i not in bundle._remove_aux_axis]]
            model.load_state_dict(weights, assign=True)
            self.model = model.eval()
        except (AttributeError, KeyError, TypeError, OSError, RuntimeError, ValueError) as exc:
            log.warning("Using standard word timing loader: %s", exc)
            self.model = bundle.get_model(dl_kwargs={"progress": False})
        self.labels = {ch: i for i, ch in enumerate(bundle.get_labels())}
        self.rate = int(bundle.sample_rate)

    @classmethod
    def from_cache(cls) -> WordAligner | None:
        # Installation prefetches this optional model. Reading must work offline.
        try:
            import torch
            import torchaudio

            bundle = torchaudio.pipelines.WAV2VEC2_ASR_BASE_960H
            if (Path(torch.hub.get_dir()) / "checkpoints" / Path(bundle._path).name).is_file():
                return cls()
        except Exception as exc:
            log.warning("Speech alignment unavailable: %s", exc)
        return None

    def align(self, segment: TextSegment, pcm: np.ndarray, rate: int) -> bool:
        """Refine precomputed estimates only if the transcript fits the audio."""
        import torch
        from torchaudio import functional as audio

        tokens = spoken_words(segment)
        if len(tokens) < 2 or not 0.15 < len(pcm) / rate < 40:
            return False
        transcript = "|".join(text for _, text in tokens)
        target = [self.labels[c] for c in transcript]
        required = len(target) + sum(a == b for a, b in zip(target, target[1:]))
        with torch.inference_mode():
            samples = audio.resample(torch.from_numpy(pcm), rate, self.rate)
            emission = self.model(samples[None, :])[0].log_softmax(-1)
            if emission.size(1) < required:
                return False
            path, scores = audio.forced_align(emission, torch.tensor([target], dtype=torch.int32))
            spans = audio.merge_tokens(path[0], scores[0].exp())
        if len(spans) != len(target) or np.mean([s.score for s in spans]) < 0.35:
            return False

        # Wav2Vec2 emits a frame every 20 ms. The first letter usually peaks
        # just after the onset. Leave a small lead for consonants and seeking.
        starts = {}
        offset = 0
        for owner, token in tokens:
            starts.setdefault(owner, max(0.0, spans[offset].start * 0.02 - 0.02))
            offset += len(token) + 1
        if len(starts) < 2:
            return False

        # At a clear pause the acoustic attack is more precise than the
        # first CTC letter, which can land late on a vowel or early in silence.
        window = max(1, rate // 100)
        frames = pcm[:len(pcm) // window * window].reshape(-1, window)
        rms = np.sqrt(np.mean(frames * frames, axis=1))
        voiced = np.flatnonzero(rms > max(1e-5, rms.max() * 0.035))
        if voiced.size:
            attacks = voiced[np.diff(voiced, prepend=-10) >= 9] * window / rate
            refined = starts.copy()
            for key, estimate in starts.items():
                nearest = attacks[np.argmin(np.abs(attacks - estimate))]
                if abs(nearest - estimate) < 0.10:
                    refined[key] = max(0.0, float(nearest) - 0.02)
            if np.all(np.diff(list(refined.values())) > 0):
                starts = refined

        # Unspoken punctuation takes no time. Preserve the first and last
        # acoustic edges from the RMS pass, including quiet consonants.
        first = min(starts)
        starts[first] = min(starts[first], segment.words[0].start_s)
        boundary = max(segment.words[-1].end_s, starts[max(starts)] + 0.02)
        for index in reversed(range(len(segment.words))):
            word = segment.words[index]
            word.end_s = boundary
            word.start_s = starts.get(index, boundary)
            boundary = word.start_s
        return True
