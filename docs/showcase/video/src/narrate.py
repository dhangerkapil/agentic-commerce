"""Narration for the Trusted agentic commerce on Microsoft Foundry video.

Synthesizes every beat in script.json with Azure AI Speech (Microsoft Entra ID auth, no keys), trims silence, transcribes
each clip back with speech-to-text as a pronunciation check, and writes narration.json with per-beat durations and the
timeline (beat start/end inside each scene) that the scene renderer and the composer use.

Usage:  python narrate.py <work-dir> [--voice en-US-Andrew:DragonHDLatestNeural] [--force] [--no-stt]
Env:    SPEECH_RESOURCE_ID (an Azure AI Services or Speech resource), SPEECH_REGION, AZURE_TENANT_ID; the signed-in Azure
        CLI identity needs a Speech data-plane role on it (for example Cognitive Services Speech User or Foundry User).
"""

import argparse
import difflib
import hashlib
import json
import os
import re
import time
import wave
from pathlib import Path
from xml.sax.saxutils import escape

import httpx
import numpy as np
from azure.identity import AzureCliCredential

HERE = Path(__file__).resolve().parent
RESOURCE_ID = os.environ.get("SPEECH_RESOURCE_ID", "")
REGION = os.environ.get("SPEECH_REGION", "eastus2")
TENANT = os.environ.get("AZURE_TENANT_ID", "")
RATE = 48000
DEFAULT_PAUSE = 0.35


class Speech:
    def __init__(self) -> None:
        # az can take a minute to mint a token on some machines
        self.credential = AzureCliCredential(tenant_id=TENANT, process_timeout=150)
        self.token, self.expires = "", 0.0

    def _auth(self) -> str:
        if time.time() > self.expires - 300:
            tok = self.credential.get_token("https://cognitiveservices.azure.com/.default")
            self.token, self.expires = tok.token, tok.expires_on
        return f"Bearer aad#{RESOURCE_ID}#{self.token}"

    def synthesize(self, ssml: str) -> bytes:
        for attempt in range(5):
            reason = ""
            try:
                r = httpx.post(f"https://{REGION}.tts.speech.microsoft.com/cognitiveservices/v1", content=ssml.encode("utf-8"),
                               headers={"Authorization": self._auth(), "Content-Type": "application/ssml+xml",
                                        "X-Microsoft-OutputFormat": "riff-48khz-16bit-mono-pcm", "User-Agent": "tac-video"},
                               timeout=60)
                if r.status_code == 200:
                    return r.content
                if r.status_code not in (429, 500, 502, 503, 504):
                    raise RuntimeError(f"TTS HTTP {r.status_code}: {r.text[:300]}")
                reason = f"HTTP {r.status_code}"
            except httpx.TransportError as e:
                reason = type(e).__name__
            print(f"  TTS retry {attempt + 1}/5 ({reason})", flush=True)
            time.sleep(2 + 3 * attempt)
        raise RuntimeError("TTS failed after retries")

    def transcribe(self, wav_bytes: bytes) -> str:
        for attempt in range(4):
            try:
                r = httpx.post(f"https://{REGION}.stt.speech.microsoft.com/speech/recognition/conversation/cognitiveservices/v1"
                               "?language=en-US&format=simple", content=wav_bytes,
                               headers={"Authorization": self._auth(),
                                        "Content-Type": f"audio/wav; codecs=audio/pcm; samplerate={RATE}"}, timeout=60)
                if r.status_code == 200:
                    return r.json().get("DisplayText", "")
            except httpx.TransportError:
                pass
            time.sleep(2 + 3 * attempt)
        return ""


LEXICON: list[tuple[str, str]] = []
# Written and spoken forms that the speech-to-text check treats as the same words.
CANON = [("a2a", "a two a"), ("a 2 a", "a two a"), ("mcp", "m c p"), ("gpt 5 4", "g p t five point four"),
         ("gpt 5 point 4", "g p t five point four"), ("decision 1", "decision one"), ("b2b", "b two b"),
         ("693", "six hundred and ninety three"), ("6", "six"), ("7", "seven"), ("31", "thirty one"), ("15", "fifteen"),
         ("2000", "two thousand"), ("2 000", "two thousand"), ("u s", "us"), ("redeyes", "red eyes")]


def ssml_for(voice: str, text: str) -> str:
    """Spoken text → SSML. ' || ' and ' | ' in the script become 600 ms and 300 ms pauses; the lexicon fixes pronunciations."""
    for written, spoken in LEXICON:
        text = text.replace(written, spoken)
    parts = re.split(r"\s*(\|\|?)\s*", text)
    body = "".join(escape(p) if p not in ("|", "||") else f"<break time='{600 if p == '||' else 300}ms'/>" for p in parts)
    return ("<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' xml:lang='en-US'>"
            f"<voice name='{voice}'>{body}</voice></speak>")


