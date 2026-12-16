"""
Voice I/O for mini-skydive: mic -> faster-whisper (GPU) -> text, and text -> Windows speech.

- Recording: simple energy VAD. Starts when you speak, stops after ~0.8 s of silence.
- Whisper "translate" turns Hindi / Hinglish speech into an English goal, which small
  vision models follow much better than Devanagari.
- TTS uses Windows' built-in System.Speech through PowerShell: no extra packages.
"""

import importlib.util
import os
import queue
import re
import subprocess
import time

import numpy as np
import sounddevice as sd

SR = 16000
BLOCK = 480            # 30 ms at 16 kHz
SILENCE_END = 0.8      # seconds of quiet that ends an utterance
MAX_UTTERANCE = 15     # seconds

# Vocabulary hint: biases Whisper toward the wake word, app names and Hinglish verbs.
HINT = ("Skydive, open YouTube, Chrome, Notepad, WhatsApp, Spotify, Gmail, Settings. "
        "Search, play, type, close. YouTube pe gaana chalao, Chrome kholo, band karo.")

# Whisper makes these up from silence / noise.
HALLUCINATIONS = {"", "you", "thank you", "thank you.", "thanks for watching!", "bye.",
                  "thank you for watching.", ".", "okay.", "so"}


def _add_cuda_dlls():
    """pip's nvidia-cublas-cu12 / nvidia-cudnn-cu12 put their DLLs in site-packages/nvidia/*/bin.
    ctranslate2 (faster-whisper) needs them on the DLL search path."""
    spec = importlib.util.find_spec("nvidia")
    if not spec or not spec.submodule_search_locations:
        return
    for root in spec.submodule_search_locations:
        for sub in os.listdir(root):
            d = os.path.join(root, sub, "bin")
            if os.path.isdir(d):
                os.add_dll_directory(d)
                os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")


class Ear:
    def __init__(self, model="small", device="cuda", translate=True, language=None):
        _add_cuda_dlls()
        from faster_whisper import WhisperModel
        self.translate, self.language = translate, language
        self.model = None
        if device == "cuda":
            try:
                self.model = WhisperModel(model, device="cuda", compute_type="int8_float16")
                self._transcribe(np.zeros(SR, dtype=np.float32))   # fail now, not mid-command
                print(f"Whisper {model} on GPU")
            except Exception as e:
                print(f"Whisper GPU failed ({str(e)[:120]}), using CPU (slower)")
                self.model = None
        if self.model is None:
            self.model = WhisperModel(model, device="cpu", compute_type="int8")
            print(f"Whisper {model} on CPU")
        self.noise = 0.004

    # ------------------------------------------------------------ recording

    def calibrate(self, seconds=0.6):
        audio = sd.rec(int(seconds * SR), samplerate=SR, channels=1, dtype="float32")
        sd.wait()
        self.noise = max(float(np.sqrt(np.mean(audio ** 2))), 0.002)
        print(f"  mic noise {self.noise:.3f}, speech threshold {self._start_thresh():.3f}"
              f" (raise SKY_MIC_FACTOR if it triggers on noise, lower it if it misses you)")

    def _start_thresh(self):
        return max(self.noise * float(os.environ.get("SKY_MIC_FACTOR", 3.0)), 0.012)

    def record(self, timeout=None):
        """Block until an utterance is spoken. Returns float32 audio, or None on timeout."""
        q = queue.Queue()
        start_thresh = self._start_thresh()
        stop_thresh = start_thresh * 0.6
        pre, frames = [], []
        speaking, quiet, t0 = False, 0.0, time.time()

        def cb(indata, n, t, status):
            q.put(indata[:, 0].copy())

        with sd.InputStream(samplerate=SR, channels=1, dtype="float32", blocksize=BLOCK, callback=cb):
            while True:
                block = q.get()
                rms = float(np.sqrt(np.mean(block ** 2)))
                if not speaking:
                    pre = (pre + [block])[-10:]   # keep 300 ms before speech starts
                    if rms > start_thresh:
                        speaking, frames = True, pre[:]
                    elif timeout and time.time() - t0 > timeout:
                        return None
                    continue
                frames.append(block)
                quiet = quiet + BLOCK / SR if rms < stop_thresh else 0.0
                if quiet > SILENCE_END or len(frames) * BLOCK / SR > MAX_UTTERANCE:
                    break
        audio = np.concatenate(frames)
        return audio if len(audio) > SR * 0.4 else None   # ignore clicks / coughs

    # ------------------------------------------------------------ speech to text

    def _transcribe(self, audio):
        segs, info = self.model.transcribe(
            audio, task="translate" if self.translate else "transcribe",
            language=self.language, beam_size=5, condition_on_previous_text=False,
            initial_prompt=HINT, vad_filter=True,   # Silero VAD: drops non-speech -> fewer hallucinations
            vad_parameters={"min_silence_duration_ms": 500})
        # Whisper invents sentences from noise; those come with low confidence.
        segs = [s for s in segs if s.no_speech_prob < 0.6 and s.avg_logprob > -1.0]
        return " ".join(s.text.strip() for s in segs).strip(), info.language

    def listen(self, timeout=None):
        """Record one utterance and return its text ('' if nothing usable)."""
        audio = self.record(timeout)
        if audio is None:
            return ""
        t = time.time()
        text, lang = self._transcribe(audio)
        if text.lower() in HALLUCINATIONS:
            return ""
        print(f"  heard ({lang}, {time.time() - t:.1f}s): {text}")
        return text


# ---------------------------------------------------------------- yes / no + wake word

YES = re.compile(r"\b(yes|yeah|yep|yup|sure|ok|okay|do it|go ahead|haan|ha|han|ji|kar do|confirm)\b", re.I)
NO = re.compile(r"\b(no|nope|don'?t|stop|cancel|nahi|mat)\b", re.I)
WAKE = re.compile(r"^\W*(?:hey|hi|ok|okay)?\W*sky\s*-?\s*(?:dive|diver|drive|dives|five|die)\b[\s,.!?:-]*", re.I)
EXIT = re.compile(r"^\W*(exit|quit|goodbye|bye bye|shut up|band karo|stop listening)\W*$", re.I)


def parse_yes(text):
    if NO.search(text):
        return False
    return bool(YES.search(text))


def strip_wake(text):
    """'Skydive, open notepad' -> 'open notepad'. Returns None if no wake word."""
    m = WAKE.match(text)
    return text[m.end():].strip() if m else None

# ---------------------------------------------------------------- text to speech

_PS = ("Add-Type -AssemblyName System.Speech; "
       "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
       "$s.Rate = 1; $s.Speak($env:SKY_SAY)")


class Mouth:
    def __init__(self, enabled=True):
        self.enabled = enabled
        self.proc = None

    def say(self, text, wait=False):
        print(f"Skydive: {text}")
        if not self.enabled or not text:
            return
        self.stop()
        # Text goes through an env var, never into the command line, so no injection.
        env = dict(os.environ, SKY_SAY=text)
        self.proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS],
            env=env, creationflags=subprocess.CREATE_NO_WINDOW)
        if wait:
            self.proc.wait()

    def wait(self):
        if self.proc:
            self.proc.wait()

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
