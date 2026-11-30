# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Voice in (optional SpeechRecognition) and spoken replies (Windows SAPI)."""
from __future__ import annotations

import array
import subprocess
import sys


class VoiceUnavailable(RuntimeError):
    pass


# SpeechRecognition's default energy_threshold is 300, and its ambient
# calibration only pulls that down part-way in 0.5s. On a low-gain mic
# (measured on a real laptop: silence RMS ~0.7, speech RMS 22-194) speech
# then never crosses the threshold and listen() times out with "nothing
# heard". Starting low and letting calibration raise it in a loud room
# works for both: quiet room -> threshold stays low, loud room ->
# adjust_for_ambient_noise lifts it toward ambient * 1.5.
_INITIAL_ENERGY_THRESHOLD = 40


def _make_recogniser(sr):
    recogniser = sr.Recognizer()
    recogniser.energy_threshold = _INITIAL_ENERGY_THRESHOLD
    recogniser.dynamic_energy_threshold = True
    return recogniser


def normalise_gain(raw: bytes, sample_width: int = 2,
                   target_peak: int = 22937, max_gain: float = 40.0) -> bytes:
    """Scale quiet 16-bit PCM up toward ``target_peak`` (0.7 of full scale).

    Low-gain mics hand the recogniser near-silence even when phrase
    detection works; normalising first makes transcription far more
    reliable. Already-loud audio (gain would be <= 1.5) is returned
    unchanged, and gain is capped so a silent clip stays silent rather
    than amplifying noise to full scale.
    """
    if sample_width != 2 or len(raw) < 2:
        return raw
    samples = array.array("h")
    samples.frombytes(raw[: len(raw) - (len(raw) % 2)])
    if sys.byteorder == "big":
        samples.byteswap()
    peak = max((abs(s) for s in samples), default=0)
    if peak == 0:
        return raw
    gain = min(target_peak / peak, max_gain)
    if gain <= 1.5:
        return raw
    scaled = array.array(
        "h", (max(-32768, min(32767, int(s * gain))) for s in samples))
    if sys.byteorder == "big":
        scaled.byteswap()
    return scaled.tobytes()


def _normalised(sr, audio):
    """Return an AudioData with gain normalised, or the original on error."""
    try:
        raw = audio.get_raw_data()
        boosted = normalise_gain(raw, audio.sample_width)
        if boosted is raw or boosted == raw:
            return audio
        return sr.AudioData(boosted, audio.sample_rate, audio.sample_width)
    except Exception:
        return audio


def transcribe_once(timeout: float = 10.0) -> str:
    """Listen once on the microphone and return the transcript.

    Needs the voice extra plus a microphone backend (PyAudio on Windows):
        pip install "winfall[voice]" PyAudio
    """
    try:
        import speech_recognition as sr
    except ImportError:
        raise VoiceUnavailable(
            'Voice input needs SpeechRecognition: pip install "winfall[voice]" '
            "PyAudio") from None
    recogniser = _make_recogniser(sr)
    try:
        with sr.Microphone() as source:
            recogniser.adjust_for_ambient_noise(source, duration=1.0)
            audio = recogniser.listen(source, timeout=timeout)
    except Exception as exc:  # no mic / no PyAudio / timeout
        raise VoiceUnavailable(f"microphone unavailable: {exc}") from None
    try:
        return recogniser.recognize_google(_normalised(sr, audio))
    except Exception as exc:
        raise VoiceUnavailable(f"could not transcribe speech: {exc}") from None


def speak(text: str) -> bool:
    """Speak via Windows SAPI. Returns False off Windows (caller prints instead)."""
    if sys.platform != "win32":
        return False
    safe = text.replace("'", "''")
    script = ("Add-Type -AssemblyName System.Speech; "
              f"(New-Object System.Speech.Synthesis.SpeechSynthesizer).Speak('{safe}')")
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", script],
                       check=False, timeout=60,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except (OSError, subprocess.TimeoutExpired):
        return False


