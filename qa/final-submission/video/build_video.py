"""Turns the footage from record_demo.py into the demo video.

    LIVLY_VIDEO_DIR=<folder with frames/ and timeline.json> python qa/final-submission/video/build_video.py

What it does, all with FFmpeg:

  * one frame every 1/30 s: the page as it was at that moment (the stretches the take marked
    as loading are left out, nothing is sped up),
  * the 1920 x 942 page on top and a plain strip under it, 1920 x 1080 in all,
  * the captions below, burnt in from an ASS file (Malgun Gothic, white on a dark box). They
    sit in the strip, so they never cover the page. Each one is timed by a moment of the take
    that record_demo.py named, not by a fixed second, so a new take keeps them in step.

Writes, next to the footage: captions.ass, Livly_AI_Trade_Assistant_Demo.mp4 (H.264, yuv420p,
30 fps, fast start, no audio) and Livly_AI_Trade_Assistant_Demo_raw.mp4 (the whole take as
recorded: no cuts, no captions). None of them belongs in Git.

--plan prints the caption times and stops; --no-raw skips the second file.
"""
import bisect
import json
import os
import subprocess
import sys
from pathlib import Path

from PIL import ImageFont

NAME = "Livly_AI_Trade_Assistant_Demo"
WIDTH, HEIGHT, PAGE = 1920, 1080, 942
FPS = 30
STRIP = "0xF4F1E6"                           # the page's own background colour
FONT = "Malgun Gothic"
FONT_FILE = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "malgunbd.ttf"
TEXT = 35                                    # height of a Hangul glyph box in the 1080p frame
PITCH = 43                                   # from one line of a caption to the next
PAD_X, PAD_Y, CORNER = 30, 12, 16
TAIL = 1.6                                   # the last screen stays this long after the "end" moment

# (from moment, seconds after it, until moment, seconds after it, lines)
CAPTIONS = [
    ("open", 0.5, "partner", -0.2,
     ["본 시연은 합성 이용자 프로필과 합성 데이터로 학습한 모델을 사용하며,", "실제 게임 서버와 연동되지 않습니다."]),
    ("partner", 0.5, "give", 0.2,
     ["상대방의 위시리스트와 마이룰을 자동으로 불러옵니다."]),
    ("give", 1.0, "advice", 0.3,
     ["아이템 1개를 보내고 3개를 받는 1:N 교환을 구성합니다."]),
    ("advice_view", 0.3, "more", -0.4,
     ["희귀도, 위시 수, 획득 경로 등 여러 교환 기준을 함께 고려하고,", "복잡한 분석 결과를 캐릭터의 짧은 조언으로 전달합니다."]),
    ("more", 0.5, "sent", -0.5,
     ["필요할 때만 추가 교환 정보를 펼쳐 볼 수 있습니다."]),
    ("ask", 0.3, "liked", 3.6,
     ["자연스러운 대화로 이용자의 취향을 묻고, 그 답을 개인화에 반영합니다."]),
    ("liked", 4.4, "result", 0.4,
     ["교환 신청과 상대방의 응답은 시연을 위한 시뮬레이션이며,", "실제 게임에서 교환이 실행되지는 않습니다."]),
    ("result", 0.9, "again", 0.2,
     ["교환 결과에 따라 캐릭터가 함께 기뻐하거나 위로합니다."]),
    ("myrule_view", 0.2, "myrule_view", 4.6,
     ["상대방의 필수 마이룰에 어긋나는 부분을 짚어서 알려 줍니다."]),
    ("myrule_view", 5.0, "friends_again", -0.3,
     ["신청을 막지는 않습니다. 교환의 최종 결정은 언제나 이용자의 몫입니다."]),
    ("blocked", 0.6, "blocked_send", 2.4,
     ["공식 교환 조건(홈 레벨 10 이상)을 충족하지 못하면 신청이 제한됩니다."]),
    ("tech", 0.4, "record", 0.6,
     ["기술 시연 모드에서는 같은 세션의 분석 기록을 그대로 확인합니다.", "먼저 진행한 1:N 교환의 기록을 선택합니다."]),
    ("voice", 0.3, "voice", 5.8,
     ["캐릭터의 짧은 조언이 어떤 분석에서 나왔는지 근거를 보여 줍니다."]),
    ("model", 0.3, "model", 5.0,
     ["동일한 교환을 바라보는 8종 페르소나의 판단은 서로 다릅니다."]),
    ("model", 5.3, "bayes", -0.6,
     ["수치는 합성 성향을 학습한 모델의 출력이며,", "실제 상대방의 수락 확률이 아닙니다."]),
    ("bayes", 0.3, "bayes_history", 0.3,
     ["이용자의 명시적 피드백(‘마음에 들어요’)에 따라", "Bayesian 개인화 가중치가 실제로 갱신되었습니다."]),
    ("bayes_history", 0.8, "end", TAIL - 0.3,
     ["응답 전과 후의 가중치 변화를 성향별로 확인할 수 있습니다."]),
]


