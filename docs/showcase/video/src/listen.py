"""Listens to the composed video: cuts the final MP4's audio at each narration beat, transcribes it with Azure AI Speech,
and writes a timestamped transcript of what a viewer hears, flagging beats that differ from the script.
Usage: python listen.py <work-dir> <video-dir>   (env as for narrate.py)"""
import io
import json
import subprocess
import sys
import wave
from pathlib import Path

import imageio_ffmpeg
import numpy as np

SRC = Path(__file__).resolve().parent
sys.path.insert(0, str(SRC))
from narrate import RATE, Speech, similarity  # noqa: E402

work, out = Path(sys.argv[1]), Path(sys.argv[2])
narration = json.loads((work / "narration.json").read_text(encoding="utf-8"))
meta = json.loads((out / "video_meta.json").read_text(encoding="utf-8"))
offsets = {s["id"]: s["start_s"] for s in meta["scenes"]}
mp4 = next(p for p in sorted(out.glob("*.mp4")) if "captioned" not in p.name and "teaser" not in p.name)
raw = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-i", str(mp4), "-vn", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"],
                     capture_output=True, check=True).stdout
pcm = np.frombuffer(raw, dtype=np.int16)


def wav_bytes(x: np.ndarray) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(x.tobytes())
    return buf.getvalue()


speech = Speech()
lines = ["# What a viewer hears", "", f"Transcribed from `{mp4.name}` ({meta['duration_s']:.1f} s), one clip per narration beat.", ""]
flags = []
by_id = {s["id"]: s for s in narration["scenes"]}
# The film's own scenes, in play order; narration.json also holds scenes only a short cut plays, such as the cold open.
for scene in (by_id[sid] for sid in offsets):
    base = offsets[scene["id"]]
    lines += [f"## {scene['id']} (starts {int(base // 60)}:{base % 60:04.1f})", ""]
    for b in scene["beats"]:
        t0, t1 = base + b["start"] - 0.15, base + b["end"] + 0.25
        clip = pcm[max(0, int(t0 * RATE)): int(t1 * RATE)]
        heard = speech.transcribe(wav_bytes(clip))
        sim = similarity(b["text"], heard) if heard else 0.0
        mark = "" if sim >= 0.85 else "  ⚠"
        if mark:
            flags.append((b["id"], sim, b["text"], heard))
        stamp = f"{int((base + b['start']) // 60)}:{(base + b['start']) % 60:04.1f}"
        lines.append(f"- **{stamp}** {heard}{mark}")
        print(f"{b['id']:6} {stamp:>7} sim={sim:.2f}{mark}  {heard[:100]}", flush=True)
    lines.append("")
(work / "review").mkdir(exist_ok=True)
(work / "review" / "heard.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
print(f"\n{len(flags)} beat(s) below 0.85:")
for bid, sim, said, heard in flags:
    print(f"  {bid} {sim:.2f}\n    script: {said}\n    heard:  {heard}")
