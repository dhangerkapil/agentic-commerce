"""Composes the final video from rendered scene frames, the live demo recording and the narration.

Usage:  python compose.py <work-dir> <out-dir> [--captioned] [--sheets]
        python compose.py <work-dir> <out-dir> --only hook,cold,gate,close --suffix=-teaser --captioned   (a short cut)
        python compose.py <work-dir> <out-dir> --captioned-only      (re-burns only the captioned copy)
The full film plays the scenes in script.json's "film" list, in that order; a short cut plays --only, in its order.
Writes: <out>/Trusted-Agentic-Commerce-on-Microsoft-Foundry.mp4 (1080p H.264 + AAC, -16 LUFS), .srt and .vtt captions, thumbnail.jpg,
        -chapters.txt, SCRIPT.md and video_meta.json;
        --captioned adds a version with burned-in captions; --sheets writes contact sheets to <work>/review/.
"""

import argparse
import json
import re
import subprocess
import wave
from pathlib import Path

import imageio_ffmpeg
import numpy as np

FPS = 30
RATE = 48000
FF = imageio_ffmpeg.get_ffmpeg_exe()
NAME = "Trusted-Agentic-Commerce-on-Microsoft-Foundry"
# Explicit BT.709 / TV-range tags, in the H.264 headers and the MP4 container, so players don't have to guess.
BT709 = ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv"]
BT709_VUI = "h264_metadata=colour_primaries=1:transfer_characteristics=1:matrix_coefficients=1:video_full_range_flag=0"
# Burned-in captions go in a band below a slightly smaller picture, so they never cover on-screen text or callouts:
# picture 1632x918 (85%, framed by a 2 px line) 14 px from the top, leaving a 148 px caption band.
CAP_PIC_W, CAP_PIC_H, CAP_TOP = 1632, 918, 14
CAP_BG, CAP_LINE = "0x15203A", "0x4A7BA8"


def run(args: list[str]) -> None:
    proc = subprocess.run([FF, "-hide_banner", "-loglevel", "error", "-y", *args], capture_output=True, text=True)
    if proc.returncode:
        raise RuntimeError(proc.stderr[-2000:])


def scene_args(work: Path, scene: dict) -> tuple[list[str], Path, int]:
    frames = round(scene["duration"] * FPS)
    src = work / "frames" / scene["id"] / "list.ffconcat"
    out = work / "clips" / f"{scene['id']}.mp4"
    args = ["-f", "concat", "-safe", "0", "-i", str(src), "-vf",
            "fps=30,scale=1920:1080:flags=lanczos:in_range=pc:out_range=tv:out_color_matrix=bt709,"
            "tpad=stop_mode=clone:stop_duration=2,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv,"
            "format=yuv420p",
            "-frames:v", str(frames), "-c:v", "libx264", "-preset", "slow", "-crf", "17", "-tune", "animation", "-r", "30",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv", str(out)]
    return args, out, frames


def encode_scene(work: Path, scene: dict) -> tuple[Path, int, bool]:
    """Encodes one scene; reuses the previous clip when its frames and encode settings are unchanged."""
    args, out, frames = scene_args(work, scene)
    out.parent.mkdir(parents=True, exist_ok=True)
    stamp = out.with_suffix(".json")
    key = {"src": (work / "frames" / scene["id"] / "list.ffconcat").stat().st_mtime_ns, "args": args}
    if out.exists() and stamp.exists() and json.loads(stamp.read_text(encoding="utf-8")) == key:
        return out, frames, True
    run(args)
    stamp.write_text(json.dumps(key), encoding="utf-8")
    return out, frames, False


def burn_captions(mp4: Path, srt: Path, dst: Path) -> None:
    """Captioned copy for silent autoplay: the picture is framed above a caption band (see CAP_*)."""
    # libass sizes SRT captions on a 384x288 canvas: FontSize 12.6 ≈ 47 px and MarginV 5 ≈ 19 px at 1080p.
    style = "FontName=Segoe UI Semibold,FontSize=12.6,PrimaryColour=&H00FFFFFF,BorderStyle=1,Outline=0,Shadow=0,MarginV=5,Alignment=2"
    sub = str(srt).replace("\\", "/").replace(":", "\\:")
    graph = (f"[0:v]scale={CAP_PIC_W - 4}:{CAP_PIC_H - 4}:flags=lanczos,pad={CAP_PIC_W}:{CAP_PIC_H}:2:2:color={CAP_LINE}[pic];"
             f"color=c={CAP_BG}:s=1920x1080:r={FPS},format=yuv420p[bg];"
             f"[bg][pic]overlay=x=(W-w)/2:y={CAP_TOP}:shortest=1,subtitles='{sub}':force_style='{style}',"
             "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv,format=yuv420p[v]")
    run(["-i", str(mp4), "-filter_complex", graph, "-map", "[v]", "-map", "0:a", "-c:v", "libx264", "-preset", "slow",
         "-crf", "18", *BT709, "-c:a", "copy", "-movflags", "+faststart", str(dst)])


def read_wav(path: str) -> np.ndarray:
    with wave.open(path) as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768


def write_wav(path: Path, x: np.ndarray) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype(np.int16).tobytes())