def load(folder):
    timeline = json.loads((folder / "timeline.json").read_text(encoding="utf-8"))
    marks = {}
    for mark in timeline["marks"]:
        marks.setdefault(mark["name"], mark["t"])
    return timeline, marks


class Edit:
    """The take with its cut stretches removed: take seconds <-> video seconds."""

    def __init__(self, timeline, marks):
        begin, end = marks["open"], marks["end"] + TAIL
        self.parts, at = [], begin                 # (take from, take until, video from)
        shown = 0.0
        for cut_from, cut_until in sorted(timeline["cuts"]) + [[end, end]]:
            cut_from, cut_until = max(cut_from, begin), min(cut_until, end)
            if cut_from > at:
                self.parts.append((at, cut_from, shown))
                shown += cut_from - at
            at = max(at, cut_until)
        self.length = shown

    def video(self, take):
        for begin, until, shown in self.parts:
            if take < begin:
                return shown
            if take <= until:
                return shown + take - begin
        return self.length

    def take(self, video):
        for begin, until, shown in self.parts:
            if video <= shown + until - begin:
                return begin + video - shown
        return self.parts[-1][1]


def stamp(seconds):
    cs = round(seconds * 100)
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def rounded(left, top, right, bottom, r):
    k = r * 0.5523
    n = lambda *values: " ".join(f"{v:.1f}" for v in values)
    return (f"m {n(left + r, top)} l {n(right - r, top)} b {n(right - r + k, top, right, top + r - k, right, top + r)} "
            f"l {n(right, bottom - r)} b {n(right, bottom - r + k, right - r + k, bottom, right - r, bottom)} "
            f"l {n(left + r, bottom)} b {n(left + r - k, bottom, left, bottom - r + k, left, bottom - r)} "
            f"l {n(left, top + r)} b {n(left, top + r - k, left + r - k, top, left + r, top)}")