# --- Partial transcripts ----------------------------------------------------
# Freefall/Skydive start planning while you are still speaking. The
# recogniser emits partial transcripts; the session hands each stable
# partial to a planner callback early, then the final transcript
# supersedes it (revision). Planning on a partial is speculative: the
# callback must treat it as a draft, and only the final may act.

from dataclasses import dataclass, field


@dataclass
class PartialEvent:
    text: str
    final: bool = False
    revision: int = 0


class PartialTranscriptSession:
    """Feed partials in; get early-plan + final callbacks out.

    ``on_partial(text)`` fires when a partial grows by at least
    ``min_growth`` characters since the last one sent (so the planner
    is not restarted on every syllable). ``on_final(text)`` fires once.
    """

    def __init__(self, on_partial=None, on_final=None,
                 min_growth: int = 12) -> None:
        self.on_partial = on_partial
        self.on_final = on_final
        self.min_growth = min_growth
        self.events: list[PartialEvent] = []
        self._last_sent = ""
        self._revision = 0
        self.final_text: str | None = None

    def feed_partial(self, text: str) -> bool:
        """Returns True when this partial was sent for early planning."""
        text = (text or "").strip()
        if not text or self.final_text is not None:
            return False
        self._revision += 1
        self.events.append(PartialEvent(text, False, self._revision))
        if len(text) - len(self._last_sent) < self.min_growth \
                and self._last_sent:
            return False
        self._last_sent = text
        if self.on_partial is not None:
            self.on_partial(text)
        return True

    def feed_final(self, text: str) -> str:
        text = (text or "").strip()
        self._revision += 1
        self.events.append(PartialEvent(text, True, self._revision))
        self.final_text = text
        if self.on_final is not None:
            self.on_final(text)
        return text

    @property
    def revised(self) -> bool:
        """True when the final transcript differs from the last partial
        sent for early planning (the draft plan must be discarded)."""
        return bool(self._last_sent and self.final_text is not None
                    and self.final_text != self._last_sent)


class FakeRecognizer:
    """Scripted recogniser for tests/demo: yields partials then final."""

    def __init__(self, partials, final: str) -> None:
        self.partials = list(partials)
        self.final = final

    def run(self, session: PartialTranscriptSession) -> str:
        for partial in self.partials:
            session.feed_partial(partial)
        return session.feed_final(self.final)


def transcribe_with_partials(session: PartialTranscriptSession,
                             timeout: float = 30.0) -> str:
    """Best-effort live partials via SpeechRecognition's background
    listener. Raises VoiceUnavailable with the install hint when the
    voice extra / microphone backend is missing."""
    try:
        import speech_recognition as sr
    except ImportError:
        raise VoiceUnavailable(
            'Voice input needs SpeechRecognition: pip install '
            '"winfall[voice]" PyAudio') from None
    recogniser = _make_recogniser(sr)
    try:
        source = sr.Microphone()
    except Exception as exc:
        raise VoiceUnavailable(f"microphone unavailable: {exc}") from None

    def _callback(_recogniser, audio):
        try:
            text = recogniser.recognize_google(
                _normalised(sr, audio), show_all=False)
        except Exception:
            return
        if text:
            session.feed_partial(text)

    with source as mic:
        recogniser.adjust_for_ambient_noise(mic, duration=1.0)
    stop = recogniser.listen_in_background(source, _callback)
    try:
        import time
        deadline = time.monotonic() + timeout
        while session.final_text is None and time.monotonic() < deadline:
            time.sleep(0.1)
    finally:
        stop(wait_for_stop=False)
    if session.final_text is None:
        # Promote the last partial heard, if any, else fail honestly.
        if session.events:
            return session.feed_final(session.events[-1].text)
        raise VoiceUnavailable("could not transcribe speech: nothing heard")
    return session.final_text