def ts(t: float, sep: str = ",") -> str:
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d}{sep}{ms % 1000:03d}"


def caption_chunks(text: str, limit: int = 84) -> list[str]:
    """Splits narration into caption cues of at most two ~42-character lines: at sentences first, then at the clause
    boundary (comma or dash) nearest the middle, then at the space nearest the middle — never leaving an orphan fragment."""
    def split(piece: str) -> list[str]:
        if len(piece) <= limit:
            return [piece]
        mid = len(piece) / 2
        cuts = [m.end() for m in re.finditer(r",\s|\s—\s|;\s", piece)]
        cuts = [c for c in cuts if 0.25 * len(piece) < c < 0.75 * len(piece)] or [m.start() for m in re.finditer(" ", piece)]
        cut = min(cuts, key=lambda c: abs(c - mid))
        return split(piece[:cut].strip()) + split(piece[cut:].strip())

    sentences = [s.strip() for s in re.split(r"(?<=[.?!:])\s+|(?<=[.?!][\"”])\s+", text) if s.strip()]
    # "U.S." and "U.K." end in a full stop but don't end a sentence: keep them with the words that follow.
    for i in range(len(sentences) - 2, -1, -1):
        if re.search(r"\b(U\.S|U\.K)\.$", sentences[i]):
            sentences[i:i + 2] = [f"{sentences[i]} {sentences[i + 1]}"]
    pieces = [p for s in sentences for p in split(s)]
    chunks: list[str] = []
    for p in pieces:
        if chunks and len(chunks[-1]) + 1 + len(p) <= limit and len(p) < 30:
            chunks[-1] = f"{chunks[-1]} {p}"
        else:
            chunks.append(p)
    return chunks


def wrap2(text: str, width: int = 42) -> str:
    if len(text) <= width:
        return text
    mid = len(text) // 2
    left, right = text.rfind(" ", 0, mid + 1), text.find(" ", mid)
    cut = left if right < 0 or (left >= 0 and mid - left <= right - mid) else right
    return text[:cut] + "\n" + text[cut + 1:]


SCENE_TITLES = {"cold": "Live: one request, one approved order", "title": "Trusted agentic commerce on Microsoft Foundry", "hook": "The shift: agents are a new front door to commerce",
                "questions": "The four questions every agent purchase raises", "intro": "Two concierges on Microsoft Foundry",
                "shop": "Live: Shopping, from one sentence to a confirmed order", "trust": "Live: try to trick the agent", "gate": "Enforced by the server, and tested",
                "travel": "Live: Travel, a whole trip behind the same gate", "decision": "Microsoft-Decision-1: numbers the server enforces",
                "arch": "How it's built: the architecture", "money": "One payment attempt, with explicit recovery",
                "proof": "Tested as if it handled real money, and plain about status", "fit": "Where it fits, and how to start",
                "close": "Close and call to action"}


