"""Real generated geometry/clock regressions; no recognizer or external media."""
import array
from fractions import Fraction
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET

from magic_transcript_editor import domain, media


def run(*arguments):
    result = subprocess.run([str(value) for value in arguments], stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=90)
    if result.returncode:
        raise AssertionError(result.stderr.decode(errors="replace")[-2200:])
    return result.stdout


def ffmpeg(*arguments):
    return run("ffmpeg", "-nostdin", "-v", "error", "-y", "-threads", "2", "-filter_threads", "2", *arguments)


def probe(path):
    return json.loads(run("ffprobe", "-v", "error", "-show_streams", "-of", "json", path))


def project(source):
    return domain.new_project("geometry", "Generated geometry regression", {**media.probe_media(source), "file": source.name})


def first_luma(source):
    return ffmpeg("-i", source, "-map", "0:v:0", "-vf", "format=gray", "-frames:v", 1,
                  "-f", "rawvideo", "pipe:1")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg/ffprobe unavailable")
class MediaGeometryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="mte-geometry-")
        self.directory = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def source(self, name, size="160x90", sar="1/1", rate="25/1", frames=25):
        target = self.directory / name
        duration = float(Fraction(frames, 1) / Fraction(rate))
        ffmpeg("-f", "lavfi", "-i", f"testsrc=size={size}:rate={rate}:duration={duration:.9f}",
               "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={duration:.9f}",
               "-vf", f"setsar={sar}", "-frames:v", frames, "-c:v", "libx264", "-preset", "ultrafast",
               "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le", "-threads", 2, target)
        return target

    def test_rotated_anamorphic_source_matches_render_and_editable_mlt(self):
        base = self.source("base.mov", sar="4/3")
        for angle in (90, 270):
            with self.subTest(angle=angle):
                source = self.directory / f"rotated-{angle}.mov"
                ffmpeg("-display_rotation:v:0", angle, "-i", base, "-c", "copy", source)
                saved = project(source)
                self.assertEqual((saved["media"]["width"], saved["media"]["height"]), (160, 90))
                self.assertEqual((saved["media"]["display_width"], saved["media"]["display_height"]), (90, 160))
                self.assertEqual(saved["media"]["sample_aspect_ratio"], "4:3")
                self.assertEqual(saved["media"]["display_sample_aspect_ratio"], "3:4")
                target = self.directory / f"cut-{angle}.mp4"
                media.render_ranges(saved, source, domain.keep_ranges(saved), target, self.directory / f"work-{angle}")
                stream = next(item for item in probe(target)["streams"] if item["codec_type"] == "video")
                self.assertEqual((stream["width"], stream["height"], stream["sample_aspect_ratio"]), (90, 160, "3:4"))
                original, decoded = first_luma(source), first_luma(target)
                self.assertEqual(len(original), len(decoded))
                self.assertLess(sum(abs(a-b) for a,b in zip(original,decoded))/len(original), 4)
                mlt = self.directory / f"cut-{angle}.mlt"
                media.write_mlt(domain.view_project(saved), source, mlt)
                tree = ET.parse(mlt)
                profile = tree.find("profile").attrib
                self.assertEqual((profile["width"], profile["height"]), ("90", "160"))
                self.assertEqual((profile["sample_aspect_num"], profile["sample_aspect_den"]), ("3", "4"))
                self.assertEqual((profile["display_aspect_num"], profile["display_aspect_den"]), ("27", "64"))
                self.assertEqual(tree.find(".//chain/property[@name='resource']").text, str(source))
                # Decode the actual target MLT when installed: profile assertions
                # alone missed a real combined-rotation/SAR producer failure.
                if shutil.which("melt"):
                    import os
                    native = self.directory / f"native-{angle}.mp4"
                    result = subprocess.run(["melt", str(mlt), "-consumer", f"avformat:{native}",
                                             "vcodec=libx264", "acodec=aac", "threads=2", "crf=20",
                                             "preset=ultrafast", "real_time=-2"], stdin=subprocess.DEVNULL,
                                            capture_output=True, timeout=45,
                                            env={**os.environ, "QT_QPA_PLATFORM":"offscreen", "SDL_AUDIODRIVER":"dummy"})
                    self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace")[-1000:])
                    # MLT and FFmpeg use different color conversions; compare
                    # binary bright/dark geometry so no color-match claim follows.
                    a, b = first_luma(target), first_luma(native)
                    self.assertEqual(len(a), len(b))
                    mismatch = sum((x > 50) != (y > 50) for x,y in zip(a,b))/len(a)
                    self.assertLess(mismatch, .06)

    def test_legacy_metadata_refreshes_geometry_from_original_source(self):
        base = self.source("base.mov", sar="4/3")
        source = self.directory / "phone.mov"
        ffmpeg("-display_rotation:v:0", 90, "-i", base, "-c", "copy", source)
        saved = project(source)
        for key in ("rotation_degrees", "sample_aspect_ratio", "display_width", "display_height",
                    "display_sample_aspect_ratio", "export_width", "export_height", "export_display_aspect_ratio"):
            saved["media"].pop(key)
        target = self.directory / "legacy.mlt"
        media.write_mlt(domain.view_project(saved), source, target)
        profile = ET.parse(target).find("profile").attrib
        self.assertEqual((profile["width"], profile["height"], profile["sample_aspect_num"], profile["sample_aspect_den"]),
                         ("90", "160", "3", "4"))

    def test_odd_dimensions_preserve_picture_and_only_pad_right_bottom(self):
        source = self.directory / "odd.mkv"
        # RGB generation preserves odd dimensions; yuv420 testsrc2 rounds them.
        ffmpeg("-f", "lavfi", "-i", "color=white:size=162x92:rate=25:duration=1,format=rgb24,crop=161:91:0:0",
               "-f", "lavfi", "-i", "sine=sample_rate=48000:duration=1", "-c:v", "ffv1", "-pix_fmt", "bgr0",
               "-c:a", "pcm_s16le", "-threads", 2, source)
        saved = project(source)
        self.assertEqual((saved["media"]["width"],saved["media"]["height"]), (161,91))
        target = self.directory / "odd.mp4"
        media.render_ranges(saved, source, domain.keep_ranges(saved), target, self.directory / "work")
        actual = first_luma(target)
        self.assertEqual(len(actual), 162*92)
        self.assertGreater(min(actual[y*162+x] for y in range(90) for x in range(160)), 245)
        self.assertLess(max(actual[y*162+161] for y in range(92)), 25)
        self.assertLess(max(actual[91*162:92*162]), 25)
        # Adjacent source edges remain bright: this detects crop/fit/center-pad.
        self.assertGreater(min(actual[y*162+160] for y in range(90)), 235)
        self.assertGreater(min(actual[90*162:90*162+160]), 235)
        mlt = self.directory / "odd.mlt"
        media.write_mlt(domain.view_project(saved), source, mlt)
        profile = ET.parse(mlt).find("profile").attrib
        self.assertEqual((profile["width"], profile["height"]), ("162","92"))
        if shutil.which("melt"):
            import os
            native = self.directory / "odd-native.mp4"
            result = subprocess.run(["melt", str(mlt), "-consumer", f"avformat:{native}",
                                     "vcodec=libx264", "acodec=aac", "threads=2", "crf=20",
                                     "preset=ultrafast", "real_time=-2"], stdin=subprocess.DEVNULL,
                                    capture_output=True, timeout=45,
                                    env={**os.environ,"QT_QPA_PLATFORM":"offscreen","SDL_AUDIODRIVER":"dummy"})
            self.assertEqual(result.returncode,0,result.stderr.decode(errors="replace")[-1000:])
            picture=first_luma(native)
            self.assertGreater(min(picture[y*162+x] for y in range(91) for x in range(161)),235)
            self.assertLess(max(picture[y*162+161] for y in range(92)),25)
            self.assertLess(max(picture[91*162:]),25)

    def test_rotated_odd_mlt_pads_the_display_right_and_bottom(self):
        import os
        base = self.directory / "odd-base.mov"
        ffmpeg("-f","lavfi","-i","color=white:size=162x92:rate=25:duration=1,format=rgb24,crop=161:91:0:0",
               "-f","lavfi","-i","sine=sample_rate=48000:duration=1","-c:v","libx264rgb","-preset","ultrafast",
               "-crf",0,"-pix_fmt","rgb24","-c:a","pcm_s16le","-threads",2,base)
        for angle in (90,270):
            with self.subTest(angle=angle):
                source=self.directory/f"odd-rotated-{angle}.mov"
                ffmpeg("-display_rotation:v:0",angle,"-i",base,"-c","copy",source)
                saved=project(source)
                mlt=self.directory/f"odd-rotated-{angle}.mlt"
                media.write_mlt(domain.view_project(saved),source,mlt)
                target=self.directory/f"odd-cut-{angle}.mp4"
                media.render_ranges(saved,source,domain.keep_ranges(saved),target,self.directory/f"odd-work-{angle}")
                outputs=[target]
                if shutil.which("melt"):
                    native=self.directory/f"odd-native-{angle}.mp4"
                    result=subprocess.run(["melt",str(mlt),"-consumer",f"avformat:{native}","vcodec=libx264","acodec=aac",
                                           "threads=2","crf=20","preset=ultrafast","real_time=-2"],
                                          stdin=subprocess.DEVNULL,capture_output=True,timeout=45,
                                          env={**os.environ,"QT_QPA_PLATFORM":"offscreen","SDL_AUDIODRIVER":"dummy"})
                    self.assertEqual(result.returncode,0,result.stderr.decode(errors="replace")[-1000:])
                    outputs.append(native)
                for output in outputs:
                    picture=first_luma(output)
                    self.assertEqual(len(picture),92*162)
                    self.assertGreater(min(picture[y*92+x] for y in range(161) for x in range(91)),235,str(output))
                    self.assertLess(max(picture[y*92+91] for y in range(162)),25,str(output))
                    self.assertLess(max(picture[161*92:]),25,str(output))

    def test_dense_fractional_cuts_preserve_exact_pts_pictures_and_audio_clock(self):
        numerator, denominator = 60000, 1001
        rate = Fraction(numerator, denominator)
        source = self.directory / "fractional.mov"
        duration = float(Fraction(320, 1)/rate)
        signal = (f"nullsrc=s=160x80:r={numerator}/{denominator}:d={duration:.9f},"
                  "geq=lum='if(bitand(N,pow(2,floor(X/16))),235,16)':cb=128:cr=128")
        ffmpeg("-f", "lavfi", "-i", signal, "-f", "lavfi", "-i",
               f"anoisesrc=color=white:seed=32717:amplitude=.3:sample_rate=48000:duration={duration:.9f},lowpass=f=6000",
               "-frames:v", 320, "-c:v", "libx264", "-preset", "ultrafast", "-crf", 0,
               "-pix_fmt", "yuv420p", "-video_track_timescale", numerator, "-c:a", "pcm_s16le", "-threads", 2, source)
        saved = project(source)
        pairs=[]
        cursor=12
        for index in range(20):
            pairs.append((cursor,cursor+7))
            cursor += 9+index%5
        ranges=[{"source_start":float(Fraction(a,1)/rate),"source_end":float(Fraction(b,1)/rate)} for a,b in pairs]
        target=self.directory/"dense.mp4"
        media.render_ranges(saved,source,ranges,target,self.directory/"work")
        clock=json.loads(run("ffprobe","-v","error","-select_streams","v:0","-show_frames","-show_entries",
                             "stream=time_base:frame=best_effort_timestamp","-of","json",target))
        self.assertEqual(clock["streams"][0]["time_base"],"1/60000")
        self.assertEqual([f["best_effort_timestamp"] for f in clock["frames"]], [i*1001 for i in range(140)])
        pixels=ffmpeg("-i",target,"-vf","scale=10:1:flags=area,format=gray","-fps_mode","passthrough",
                      "-f","rawvideo","pipe:1")
        codes=[sum(1<<bit for bit,level in enumerate(pixels[i:i+10]) if level>128) for i in range(0,len(pixels),10)]
        self.assertEqual(codes,[i for a,b in pairs for i in range(a,b)])
        def audio(path):
            return array.array("h",ffmpeg("-i",path,"-vn","-ac",1,"-ar",48000,"-c:a","pcm_s16le","-f","s16le","pipe:1"))
        before,after=audio(source),audio(target)
        for index,(a,b) in enumerate(pairs):
            source_center=round(Fraction(a+b,2)/rate*48000)
            edit_center=round(Fraction(index*7,1)/rate*48000+Fraction(7,2)/rate*48000)
            actual=after[edit_center-240:edit_center+240]
            errors={offset:sum((x-y)**2 for x,y in zip(actual,before[source_center-240+offset:source_center+240+offset]))
                    for offset in range(-8,9)}
            best=min(errors,key=errors.get)
            self.assertLessEqual(abs(best),1,(index,best))