def captions(edit, marks):
    """The ASS file: for each caption a rounded box drawn to the measured width of its text."""
    face = ImageFont.truetype(str(FONT_FILE), 1000)
    ascent, descent = face.getmetrics()
    line = TEXT * (ascent + descent) / 1000          # ASS sizes a font by its full line height
    measure = ImageFont.truetype(str(FONT_FILE), TEXT)
    centre = PAGE + (HEIGHT - PAGE) / 2
    head = f"""[Script Info]
Title: {NAME}
ScriptType: v4.00+
PlayResX: {WIDTH}
PlayResY: {HEIGHT}
WrapStyle: 2
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,{FONT},{line:.2f},&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1
Style: Box,{FONT},20,&H1E2A322B,&H1E2A322B,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events, last, table = [], 0.0, []
    for begin, begin_shift, until, until_shift, lines in CAPTIONS:
        start = max(edit.video(marks[begin] + begin_shift), last + 0.25)
        stop = min(edit.video(marks[until] + until_shift), edit.length - 0.1)
        if stop - start < 2.5:
            sys.exit(f"caption too short ({stop - start:.1f}s): {lines[0]}")
        last = stop
        width = max(measure.getlength(text) for text in lines) + 2 * PAD_X
        height = (len(lines) - 1) * PITCH + TEXT * 1.18 + 2 * PAD_Y
        box = rounded(WIDTH / 2 - width / 2, centre - height / 2, WIDTH / 2 + width / 2, centre + height / 2, CORNER)
        events.append(f"Dialogue: 0,{stamp(start)},{stamp(stop)},Box,,0,0,0,,{{\\pos(0,0)\\fad(180,180)\\p1}}{box}{{\\p0}}")
        for row, text in enumerate(lines):
            y = centre + (row - (len(lines) - 1) / 2) * PITCH
            events.append(f"Dialogue: 1,{stamp(start)},{stamp(stop)},Caption,,0,0,0,,{{\\pos({WIDTH / 2:.0f},{y:.1f})\\fad(180,180)}}{text}")
        table.append((start, stop, lines))
    return head + "\n".join(events) + "\n", table


def encode(folder, command, frames):
    process = subprocess.Popen(command, cwd=folder, stdin=subprocess.PIPE)
    cache = {}
    for name in frames:
        if name not in cache:
            cache.clear()
            cache[name] = (folder / "frames" / name).read_bytes()
        process.stdin.write(cache[name])
    process.stdin.close()
    if process.wait():
        sys.exit("ffmpeg failed")


def main():
    folder = os.environ.get("LIVLY_VIDEO_DIR")
    if not folder:
        sys.exit("set LIVLY_VIDEO_DIR to the folder record_demo.py wrote to")
    folder = Path(folder)
    timeline, marks = load(folder)
    edit = Edit(timeline, marks)
    times = [t for t, _ in timeline["frames"]]
    names = [name for _, name in timeline["frames"]]

    def at(take):
        return names[max(0, bisect.bisect_right(times, take) - 1)]

    text, table = captions(edit, marks)
    (folder / "captions.ass").write_text(text, encoding="utf-8")
    print(f"video {edit.length:.2f}s from a {timeline['length']:.1f}s take ({len(timeline['cuts'])} cut)")
    for start, stop, lines in table:
        print(f"  {start:6.2f} - {stop:6.2f}  ({stop - start:4.1f}s)  " + " / ".join(lines))
    if "--plan" in sys.argv:
        return

    source = ["ffmpeg", "-y", "-v", "error", "-stats", "-f", "image2pipe", "-framerate", str(FPS), "-c:v", "mjpeg", "-i", "-"]
    colour = "scale=in_range=pc:in_color_matrix=bt601:out_range=tv:out_color_matrix=bt709,format=yuv420p"
    tags = ["-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv"]
    final = [at(edit.take(k / FPS)) for k in range(round(edit.length * FPS))]
    encode(folder, source + [
        "-vf", f"{colour},pad={WIDTH}:{HEIGHT}:0:0:color={STRIP},"
               f"drawbox=x=0:y={PAGE}:w={WIDTH}:h=2:color=0xE2DAC4:t=fill,subtitles=captions.ass",
        # level 4.1 (four reference frames at 1080p) plays everywhere; a key frame every 2 s keeps seeking quick
        "-c:v", "libx264", "-preset", "slow", "-crf", "17", "-refs", "4", "-level:v", "4.1", "-g", str(FPS * 2),
        "-pix_fmt", "yuv420p", "-r", str(FPS), *tags, "-movflags", "+faststart", "-an", NAME + ".mp4"], final)
    if "--no-raw" not in sys.argv:
        whole = [at(k / FPS) for k in range(round(timeline["length"] * FPS))]
        encode(folder, source + ["-vf", colour, "-c:v", "libx264", "-preset", "medium", "-crf", "15", "-pix_fmt", "yuv420p",
                                 "-r", str(FPS), *tags, "-movflags", "+faststart", "-an", NAME + "_raw.mp4"], whole)
    print("written:", NAME + ".mp4")


if __name__ == "__main__":
    main()