def write_script_md(out: Path, narration: dict, offsets: list[float], total: float) -> None:
    """Narration script and shot list with timestamps, for presenters who want to re-record the voice-over."""
    script = json.loads((Path(__file__).resolve().parent / "script.json").read_text(encoding="utf-8"))
    visuals = {b["id"]: b.get("visual", "") for s in script["scenes"] for b in s["beats"]}
    mmss = lambda t: f"{int(t // 60)}:{t % 60:04.1f}"
    lines = [f"# Trusted agentic commerce on Microsoft Foundry — video script and shot list ({mmss(total)})", "",
             "Generated by `src/compose.py` from `src/script.json` and the narration timing. Narration: Azure AI Speech neural "
             f"voice `{narration['voice']}`. The live chapters are real runs of the deployed agents; the catalogue, prices, "
             "orders, bookings and money are simulated.", ""]
    for scene, offset in zip(narration["scenes"], offsets):
        lines += [f"## {mmss(offset)} · {SCENE_TITLES.get(scene['id'], scene['id'])}", "", "| Time | Narration | On screen |", "|---|---|---|"]
        for b in scene["beats"]:
            text = b["text"].replace("|", "\\|")
            vis = visuals.get(b["id"], "").replace("|", "\\|")
            lines.append(f"| {mmss(offset + b['start'])} | {text} | {vis} |")
        lines.append("")
    (out / "SCRIPT.md").write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("work")
    parser.add_argument("out")
    parser.add_argument("--captioned", action="store_true")
    parser.add_argument("--captioned-only", action="store_true", help="re-burn only the captioned copy from the existing master and .srt")
    parser.add_argument("--sheets", action="store_true")
    parser.add_argument("--only", help="comma-separated scene ids for a short cut, in play order, e.g. hook,cold,gate,close")
    parser.add_argument("--suffix", default="", help="file-name suffix for a short cut, e.g. -teaser")
    args = parser.parse_args()
    work, out = Path(args.work), Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    if args.captioned_only:
        burn_captions(out / f"{NAME}.mp4", out / f"{NAME}.srt", out / f"{NAME}-captioned.mp4")
        print(f"wrote {out / f'{NAME}-captioned.mp4'}")
        return
    narration = json.loads((work / "narration.json").read_text(encoding="utf-8"))
    name = NAME + args.suffix
    # The full film plays script.json's "film" list, in that order; a short cut plays --only, in its order. Scenes in
    # narration.json that neither names, such as the cold open the teaser uses, are left out.
    film = json.loads((Path(__file__).resolve().parent / "script.json").read_text(encoding="utf-8")).get("film")
    keep = args.only.split(",") if args.only else film
    if keep:
        narration["scenes"] = [s for i in keep for s in narration["scenes"] if s["id"] == i]
        if len(narration["scenes"]) != len(keep):
            raise SystemExit(f"a scene to play isn't in narration.json: {keep}")

    clips, offsets, total_frames = [], [], 0
    for scene in narration["scenes"]:
        clip, frames, cached = encode_scene(work, scene)
        clips.append(clip)
        offsets.append(total_frames / FPS)
        total_frames += frames
        print(f"{scene['id']:8} {frames / FPS:7.2f}s  starts {offsets[-1]:7.2f}s{'  (unchanged, reused)' if cached else ''}", flush=True)
    total = total_frames / FPS

    concat = work / "clips" / f"list{args.suffix}.txt"
    concat.write_text("".join(f"file '{c.name}'\n" for c in clips), encoding="utf-8")
    video = work / "clips" / f"video{args.suffix}.mp4"
    run(["-f", "concat", "-safe", "0", "-i", str(concat), "-c", "copy", str(video)])

    mix = np.zeros(int(round(total * RATE)) + RATE, dtype=np.float32)
    cues = []
    for scene, offset in zip(narration["scenes"], offsets):
        for beat in scene["beats"]:
            pcm = read_wav(beat["audio"])
            i = int(round((offset + beat["start"]) * RATE))
            mix[i:i + len(pcm)] += pcm
            chunks = caption_chunks(beat.get("caption") or beat["text"])
            span = beat["end"] - beat["start"]
            weight = sum(len(c) for c in chunks)
            t = offset + beat["start"]
            for c in chunks:
                d = span * len(c) / weight
                cues.append((t, t + d, wrap2(c)))
                t += d
    mix = mix[: int(round(total * RATE))]
    raw = work / f"narration_mix{args.suffix}.wav"
    write_wav(raw, mix)
    norm = work / f"narration_norm{args.suffix}.wav"
    run(["-i", str(raw), "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-ar", str(RATE), "-ac", "2", str(norm)])

    mp4 = out / f"{name}.mp4"
    run(["-i", str(video), "-i", str(norm), "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-bsf:v", BT709_VUI, *BT709,
         "-c:a", "aac", "-b:a", "192k", "-t", f"{total:.3f}", "-movflags", "+faststart",
         "-metadata", "title=Trusted agentic commerce on Microsoft Foundry",
         "-metadata", "comment=Field-built reference solution. Simulated catalogue and money. Narration: Azure AI Speech neural voice.", str(mp4)])

    srt = out / f"{name}.srt"
    srt.write_text("".join(f"{n}\n{ts(a)} --> {ts(b)}\n{text}\n\n" for n, (a, b, text) in enumerate(cues, 1)), encoding="utf-8")
    vtt = out / f"{name}.vtt"
    vtt.write_text("WEBVTT\n\n" + "".join(f"{ts(a, '.')} --> {ts(b, '.')}\n{text}\n\n" for a, b, text in cues), encoding="utf-8")

    if args.captioned:
        burn_captions(mp4, srt, out / f"{name}-captioned.mp4")
    if args.only:
        # A short cut is the films and captions only: the thumbnail, chapters, script and metadata belong to the full film.
        print(f"wrote {mp4} ({total / 60:.2f} min, {mp4.stat().st_size / 1e6:.1f} MB), {len(cues)} captions")
        return

    title = next(s for s, o in zip(narration["scenes"], offsets) if s["id"] == "title")
    t_thumb = offsets[narration["scenes"].index(title)] + title["duration"] - 1.0
    run(["-ss", f"{t_thumb:.2f}", "-i", str(mp4), "-frames:v", "1", "-vf", "scale=1280:720", "-q:v", "2", str(out / "thumbnail.jpg")])

    if args.sheets:
        review = work / "review"
        review.mkdir(exist_ok=True)
        for old in review.glob("sheet-*.jpg"):
            old.unlink()
        font = "C\\:/Windows/Fonts/segoeui.ttf"
        run(["-i", str(mp4), "-vf", f"fps=1/3,scale=480:270,drawtext=fontfile='{font}':text='%{{pts\\:hms}}':x=8:y=8:fontsize=20:"
             "fontcolor=white:box=1:boxcolor=black@0.6:boxborderw=4,tile=4x4:padding=6:color=white", "-q:v", "3",
             str(review / "sheet-%02d.jpg")])

    meta = {"duration_s": round(total, 2), "scenes": [{"id": s["id"], "start_s": round(o, 2), "duration_s": round(s["duration"], 2)}
                                                       for s, o in zip(narration["scenes"], offsets)], "captions": len(cues)}
    (out / "video_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    # Chapter markers (YouTube and Stream format: the first at 0:00), one per scene.
    chapters = [f"{int(o // 60)}:{int(o % 60):02d} {SCENE_TITLES.get(s['id'], s['id'])}" for s, o in zip(narration["scenes"], offsets)]
    (out / f"{NAME}-chapters.txt").write_text("\n".join(chapters) + "\n", encoding="utf-8")
    write_script_md(out, narration, offsets, total)
    print(f"wrote {mp4} ({total / 60:.2f} min, {mp4.stat().st_size / 1e6:.1f} MB), {len(cues)} captions")


if __name__ == "__main__":
    main()
