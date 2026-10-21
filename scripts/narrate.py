#!/usr/bin/env python
"""Neural narration for the demo videos, via the Speech endpoint on the shared account.

## Why there is no new Azure resource here

The account already referenced by the root `.env` is `kind: AIServices`, which bundles
Speech alongside the model deployments. The brief for this project is to provision a new
resource only when an existing one cannot meet the requirement, and this one answers on
`https://<region>.tts.speech.microsoft.com`. So narration adds a data-plane call and
nothing else: no new account, no new deployment, no new secret.

## Why there is no key

Auth is Microsoft Entra via `DefaultAzureCredential`. The Speech REST API wants a
composite bearer token of the form `aad#<armResourceId>#<entraAccessToken>` -- the
`aad#` prefix and the `#` separator are both load-bearing, and the resource id is the
full ARM path, not the account name. See
https://learn.microsoft.com/azure/ai-services/speech-service/rest-text-to-speech#authentication

Nothing in this file names a resource. The account is derived from the first label of
the Foundry endpoint host, the same trick `provision_cosmos.sh` uses for Cosmos, so the
file is safe to publish and cannot drift from the environment it runs against.

## Why the cache is content-addressed

Rendering a video is iterative -- a caption moves, a beat is reordered, the encoder
settings change -- and none of that should re-synthesize audio that did not change. The
key is a hash of (text, voice, output format), so editing one line of narration
re-synthesizes exactly one line. A full build after a caption-only edit costs nothing.

The cache lives under TEMP rather than in the repository: it is a few megabytes of
regenerable WAV, and regenerating it costs a fraction of a cent.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
import wave
from pathlib import Path
from xml.sax.saxutils import escape

import requests
from azure.identity import DefaultAzureCredential

#: 48 kHz mono PCM. Chosen over mp3 because every beat is concatenated with generated
#: silence to lock audio to frame boundaries, and doing that on compressed audio means
#: decoding it first. `wave` in the standard library reads and writes this directly.
OUTPUT_FORMAT = "riff-48khz-16bit-mono-pcm"
SAMPLE_RATE = 48000
SAMPLE_WIDTH = 2
CHANNELS = 1

#: The most natural voice generation Microsoft currently ships. The fallbacks are in
#: descending order of naturalness; `_pick_voice` takes the first one the region offers
#: rather than assuming, because voice availability is regional and changes.
VOICE_PREFERENCE = [
    "en-US-Andrew:DragonHDLatestNeural",
    "en-US-Ava:DragonHDLatestNeural",
    "en-US-AndrewMultilingualNeural",
    "en-US-AvaMultilingualNeural",
    "en-US-GuyNeural",
]

CACHE = Path(os.environ.get("TEMP", "/tmp")) / "ac-narration-cache"


def _required(name: str) -> str:
    """The value of ``name``, or an exit that says which variable is missing.

    There is no silent-narration mode to fall back to: beat timing is the length of the
    synthesized clip, so a build without Speech has no durations to render with. The
    only useful thing to do on missing configuration is stop before any frame is drawn
    and name what is absent.
    """
    value = os.environ.get(name, "")
    if not value:
        raise SystemExit(f"set {name}, or source the root .env")
    return value


def _account_and_region() -> tuple[str, str]:
    """Derive the Speech account and region from the environment, naming neither."""
    endpoint = os.environ.get("FOUNDRY_PROJECT_ENDPOINT") or os.environ.get(
        "AZURE_AI_PROJECT_ENDPOINT", ""
    )
    account = os.environ.get("SPEECH_ACCOUNT", "")
    if not account:
        if not endpoint:
            raise SystemExit(
                "set SPEECH_ACCOUNT, or source the root .env so FOUNDRY_PROJECT_ENDPOINT is set"
            )
        host = endpoint.split("://", 1)[-1].split("/", 1)[0]
        account = host.split(".", 1)[0]
    region = os.environ.get("SPEECH_REGION") or os.environ.get("AZURE_LOCATION", "")
    if not region:
        raise SystemExit("set SPEECH_REGION or AZURE_LOCATION")
    return account, region


class Narrator:
    """Synthesizes narration, caching by content hash.

    One instance per build. The Entra token is fetched once and reused; it outlives a
    render comfortably, and `_post` retries once on a 401 so a long build that straddles
    an expiry recovers instead of failing at beat nineteen.
    """

    def __init__(self, voice: str | None = None) -> None:
        self.account, self.region = _account_and_region()
        # Named the same way the two above are. These were `os.environ[...]`, which
        # ends a video build on a KeyError traceback naming a variable the caller has
        # to go and look up -- for the same class of mistake the line before it
        # explains in a sentence. All four missing-configuration paths now read alike.
        self.subscription = _required("AZURE_SUBSCRIPTION_ID")
        self.resource_group = _required("AZURE_RESOURCE_GROUP")
        self._cred = DefaultAzureCredential()
        self._auth = self._bearer()
        self.voice = voice or self._pick_voice()
        self.synthesized_chars = 0
        self.cache_hits = 0
        CACHE.mkdir(parents=True, exist_ok=True)

    # -- auth ------------------------------------------------------------------

    @property
    def _resource_id(self) -> str:
        return (
            f"/subscriptions/{self.subscription}/resourceGroups/{self.resource_group}"
            f"/providers/Microsoft.CognitiveServices/accounts/{self.account}"
        )

    def _bearer(self) -> str:
        token = self._cred.get_token("https://cognitiveservices.azure.com/.default").token
        return f"aad#{self._resource_id}#{token}"

    def _post(self, url: str, **kw) -> requests.Response:
        headers = dict(kw.pop("headers", {}))
        headers["Authorization"] = f"Bearer {self._auth}"
        r = requests.post(url, headers=headers, **kw)
        if r.status_code == 401:
            self._auth = self._bearer()
            headers["Authorization"] = f"Bearer {self._auth}"
            r = requests.post(url, headers=headers, **kw)
        return r

    # -- voice selection -------------------------------------------------------

    def _pick_voice(self) -> str:
        r = requests.get(
            f"https://{self.region}.tts.speech.microsoft.com/cognitiveservices/voices/list",
            headers={"Authorization": f"Bearer {self._auth}"},
            timeout=60,
        )
        r.raise_for_status()
        offered = {v["ShortName"] for v in r.json()}
        for candidate in VOICE_PREFERENCE:
            if candidate in offered:
                return candidate
        raise SystemExit(f"none of {VOICE_PREFERENCE} is available in {self.region}")

    # -- synthesis -------------------------------------------------------------

    def ssml(self, text: str) -> str:
        """Wrap narration in SSML.

        `[[500]]` in the narration becomes a half-second break. Pauses are written into
        the script rather than tuned in the encoder because the pause belongs to the
        sentence -- it survives a re-render and it is reviewable as text.

        DragonHD voices ignore `prosody`, so pacing is controlled by punctuation and by
        these breaks, which they do honour.
        """
        parts: list[str] = []
        for chunk in re.split(r"\[\[(\d+)\]\]", text.strip()):
            if chunk.isdigit():
                parts.append(f'<break time="{chunk}ms"/>')
            elif chunk.strip():
                parts.append(escape(chunk.strip()))
        body = " ".join(parts)
        return (
            '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" '
            f'xml:lang="en-US"><voice name="{self.voice}">{body}</voice></speak>'
        )

    def say(self, text: str) -> Path:
        """Return a WAV of ``text``, synthesizing it only if it is not already cached."""
        ssml = self.ssml(text)
        key = hashlib.sha256(
            f"{self.voice}|{OUTPUT_FORMAT}|{ssml}".encode("utf-8")
        ).hexdigest()[:24]
        path = CACHE / f"{key}.wav"
        if path.exists() and path.stat().st_size > 1024:
            self.cache_hits += 1
            return path

        r = self._post(
            f"https://{self.region}.tts.speech.microsoft.com/cognitiveservices/v1",
            headers={
                "Content-Type": "application/ssml+xml",
                "X-Microsoft-OutputFormat": OUTPUT_FORMAT,
                "User-Agent": "agentic-commerce-narration",
            },
            data=ssml.encode("utf-8"),
            timeout=180,
        )
        if r.status_code != 200:
            raise SystemExit(f"synthesis failed {r.status_code}: {r.text[:400]}")
        path.write_bytes(r.content)
        self.synthesized_chars += len(re.sub(r"\[\[\d+\]\]", "", text))
        return path


# -- WAV helpers ---------------------------------------------------------------
#
# All of this is the standard library. `pydub`, `soundfile` and `scipy` are not
# installed and none of them is needed: every clip comes back in one known format, so
# concatenation is byte concatenation and silence is zeroes.


def read_pcm(path: Path) -> bytes:
    with wave.open(str(path), "rb") as w:
        if (w.getframerate(), w.getsampwidth(), w.getnchannels()) != (
            SAMPLE_RATE,
            SAMPLE_WIDTH,
            CHANNELS,
        ):
            raise SystemExit(
                f"{path.name}: unexpected format "
                f"{w.getframerate()}/{w.getsampwidth()}/{w.getnchannels()}"
            )
        return w.readframes(w.getnframes())


def duration(path: Path) -> float:
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / w.getframerate()


def silence(seconds: float) -> bytes:
    return b"\x00" * (int(round(seconds * SAMPLE_RATE)) * SAMPLE_WIDTH * CHANNELS)


def write_wav(path: Path, pcm: bytes) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(CHANNELS)
        w.setsampwidth(SAMPLE_WIDTH)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm)


def main() -> int:
    """`python scripts/narrate.py "some text"` -- a one-shot check that speech works."""
    text = " ".join(sys.argv[1:]) or "Two agents, one platform. Every step measured."
    n = Narrator()
    print(f"account : {n.account} (derived, not hardcoded)")
    print(f"region  : {n.region}")
    print(f"voice   : {n.voice}")
    path = n.say(text)
    print(f"wav     : {path}  {path.stat().st_size:,} bytes  {duration(path):.2f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
