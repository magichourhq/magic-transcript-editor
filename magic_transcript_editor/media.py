"""Local FFmpeg operations and independently editable Shotcut interchange."""

from __future__ import annotations

from contextlib import suppress
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

from .domain import ProjectError, frame_rate, keep_ranges, utcnow, view_project


class Cancelled(ProjectError):
    pass


RENDER_VERSION = "source-clock-cfr-v3"


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def run_command(command, log_path=None, cancel=None, progress=None, expected_seconds=None, timeout=14400):
    """Only terminate the process group created by this invocation."""
    log_path = Path(log_path) if log_path else None
    if log_path:
        log_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryFile() as log:
        invocation = [sys.executable, str(Path(__file__).with_name("child_process.py")), str(os.getpid()), *[str(c) for c in command]]
        process = subprocess.Popen(invocation, stdout=log, stderr=subprocess.STDOUT,
                                   stdin=subprocess.DEVNULL, start_new_session=True,
                                   env={**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"})
        started = time.monotonic()
        try:
            while process.poll() is None:
                if cancel and cancel.is_set():
                    raise Cancelled("Cancelled. Your source and saved edits are intact.")
                if time.monotonic() - started > timeout:
                    raise ProjectError("Local media operation exceeded its time limit. Your project is saved.")
                if progress and expected_seconds:
                    size = os.fstat(log.fileno()).st_size
                    tail = os.pread(log.fileno(), min(size, 12000), max(0, size - 12000)).decode("utf-8", errors="replace")
                    import re
                    matches = re.findall(r"out_time_us=(\d+)", tail)
                    if matches:
                        progress(min(.99, int(matches[-1]) / 1_000_000 / expected_seconds))
                    else:
                        matches = re.findall(r"\[\d{2}:\d{2}:\d{2}[.,]\d{3}\s+-->\s+(\d{2}):(\d{2}):(\d{2})[.,](\d{3})\]", tail)
                        if matches:
                            hours, minutes, seconds, milliseconds = (int(v) for v in matches[-1])
                            position = hours * 3600 + minutes * 60 + seconds + milliseconds / 1000
                            progress(min(.99, position / expected_seconds))
                time.sleep(.15)
            log.seek(0)
            output = log.read().decode("utf-8", errors="replace")
            if log_path:
                log_path.write_text(output, encoding="utf-8")
            if process.returncode:
                raise ProjectError(f"Local media command failed ({process.returncode}): {output[-1800:]}")
            return output
        finally:
            if process.poll() is None:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    with suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                log.seek(0)
                if log_path:
                    log_path.write_bytes(log.read())


def _video_geometry(video):
    """Keep encoded dimensions and describe FFmpeg's displayed pixel geometry."""
    from fractions import Fraction

    width, height = int(video.get("width") or 0), int(video.get("height") or 0)
    try:
        sar = Fraction(str(video.get("sample_aspect_ratio", "1:1")).replace(":", "/"))
        if sar <= 0:
            sar = Fraction(1)
    except (ValueError, ZeroDivisionError):
        sar = Fraction(1)
    rotation = video.get("rotation_degrees")
    if rotation is None:
        rotation = next((item["rotation"] for item in video.get("side_data_list", [])
                         if "rotation" in item), video.get("tags", {}).get("rotate", 0))
    try:
        rotation = float(rotation)
        rotation = rotation % 360 if math.isfinite(rotation) else 0.0
    except (TypeError, ValueError):
        rotation = 0.0
    # FFmpeg autorotation transposes dimensions and pixel aspect at quarter
    # turns. Keep the encoded width/height for portable-source validation.
    transposed = any(abs(rotation - angle) < .01 for angle in (90, 270))
    display_width, display_height = (height, width) if transposed else (width, height)
    display_sar = 1 / sar if transposed else sar
    export_width = display_width + display_width % 2
    export_height = display_height + display_height % 2
    dar = Fraction(export_width, export_height) * display_sar if export_height else Fraction(1)
    ratio = lambda value: f"{value.numerator}:{value.denominator}"
    return {"sample_aspect_ratio": ratio(sar), "rotation_degrees": rotation,
            "display_width": display_width, "display_height": display_height,
            "display_sample_aspect_ratio": ratio(display_sar),
            "export_width": export_width, "export_height": export_height,
            "export_display_aspect_ratio": ratio(dar)}


def _source_geometry(metadata, source):
    """Refresh old projects from real media; allow pure synthetic MLT callers."""
    if "rotation_degrees" in metadata and "sample_aspect_ratio" in metadata:
        return _video_geometry(metadata)
    try:
        if Path(source).is_file() and Path(source).stat().st_size:
            actual = probe_media(source)
            return _video_geometry(actual)
    except (OSError, ProjectError, ValueError, subprocess.TimeoutExpired):
        pass
    return _video_geometry(metadata)


def probe_media(path):
    executable = shutil.which("ffprobe")
    if not executable:
        raise ProjectError("Install the documented system FFmpeg prerequisite, including ffprobe.")
    process = subprocess.run([executable, "-v", "error", "-protocol_whitelist", "file,pipe", "-show_format", "-show_streams",
                              "-of", "json", str(Path(path).resolve())], stdin=subprocess.DEVNULL,
                             capture_output=True, timeout=45)
    if process.returncode:
        raise ProjectError("This file could not be read as local audio/video. " + process.stderr.decode(errors="replace")[-600:])
    data = json.loads(process.stdout)
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if audio is None:
        raise ProjectError("Import a file with an audio track for transcription.")
    # Container playlists and remote references are not import formats.
    formats = set(data.get("format", {}).get("format_name", "").split(","))
    if not formats.intersection({"mov", "mp4", "matroska", "webm", "wav", "mp3", "ogg", "flac", "aac", "aiff", "m4a"}):
        raise ProjectError("Unsupported container. Use MP4, MOV, MKV, WebM, WAV, MP3, M4A, Ogg or FLAC.")
    origin = float(data.get("format", {}).get("start_time") or 0)
    if not math.isfinite(origin) or abs(origin) > .1:
        raise ProjectError("This file uses an unusual container start timestamp. Normalize its timestamps to zero in your media editor, then import the normalized copy. The original file is unchanged.")
    duration = float(data.get("format", {}).get("duration") or audio.get("duration") or 0)
    if not math.isfinite(duration) or duration <= 0:
        raise ProjectError("The file has no readable duration")
    rate = video.get("avg_frame_rate", "25/1") if video else "25/1"
    try:
        num, den = [float(x) for x in rate.split("/")]
        fps = num / den
        if not 1 <= fps <= 120:
            fps, rate = 25.0, "25/1"
    except (ValueError, ZeroDivisionError):
        fps, rate = 25.0, "25/1"
    video_end = None
    video_gap = None
    if video:
        try:
            if video.get("duration") is not None:
                video_end = float(video.get("start_time") or origin) - origin + float(video["duration"])
            else:
                # Matroska commonly carries the stream end in this tag rather
                # than stream.duration. It is an absolute container timestamp.
                tag = next((value for key, value in video.get("tags", {}).items() if key.upper() == "DURATION"), None)
                if tag:
                    hours, minutes, seconds = tag.split(":")
                    video_end = int(hours) * 3600 + int(minutes) * 60 + float(seconds) - origin
            if video_end is not None and (not math.isfinite(video_end) or video_end <= 0):
                video_end = None
        except (TypeError, ValueError):
            video_end = None
        # Packet presentation timestamps bound the actual gap between pictures,
        # including sparse screen recordings whose nominal rate still says25fps.
        # DTS order may differ for B-frames, so use sorted distinct PTS values.
        try:
            clock = subprocess.run([executable, "-v", "error", "-protocol_whitelist", "file,pipe",
                                    "-select_streams", "V:0", "-show_entries", "packet=pts_time",
                                    "-of", "csv=p=0", str(Path(path).resolve())],
                                   stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
        except subprocess.TimeoutExpired:
            clock = None
        if clock is not None and clock.returncode == 0:
            times = set()
            for line in clock.stdout.decode("utf-8", errors="replace").splitlines():
                try:
                    value = float(line.split(",")[0])
                    if math.isfinite(value):
                        times.add(value)
                except ValueError:
                    continue
            ordered = sorted(times)
            if len(ordered) > 1:
                video_gap = max(after - before for before, after in zip(ordered, ordered[1:]))
            elif ordered:
                video_gap = 0.0
    return {"name": Path(path).name, "duration": duration, "fps": fps, "fps_fraction": rate,
            "width": video.get("width", 0) if video else 0, "height": video.get("height", 0) if video else 0,
            "has_video": video is not None, "audio_sample_rate": int(audio.get("sample_rate", 48000)),
            "audio_channels": audio.get("channels", 1), "video_codec": video.get("codec_name") if video else None,
            "audio_codec": audio.get("codec_name"), "source_start_time": origin,
            "audio_start_time": float(audio.get("start_time") or origin) - origin,
            "video_start_time": float(video.get("start_time") or origin) - origin if video else None,
            "video_end_time": video_end,
            "video_max_frame_gap": video_gap,
            **(_video_geometry(video) if video else {}),
            "bytes": Path(path).stat().st_size,
            "sha256": sha256_file(path)}


def ffmpeg_base():
    executable = shutil.which("ffmpeg")
    if not executable:
        raise ProjectError("FFmpeg is not installed. See the offline installation instructions.")
    return [executable, "-hide_banner", "-nostdin", "-y", "-loglevel", "warning", "-threads", "2", "-filter_threads", "2"]


def extract_audio(source, output, cancel=None, progress=None, duration=None):
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    audio_filter = "aresample=16000:first_pts=0"
    if duration is not None:
        audio_filter += f",apad,atrim=end_sample={round(duration * 16000)}"
    command = ffmpeg_base() + ["-protocol_whitelist", "file,pipe", "-i", str(source), "-map", "0:a:0", "-vn", "-af", audio_filter,
                               "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-progress", "pipe:1", str(output)]
    run_command(command, output.with_suffix(".extract.log"), cancel, progress, duration)


def srt_time(seconds):
    milliseconds = max(0, round(float(seconds) * 1000))
    hours, rest = divmod(milliseconds, 3600000)
    minutes, rest = divmod(rest, 60000)
    secs, ms = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def write_srt(view, path):
    blocks = []
    for i, cue in enumerate(view["caption_cues"], 1):
        if cue["end"] <= cue["start"] or not cue["text"].strip():
            continue
        text = cue["text"].replace("-->", "→").replace("\r", "")
        # Empty lines would terminate a cue, so collapse only those.
        while "\n\n" in text:
            text = text.replace("\n\n", "\n")
        blocks.append(f"{len(blocks) + 1}\n{srt_time(cue['start'])} --> {srt_time(cue['end'])}\n{text.strip()}\n")
    Path(path).write_text("\n".join(blocks), encoding="utf-8")
    return Path(path)


def write_mlt(view, media_path, path):
    """A Shotcut project with individual source clips, not a flattened MP4."""
    fps = frame_rate({"media": view["media"]})
    from fractions import Fraction
    fraction = Fraction(fps).limit_denominator(1001)
    numerator, denominator = fraction.numerator, fraction.denominator
    total_frames = sum(round((r["source_end"] - r["source_start"]) * fps) for r in view["ranges"])
    if total_frames < 1:
        raise ProjectError("The edit is empty")
    geometry = _source_geometry(view["media"], media_path)
    width, height = geometry["export_width"] or 854, geometry["export_height"] or 480
    sar_num, sar_den = geometry["display_sample_aspect_ratio"].split(":")
    dar = Fraction(width, height) * Fraction(int(sar_num), int(sar_den))
    root = ET.Element("mlt", {"LC_NUMERIC": "C", "version": "7.22.0", "producer": "tractor", "root": str(Path(path).resolve().parent)})
    ET.SubElement(root, "profile", {"description": "Magic Transcript Editor", "width": str(width), "height": str(height),
                                  "frame_rate_num": str(numerator), "frame_rate_den": str(denominator), "progressive": "1",
                                  "sample_aspect_num": sar_num, "sample_aspect_den": sar_den, "display_aspect_num": str(dar.numerator),
                                  "display_aspect_den": str(dar.denominator), "colorspace": "709"})

    def prop(element, name, value):
        ET.SubElement(element, "property", {"name": name}).text = str(value)

    black = ET.SubElement(root, "producer", {"id": "black", "in": "0", "out": str(total_frames - 1)})
    prop(black, "resource", "0")
    prop(black, "mlt_service", "color")
    prop(black, "mlt_image_format", "rgba")
    prop(black, "set.test_audio", "1")
    source = ET.SubElement(root, "chain", {"id": "source", "in": "0", "out": str(max(0, round(view['media']['duration'] * fps) - 1))})
    prop(source, "resource", str(Path(media_path).resolve()))
    prop(source, "mlt_service", "avformat")
    prop(source, "seekable", "1")
    prop(source, "shotcut:producer", "1")
    if any(abs(geometry["rotation_degrees"] - angle) < .01 for angle in (90, 270)):
        # MLT 7.22's autorotation needs the encoded SAR override to report
        # the transposed frame's pixel aspect correctly, including anamorphic
        # sources. Its producer performs the quarter-turn inversion itself.
        a, b = geometry["sample_aspect_ratio"].split(":")
        prop(source, "force_aspect_ratio", int(a) / int(b))
    if geometry["display_width"] % 2 or geometry["display_height"] % 2:
        # The producer filtergraph runs before MLT autorotation. Place the
        # source padding on the edge that becomes right/bottom after rotation.
        rotation = geometry["rotation_degrees"]
        quarter = round(rotation / 90) % 4
        raw_width = geometry["display_height"] if quarter % 2 else geometry["display_width"]
        raw_height = geometry["display_width"] if quarter % 2 else geometry["display_height"]
        raw_x = raw_width % 2 if quarter in (1, 2) else 0
        raw_y = raw_height % 2 if quarter in (2, 3) else 0
        prop(source, "filtergraph", f"pad=ceil(iw/2)*2:ceil(ih/2)*2:{raw_x}:{raw_y}:black")
    main_bin = ET.SubElement(root, "playlist", {"id": "main_bin"})
    prop(main_bin, "xml_retain", "1")
    ET.SubElement(main_bin, "entry", {"producer": "source"})
    background = ET.SubElement(root, "playlist", {"id": "background"})
    ET.SubElement(background, "entry", {"producer": "black", "in": "0", "out": str(total_frames - 1)})
    playlist = ET.SubElement(root, "playlist", {"id": "playlist0"})
    prop(playlist, "shotcut:name", "V1" if view["media"].get("has_video") else "A1")
    if not view["media"].get("has_video"):
        prop(playlist, "shotcut:trackHeight", "64")
        prop(playlist, "shotcut:trackAudio", "1")
    for item in view["ranges"]:
        start = round(item["source_start"] * fps)
        frames = round((item["source_end"] - item["source_start"]) * fps)
        if frames:
            ET.SubElement(playlist, "entry", {"producer": "source", "in": str(start), "out": str(start + frames - 1)})
    tractor = ET.SubElement(root, "tractor", {"id": "tractor", "shotcut": "1", "in": "0", "out": str(total_frames - 1)})
    prop(tractor, "shotcut:name", view["title"])
    prop(tractor, "shotcut:projectAudioChannels", "2")
    ET.SubElement(tractor, "track", {"producer": "background"})
    ET.SubElement(tractor, "track", {"producer": "playlist0"})
    transition = ET.SubElement(tractor, "transition", {"in": "0", "out": str(total_frames - 1)})
    for name, value in {"a_track": "0", "b_track": "1", "mlt_service": "mix", "always_active": "1", "sum": "1"}.items():
        prop(transition, name, value)
    ET.indent(root)
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)
    return Path(path)


def render_ranges(project, source, ranges, output, work, cancel=None, progress=None, metadata=None):
    """Decode only each retained range, then join video + PCM intermediates.

    Each intermediate contains exact frame/sample counts. AAC is encoded once
    after joining so individual edit points do not add separate AAC priming.
    """
    output, work = Path(output), Path(work)
    work.mkdir(parents=True, exist_ok=True)
    fps = frame_rate(project)
    from fractions import Fraction
    normalized_rate = Fraction(fps).limit_denominator(1001)
    fraction = f"{normalized_rate.numerator}/{normalized_rate.denominator}"
    video = project["media"]["has_video"]
    video_end = project["media"].get("video_end_time")
    video_gap = project["media"].get("video_max_frame_gap")
    if video and ("video_end_time" not in project["media"] or "video_max_frame_gap" not in project["media"]):
        timing = probe_media(source)
        video_end, video_gap = timing.get("video_end_time"), timing.get("video_max_frame_gap")
    total = sum(r["source_end"] - r["source_start"] for r in ranges)
    if total <= 0:
        raise ProjectError("All media is cut. Restore a range before exporting.")
    parts = []
    completed = 0.0
    completed_frames = 0
    clip_durations = []
    try:
        for i, item in enumerate(ranges):
            if cancel and cancel.is_set():
                raise Cancelled("Export cancelled")
            start, end = item["source_start"], item["source_end"]
            frames = max(1, round((end - start) * fps))
            length = frames / fps
            # Allocate from the cumulative frame clock so a rounding fraction
            # at every short cut cannot accumulate into an audio offset.
            samples = (round(Fraction(completed_frames + frames, 1) / normalized_rate * 48000)
                       - round(Fraction(completed_frames, 1) / normalized_rate * 48000))
            part = work / f"part-{i:05d}.mov" if video else work / f"part-{i:05d}.wav"
            seek = start
            if video:
                # Retain the displayed frame before a VFR boundary instead of
                # accurate-seeking past it and filling with a future picture.
                # Actual packet gaps also cover sparse screen recordings. Keep
                # the common seek on the output frame grid, then trim both
                # streams by the same source-clock offset.
                preroll = max(1, video_gap + 1 / fps) if video_gap is not None else None
                seek = max(0, math.floor((start - (preroll or 0)) * fps + .0000001) / fps)
                if video_end is None or preroll is None:
                    # With no reliable stream end, decode from the beginning so
                    # a seek into an audio-only tail can still hold its picture.
                    seek = 0
                elif start >= video_end - 1 / fps:
                    seek = min(seek, max(0, math.floor((video_end - 1) * fps) / fps))
            skip_frames = round((start - seek) * fps)
            skip_samples = round((start - seek) * 48000)
            command = ffmpeg_base() + ["-ss", f"{seek:.9f}", "-protocol_whitelist", "file,pipe", "-i", str(source)]
            if video:
                command += ["-map", "0:V:0", "-map", "0:a:0", "-vf", f"fps={fraction}:start_time=0,tpad=stop_mode=clone:stop_duration={length + start - seek + 1 / fps:.9f},trim=start_frame={skip_frames}:end_frame={skip_frames + frames},setpts=PTS-STARTPTS,pad=ceil(iw/2)*2:ceil(ih/2)*2:0:0:black",
                            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-threads", "2",
                            "-video_track_timescale", str(normalized_rate.numerator)]
            else:
                command += ["-map", "0:a:0", "-vn"]
            command += ["-af", f"aresample=48000:first_pts=0,apad,atrim=start_sample={skip_samples}:end_sample={skip_samples + samples},asetpts=N/SR/TB",
                        "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2",
                        "-progress", "pipe:1", str(part)]
            run_command(command, work / f"part-{i:05d}.log", cancel,
                        (lambda value, prior=completed, span=length: progress((prior + span * value) / total * .85)) if progress else None,
                        length)
            parts.append(part)
            clip_durations.append(length)
            completed_frames += frames
            completed = completed_frames / fps
        listing = work / "concat.txt"
        # Generated filenames have no shell or concat metacharacters.
        listing.write_text("".join(f"file '{p.name}'\nduration {span:.12f}\n"
                                   for p, span in zip(parts, clip_durations)), encoding="utf-8")
        command = ffmpeg_base() + ["-f", "concat", "-safe", "1", "-i", str(listing)]
        if video:
            # The concat demuxer expresses clip offsets in microseconds. Snap
            # that small rescale residue back to this known CFR frame grid,
            # retaining packet order and the source's encoded pictures.
            tick = normalized_rate.denominator
            command += ["-map", "0:v:0", "-map", "0:a:0", "-c:v", "copy",
                        "-bsf:v", f"setts=pts=round(PTS/{tick})*{tick}:dts=round(DTS/{tick})*{tick}:duration={tick}",
                        "-video_track_timescale", str(normalized_rate.numerator),
                        "-af", "asetpts=N/SR/TB", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"]
        else:
            command += ["-map", "0:a:0", "-c:a", "pcm_s16le"]
        for key, value in (metadata or {}).items():
            command += ["-metadata", f"{key}={value}"]
        command += ["-t", f"{completed:.9f}", "-progress", "pipe:1", str(output)]
        run_command(command, work / "join.log", cancel,
                    (lambda value: progress(.85 + value * .15)) if progress else None, completed)
        _verify_render(output, video, round(completed * fps), completed, work, cancel)
        return {"duration": completed, "frames": round(completed * fps), "ranges": ranges}
    finally:
        # Intermediates are reproducible, task-owned and no process uses them
        # after run_command returns, including on cancellation.
        for part in parts:
            part.unlink(missing_ok=True)
        for part in work.glob("part-*.mov"):
            part.unlink(missing_ok=True)
        for part in work.glob("part-*.wav"):
            part.unlink(missing_ok=True)


def _verify_render(output, video, frames, duration, work, cancel=None):
    """Do not advertise an output whose streams are shorter than the edit."""
    executable = shutil.which("ffprobe")
    if not executable:
        raise ProjectError("FFprobe is required to verify the exported media")
    result = json.loads(run_command([executable, "-v", "error", "-protocol_whitelist", "file,pipe",
                                    "-show_entries", "stream=codec_type,nb_frames,duration:format=duration",
                                    "-of", "json", str(output)], work / "verify.log", cancel, timeout=45))
    streams = result.get("streams", [])
    audio_stream = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
    video_stream = next((stream for stream in streams if stream.get("codec_type") == "video"), None)
    if not audio_stream or (video and not video_stream):
        raise ProjectError("Export is missing an expected media stream. Your source and edits are intact.")
    if video and int(video_stream.get("nb_frames", -1)) != frames:
        raise ProjectError("Export frame count does not match the edit. Your source and edits are intact.")
    for stream in [audio_stream, *([video_stream] if video else [])]:
        if abs(float(stream.get("duration", -1)) - duration) > .002:
            raise ProjectError("Export stream duration does not match the edit. Your source and edits are intact.")


EXPORT_MANIFEST_MAX_BYTES = 1024 * 1024


def _export_publication_lock(output_dir, exclusive):
    """Serialize local publication and manifest reads, including other processes."""
    from contextlib import contextmanager
    import fcntl
    import stat

    @contextmanager
    def locked():
        path = Path(output_dir) / ".export-publication.lock"
        descriptor = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise OSError("Export publication lock is not a regular file")
            fcntl.flock(descriptor, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
            yield
        finally:
            os.close(descriptor)

    return locked()


def _fsync_export_directory(directory):
    descriptor = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _completed_manifest_files(output_dir, receipt_path, project=None):
    """Validate manifest roles and regular-file sizes without rereading all video."""
    import re
    import stat

    match = re.fullmatch(r"cut-r(0|[1-9][0-9]*)-export\.json", receipt_path.name)
    status = receipt_path.lstat()
    if (not match or not stat.S_ISREG(status.st_mode)
            or status.st_size > EXPORT_MANIFEST_MAX_BYTES):
        return set()
    with receipt_path.open("rb") as handle:
        status = os.fstat(handle.fileno())
        if not stat.S_ISREG(status.st_mode) or status.st_size > EXPORT_MANIFEST_MAX_BYTES:
            return set()
        payload = handle.read(EXPORT_MANIFEST_MAX_BYTES + 1)
    if len(payload) > EXPORT_MANIFEST_MAX_BYTES:
        return set()
    receipt = json.loads(payload)
    revision = int(match[1])
    prefix = f"cut-r{revision}"
    if (not isinstance(receipt, dict) or type(receipt.get("revision")) is not int
            or receipt["revision"] != revision or not isinstance(receipt.get("project_id"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", receipt.get("source_sha256", ""))
            or not isinstance(receipt.get("files"), list)):
        return set()
    if project is not None and (receipt["project_id"] != project["id"]
                                or receipt["source_sha256"] != project["media"]["sha256"]):
        return set()
    required = {prefix + suffix for suffix in (".wav", ".srt", ".mlt", "-markers.csv")}
    allowed = required | {prefix + ".mp4", prefix + "-attribution.txt"}
    names = set()
    for entry in receipt["files"]:
        if (not isinstance(entry, dict) or entry.get("name") not in allowed or entry["name"] in names
                or type(entry.get("bytes")) is not int or entry["bytes"] < 0
                or not isinstance(entry.get("sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])):
            return set()
        path = output_dir / entry["name"]
        status = path.lstat()
        if not stat.S_ISREG(status.st_mode) or status.st_size != entry["bytes"]:
            return set()
        names.add(entry["name"])
    if not required.issubset(names):
        return set()
    if project is not None and bool(project["media"]["has_video"]) != (prefix + ".mp4" in names):
        return set()
    return names | {receipt_path.name}


def completed_export_files(output_dir, project=None):
    """Return visible cut filenames only for complete manifests and sized files.

    Preview media and portable projects have their own atomic publication and
    are deliberately outside this batch helper. Source hashes are identifiers;
    hashes are computed during export, while this frequent listing check reads
    only small manifests and regular-file metadata.
    """
    output_dir = Path(output_dir)
    if not output_dir.is_dir():
        return set()
    names = set()
    try:
        with _export_publication_lock(output_dir, False):
            for receipt_path in output_dir.glob("cut-r*-export.json"):
                try:
                    names.update(_completed_manifest_files(output_dir, receipt_path, project))
                except (OSError, ValueError, TypeError, KeyError, RecursionError):
                    # An interrupted, malformed or now-incomplete batch is not
                    # a completed download. Other revisions remain available.
                    continue
    except OSError:
        return set()
    return names


def is_completed_export_file(output_dir, name, project=None):
    return name in completed_export_files(output_dir, project)


def open_completed_export_file(output_dir, name, project=None):
    """Validate a batch and open its immutable file snapshot under one lock.

    Release the publication lock before yielding, so a long download does not
    delay a new completed batch. Atomic replacement cannot change the already
    opened inode. The caller must use this as a context manager.
    """
    from contextlib import contextmanager
    import re
    import stat

    @contextmanager
    def opened():
        output = Path(output_dir)
        handle = None
        try:
            if not isinstance(name, str) or any(character in name for character in "/\\\x00"):
                raise FileNotFoundError("Invalid export filename")
            match = re.match(r"^(cut-r(?:0|[1-9][0-9]*))(?:[.-]|$)", name)
            if not match:
                raise FileNotFoundError("Invalid completed export filename")
            with _export_publication_lock(output, False):
                receipt_path = output / (match[1] + "-export.json")
                if name not in _completed_manifest_files(output, receipt_path, project):
                    raise FileNotFoundError("Incomplete export batch")
                path = output / name
                expected = path.lstat()
                descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                                     | getattr(os, "O_NONBLOCK", 0))
                try:
                    actual = os.fstat(descriptor)
                    if (not stat.S_ISREG(actual.st_mode)
                            or (actual.st_dev, actual.st_ino, actual.st_size)
                            != (expected.st_dev, expected.st_ino, expected.st_size)):
                        raise FileNotFoundError("Export changed while opening it")
                    handle = os.fdopen(descriptor, "rb")
                    descriptor = None
                finally:
                    if descriptor is not None:
                        os.close(descriptor)
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            if handle is not None:
                handle.close()
            raise FileNotFoundError("This export batch did not complete. Export the saved project again.") from None
        try:
            yield handle
        finally:
            handle.close()

    return opened()


def export_project(project, project_dir, output_dir, progress=None, cancel=None):
    project_dir, output_dir = Path(project_dir), Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    view = view_project(project)
    if not view["ranges"]:
        raise ProjectError("All media is cut. Restore some media before exporting.")
    source = project_dir / project["media"]["file"]
    if not source.is_file():
        raise ProjectError("Source media is missing. Reopen the portable project with its media.")
    if sha256_file(source) != project["media"]["sha256"]:
        raise ProjectError("Source media checksum changed. Restore the original source before exporting.")
    revision = project["revision"]
    prefix = f"cut-r{revision}"
    video = project["media"]["has_video"]
    attribution_path = project_dir / "ATTRIBUTION.txt"
    attribution = attribution_path.read_text(encoding="utf-8")[:32000] if attribution_path.is_file() else None
    metadata = {"title": project["title"]}
    if attribution:
        metadata["comment"] = attribution
    # A fresh invocation cannot expose a new MP4 while its other deliverables
    # are still rendering, or disturb a completed same-revision export on a
    # staging error/cancellation. Temp files are on the publication filesystem.
    with tempfile.TemporaryDirectory(prefix=f".export-{prefix}-", dir=output_dir) as staging_name:
        staging = Path(staging_name)
        output = staging / (prefix + (".mp4" if video else ".wav"))
        work = staging / ".work"
        render = render_ranges(project, source, view["ranges"], output, work, cancel, progress, metadata)
        files = [output]
        if video:
            wav = staging / (prefix + ".wav")
            samples = round(render["duration"] * 48000)
            # AAC decoders may expose padding past the MP4 edit duration.
            # The independent PCM sidecar follows the exact edited clock.
            run_command(ffmpeg_base() + ["-i", str(output), "-vn", "-af",
                        f"aresample=48000:first_pts=0,apad,atrim=end_sample={samples},asetpts=N/SR/TB",
                        "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", str(wav)],
                        work / "audio.log", cancel)
            _verify_render(wav, False, 0, samples / 48000, work, cancel)
            files.append(wav)
        srt = write_srt(view, staging / (prefix + ".srt"))
        mlt = write_mlt(view, source, staging / (prefix + ".mlt"))
        tree = ET.parse(mlt)
        tree.getroot().set("root", str(output_dir.resolve()))
        tree.write(mlt, encoding="utf-8", xml_declaration=True)
        import csv
        markers = staging / (prefix + "-markers.csv")
        with markers.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["clip", "source_in_seconds", "source_out_seconds", "edit_in_seconds", "edit_out_seconds"])
            for i, r in enumerate(view["ranges"], 1):
                writer.writerow([i, *(f"{r[key]:.9f}" for key in ("source_start", "source_end", "edit_start", "edit_end"))])
        files += [srt, mlt, markers]
        if attribution:
            attribution_output = staging / (prefix + "-attribution.txt")
            attribution_output.write_text(attribution, encoding="utf-8")
            files.append(attribution_output)
        receipt = {"exported_at": utcnow(), "project_id": project["id"], "revision": revision,
                   "render_version": RENDER_VERSION, "publication": "manifest-last-v1",
                   "source_sha256": project["media"]["sha256"], "expected_duration": render["duration"],
                   "ranges": view["ranges"], "caption_count": len(view["caption_cues"]),
                   "files": [{"name": path.name, "bytes": path.stat().st_size, "sha256": sha256_file(path)} for path in files]}
        receipt_path = staging / (prefix + "-export.json")
        receipt_path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
        if receipt_path.stat().st_size > EXPORT_MANIFEST_MAX_BYTES:
            raise ProjectError("The export manifest exceeds the supported 1 MiB limit. Reduce the number of separate cut ranges and retry. Your source, edits and earlier completed exports are intact.")
        for path in [*files, receipt_path]:
            with path.open("rb") as handle:
                os.fsync(handle.fileno())
        _fsync_export_directory(staging)
        receipt_bytes = receipt_path.stat().st_size
        with _export_publication_lock(output_dir, True):
            if sha256_file(source) != project["media"]["sha256"]:
                raise ProjectError("Source media changed during export. Restore the original source and retry. Your saved edits and earlier completed exports are intact.")
            if cancel and cancel.is_set():
                raise Cancelled("Export cancelled before publication. Completed earlier exports are intact.")
            # Commit point: finish promotion even if cancellation arrives now.
            # A crash or filesystem failure before the last replace leaves no
            # completion marker, so partial files are excluded from downloads.
            final_receipt = output_dir / receipt_path.name
            final_receipt.unlink(missing_ok=True)
            _fsync_export_directory(output_dir)
            for path in files:
                os.replace(path, output_dir / path.name)
            _fsync_export_directory(output_dir)
            os.replace(receipt_path, final_receipt)
            _fsync_export_directory(output_dir)
        return {**receipt, "files": receipt["files"] + [{"name": receipt_path.name, "bytes": receipt_bytes}]}


def preview_cut(project, project_dir, output_dir, cut_id, start=None, end=None, cancel=None, progress=None):
    from .domain import apply_edit
    preview_project = project
    if start is not None or end is not None:
        cut = next((c for c in project["edits"]["cuts"] if c["id"] == cut_id), None)
        if not cut:
            raise ProjectError("That cut no longer exists")
        preview_project = apply_edit(project, {"revision": project["revision"], "action": "cut_boundary", "cut_id": cut_id,
                                               "start": cut["start"] if start is None else start,
                                               "end": cut["end"] if end is None else end})
    cut = next((c for c in preview_project["edits"]["cuts"] if c["id"] == cut_id), None)
    if not cut:
        raise ProjectError("That cut no longer exists")
    ranges = keep_ranges(preview_project)
    before = [r for r in ranges if r["source_end"] <= cut["start"] + .001]
    after = [r for r in ranges if r["source_start"] >= cut["end"] - .001]
    selection = []
    if before:
        r = before[-1]
        selection.append({"source_start": max(r["source_start"], r["source_end"] - 2), "source_end": r["source_end"]})
    if after:
        r = after[0]
        selection.append({"source_start": r["source_start"], "source_end": min(r["source_end"], r["source_start"] + 2)})
    if not selection:
        raise ProjectError("No retained media surrounds this cut. Restore a range first.")
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(json.dumps({"render_version": RENDER_VERSION, "source_sha256": project["media"]["sha256"],
                                    "revision": project["revision"], "ranges": selection}, sort_keys=True).encode()).hexdigest()[:12]
    filename = f"preview-{key}" + (".mp4" if project["media"]["has_video"] else ".wav")
    output = output_dir / filename
    if not output.exists():
        temporary = output.with_name(output.stem + ".partial" + output.suffix)
        try:
            render_ranges(preview_project, Path(project_dir) / project["media"]["file"], selection,
                          temporary, output_dir / (".work-" + key), cancel, progress)
            os.replace(temporary, output)
        finally:
            temporary.unlink(missing_ok=True)
    return {"name": filename, "ranges": selection, "join_at": selection[0]["source_end"] - selection[0]["source_start"] if len(selection) > 1 else None,
            "saved": False, "revision": project["revision"]}