def read_pcm(data: bytes) -> np.ndarray:
    tmp = Path(os.environ.get("TEMP", ".")) / f"tac-tts-{os.getpid()}.wav"
    tmp.write_bytes(data)
    with wave.open(str(tmp)) as w:
        assert w.getframerate() == RATE and w.getnchannels() == 1 and w.getsampwidth() == 2
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    tmp.unlink(missing_ok=True)
    return pcm


def trim(pcm: np.ndarray, threshold_db: float = -45.0, margin_s: float = 0.04) -> np.ndarray:
    """Removes leading and trailing silence so pauses between beats are controlled by the script, not the voice."""
    level = 32768 * 10 ** (threshold_db / 20)
    loud = np.flatnonzero(np.abs(pcm.astype(np.int32)) > level)
    if loud.size == 0:
        return pcm
    margin = int(margin_s * RATE)
    return pcm[max(0, loud[0] - margin): min(len(pcm), loud[-1] + margin)]


def write_wav(path: Path, pcm: np.ndarray) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.astype(np.int16).tobytes())


def words(text: str) -> list[str]:
    t = " " + " ".join(re.findall(r"[a-z0-9]+", text.lower().replace("’", "'").replace("-", " "))) + " "
    for written, spoken in CANON:
        t = t.replace(f" {written} ", f" {spoken} ")
    return t.split()


NUMBER_WORDS = {"0": "zero", "1": "one", "2": "two", "4": "four", "5": "five", "10": "ten", "12": "twelve", "4000": "four thousand"}


def similarity(expected: str, heard: str) -> float:
    expected = expected.replace("|", " ")
    for written, spoken in LEXICON:
        expected = expected.replace(written, spoken)
    norm = lambda t: " ".join(NUMBER_WORDS.get(w, w) for w in words(t))
    return difflib.SequenceMatcher(None, norm(expected).split(), norm(heard).split()).ratio()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("work")
    parser.add_argument("--script", default=str(HERE / "script.json"))
    parser.add_argument("--voice")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--no-stt", action="store_true")
    args = parser.parse_args()

    script = json.loads(Path(args.script).read_text(encoding="utf-8"))
    voice = args.voice or script["voice"]
    work = Path(args.work)
    audio_dir = work / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    cache_path = work / "narration_cache.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() and not args.force else {}
    if not RESOURCE_ID or not TENANT:
        raise SystemExit("Set SPEECH_RESOURCE_ID and AZURE_TENANT_ID (see the docstring).")
    speech = Speech()

    out = {"voice": voice, "rate": RATE, "scenes": []}
    low = []
    for scene in script["scenes"]:
        t = float(scene.get("lead", 0.0))
        beats = []
        for beat in scene["beats"]:
            spoken = beat.get("say", beat["text"])
            ssml = beat.get("ssml") or ssml_for(voice, spoken)
            key = hashlib.sha256(ssml.encode("utf-8")).hexdigest()[:16]
            wav_path = audio_dir / f"{beat['id']}.wav"
            entry = cache.get(beat["id"])
            if not entry or entry["key"] != key or not wav_path.exists():
                pcm = trim(read_pcm(speech.synthesize(ssml)))
                write_wav(wav_path, pcm)
                heard = "" if args.no_stt else speech.transcribe(wav_path.read_bytes())
                entry = {"key": key, "duration": round(len(pcm) / RATE, 3), "heard": heard,
                         "similarity": round(similarity(spoken, heard), 3) if heard else None}
                cache[beat["id"]] = entry
                cache_path.write_text(json.dumps(cache, indent=2, ensure_ascii=False), encoding="utf-8")
                print(f"{beat['id']:8} {entry['duration']:6.2f}s  stt={entry['similarity']}  {heard[:90]}", flush=True)
            if entry["similarity"] is not None and entry["similarity"] < 0.85:
                low.append((beat["id"], entry["similarity"], spoken, entry["heard"]))
            pre = float(beat.get("pre", 0.0))
            start = t + pre
            end = start + entry["duration"]
            pause = float(beat.get("pause", DEFAULT_PAUSE))
            beats.append({"id": beat["id"], "text": beat["text"], "caption": beat.get("caption", beat["text"]), "start": round(start, 3), "end": round(end, 3),
                          "duration": entry["duration"], "audio": str(wav_path)})
            t = end + pause
        tail = float(scene.get("tail", script.get("scene_gap", 0.6)))
        duration = round(beats[-1]["end"] + tail, 3)
        out["scenes"].append({"id": scene["id"], "kind": scene["kind"], "page": scene.get("page"), "duration": duration,
                              "beats": beats})
    total = sum(s["duration"] for s in out["scenes"])
    out["total"] = round(total, 2)
    (work / "narration.json").write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    for s in out["scenes"]:
        print(f"scene {s['id']:8} {s['duration']:6.1f}s  ({len(s['beats'])} beats)")
    print(f"total {total / 60:.2f} min · voice {voice}")
    for beat_id, sim, spoken, heard in low:
        print(f"CHECK {beat_id} similarity {sim}\n  said: {spoken}\n  heard: {heard}")


if __name__ == "__main__":
    main()
