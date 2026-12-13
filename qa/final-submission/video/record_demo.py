"""Footage for the demo video: the real service, used the way a person would use it.

One browser session goes through the whole story with the release server (real v2 model):

  general mode   pick a friend -> wishlist and my-rule arrive -> a 1:N bundle -> the buddy's
                 advice -> "조금 더 알려 줘" -> request -> preference answer -> simulated result
                 -> a required my-rule that does not fit -> an official condition that blocks
  technical demo the same session's record of the bundle: the eight styles' judgements and the
                 Bayesian weights before and after the preference answer

Nothing shown is staged: every sentence, number and bar is what the service returned during
the take. Only two things are added for the recording and neither exists in the service code:
a drawn mouse pointer (a headless browser has none) and a ring where a click lands.

The page is captured through the browser's own screencast at 1920 x 942 physical pixels
(viewport 1280 x 628, scale 1.5). build_video.py puts the caption strip under it to make
1920 x 1080, so no caption ever covers the page.

Run from the repository root, against a running release server:

    python -m uvicorn backend.release:app --port 8765 --workers 1
    LIVLY_VIDEO_DIR=<folder outside the repository> LIVLY_BROWSER_CHANNEL=msedge \
        python qa/final-submission/video/record_demo.py
    LIVLY_VIDEO_DIR=<same folder> python qa/final-submission/video/build_video.py

Writes <folder>/frames/*.jpg and <folder>/timeline.json. Footage and video stay out of Git.
With --probe it records a few seconds only, to check the capture (frame size and rate).
"""
import asyncio
import base64
import json
import math
import os
import random
import sys
import time
from pathlib import Path

from playwright.async_api import async_playwright

URL = os.environ.get("LIVLY_TEST_URL", "http://127.0.0.1:8765").rstrip("/")
VIEW = {"width": 1280, "height": 628}
SCALE = 1.5
FPS = 30
TOP = 78                                     # the sticky top bar: nothing under it can be clicked
PARTNER = "demo-u03"                         # 하루치: "위시템만 받아요! … 레어도는 상관없어요"
TREE = "island_tree/00304"                   # SR, on the partner's wishlist
BUNDLE = ("hom_acc_head/00095",              # R
          "hom_hair_set/00243",              # N
          "island_deco_left_front/00066")    # N, limited and no longer on sale
SKY = "island_background/00937"              # N, not on the partner's wishlist
YOYO = "island_rumble/00044"                 # SR, on the player's wishlist
NEWCOMER = "demo-u08"                        # 새싹집사: Hom level 8
POMPOM = "livly_all/00416"
SNOW = "island_rug/00039"

POINTER = r"""
(() => {
  if (window.top !== window || window.__recPointer) return;
  window.__recPointer = true;
  const ARROW = "<svg xmlns='http://www.w3.org/2000/svg' width='24' height='24' viewBox='0 0 24 24'>" +
    "<path d='M4 2.5V19.2L8.3 15.3L11.2 21.8L13.6 20.7L10.8 14.4H16.6Z' fill='#161616' stroke='#fff' stroke-width='1.4' stroke-linejoin='round'/></svg>";
  const HAND = "<svg xmlns='http://www.w3.org/2000/svg' width='24' height='24' viewBox='0 0 24 24'>" +
    "<path d='M9.2 3.3c0-1 .7-1.7 1.6-1.7s1.6.7 1.6 1.7v6.3c.3-.5.8-.8 1.4-.8.9 0 1.6.7 1.6 1.6v.3c.3-.4.8-.7 1.3-.7.9 0 1.6.7 1.6 1.6v.5" +
    "c.3-.3.7-.5 1.1-.5.8 0 1.5.7 1.5 1.5V17c0 3-2.2 5.5-5.4 5.5h-1.6c-2 0-3.4-.9-4.5-2.5L5 15.2c-.5-.8-.3-1.7.4-2.1.7-.4 1.5-.2 2 .4l1.8 2.2Z' " +
    "fill='#fff' stroke='#161616' stroke-width='1.3' stroke-linejoin='round'/></svg>";
  let node = null, shape = '', x = -100, y = -100;
  try { const saved = JSON.parse(sessionStorage.getItem('__recPointer') || 'null'); if (saved) { x = saved[0]; y = saved[1]; } } catch (e) {}
  const place = () => {
    if (!node) return;
    const hit = document.elementFromPoint(x, y);
    const want = hit && getComputedStyle(hit).cursor === 'pointer' ? 'hand' : 'arrow';
    if (want !== shape) { shape = want; node.innerHTML = want === 'hand' ? HAND : ARROW; }
    // hot spot: the arrow's tip, the hand's fingertip
    node.style.transform = want === 'hand' ? `translate(${x - 10.8}px,${y - 1.6}px)` : `translate(${x - 4}px,${y - 2.5}px)`;
  };
  const install = () => {
    if (node || !document.documentElement) return;
    node = document.createElement('div');
    node.setAttribute('aria-hidden', 'true');
    node.style.cssText = 'position:fixed;left:0;top:0;width:24px;height:24px;z-index:2147483647;pointer-events:none;' +
      'filter:drop-shadow(0 1px 1.5px rgba(0,0,0,.35));will-change:transform';
    document.documentElement.appendChild(node);
    place();
  };
  const ring = () => {
    const dot = document.createElement('div');
    dot.setAttribute('aria-hidden', 'true');
    dot.style.cssText = `position:fixed;left:${x}px;top:${y}px;width:34px;height:34px;margin:-17px 0 0 -17px;border-radius:50%;` +
      'border:2.5px solid rgba(62,90,70,.75);background:rgba(62,90,70,.14);z-index:2147483646;pointer-events:none';
    document.documentElement.appendChild(dot);
    dot.animate([{transform: 'scale(.35)', opacity: .9}, {transform: 'scale(1.25)', opacity: 0}],
                {duration: 460, easing: 'ease-out'}).onfinish = () => dot.remove();
  };
  document.addEventListener('mousemove', event => {
    x = event.clientX; y = event.clientY;
    try { sessionStorage.setItem('__recPointer', JSON.stringify([x, y])); } catch (e) {}
    install(); place();
  }, true);
  document.addEventListener('mousedown', () => { install(); ring(); }, true);
  document.addEventListener('scroll', place, true);
  document.addEventListener('DOMContentLoaded', install);
  install();
})();
"""


def ease(u):
    """Minimum-jerk profile: slow out, fast through the middle, slow in."""
    return u * u * u * (10 - 15 * u + 6 * u * u)


def clamp(value, low, high):
    return max(low, min(high, value))


class Recorder:
    """Keeps the screencast (the last frame of every 1/30 s, with the moment it arrived) and
    the named moments of the take that the captions are timed by."""

    def __init__(self, out):
        self.out = out
        self.dir = out / "frames"
        self.dir.mkdir(parents=True, exist_ok=True)
        for old in self.dir.glob("*.jpg"):
            old.unlink()
        self.frames, self.marks, self.cuts = [], [], []
        self.start = None
        self.session = None
        self.cut_from = None
        self.held = None
        self.seen = 0

    def now(self):
        return round(time.monotonic() - self.start, 4)

    async def begin(self, page):
        self.session = await page.context.new_cdp_session(page)
        self.session.on("Page.screencastFrame", self.frame)
        self.start = time.monotonic()
        await self.session.send("Page.startScreencast", {"format": "jpeg", "quality": 93, "everyNthFrame": 1})

    def frame(self, params):
        at = self.now()
        asyncio.ensure_future(self.session.send("Page.screencastFrameAck", {"sessionId": params["sessionId"]}))
        self.seen += 1
        slot = int(at * FPS)
        if self.held and self.held[0] != slot:
            self.keep()
        self.held = (slot, at, params["data"])

    def keep(self):
        _, at, data = self.held
        name = f"{len(self.frames):06d}.jpg"
        (self.dir / name).write_bytes(base64.b64decode(data))
        self.frames.append([at, name])
        self.held = None

    def mark(self, name):
        self.marks.append({"name": name, "t": self.now()})
        print(f"{self.now():7.2f}  {name}", flush=True)

    def cut(self, on):
        """Footage between cut(True) and cut(False) is left out of the video (loading, waiting)."""
        if on and self.cut_from is None:
            self.cut_from = self.now()
        elif not on and self.cut_from is not None:
            self.cuts.append([self.cut_from, self.now()])
            self.cut_from = None

    async def end(self):
        await self.session.send("Page.stopScreencast")
        await asyncio.sleep(0.3)
        if self.held:
            self.keep()
        length = self.now()
        gaps = [b[0] - a[0] for a, b in zip(self.frames, self.frames[1:])]
        (self.out / "timeline.json").write_text(json.dumps({
            "url": URL, "viewport": VIEW, "scale": SCALE, "fps": FPS, "length": length,
            "marks": self.marks, "cuts": self.cuts, "frames": self.frames}, ensure_ascii=False), encoding="utf-8")
        print(f"{length:.1f}s: {self.seen} frames arrived ({self.seen / length:.0f}/s), kept {len(self.frames)} "
              f"({len(self.frames) / length:.1f}/s), longest gap {max(gaps) * 1000:.0f} ms, "
              f"gaps over 70 ms: {sum(g > 0.07 for g in gaps)}", flush=True)


class Hand:
    """A mouse moved like a hand moves it: curved paths, speed that depends on the distance,
    a short rest before a click, and wheel scrolling that eases in and out."""

    def __init__(self, page, seed=7):
        self.page = page
        self.random = random.Random(seed)
        self.x, self.y = 1010.0, 500.0           # starts over empty space, not on a card

    async def rest(self, low, high=None):
        await asyncio.sleep(low if high is None else self.random.uniform(low, high))

    async def glide(self, x, y, seconds=None):
        sx, sy = self.x, self.y
        distance = math.hypot(x - sx, y - sy)
        if distance < 1.5:
            return
        seconds = seconds or clamp(0.30 + distance / 950, 0.38, 1.15) * self.random.uniform(0.94, 1.08)
        bend = distance * self.random.uniform(-0.11, 0.11)
        nx, ny = -(y - sy) / distance, (x - sx) / distance
        c1 = (sx + (x - sx) * 0.30 + nx * bend, sy + (y - sy) * 0.30 + ny * bend)
        c2 = (sx + (x - sx) * 0.72 + nx * bend * 0.55, sy + (y - sy) * 0.72 + ny * bend * 0.55)
        began = time.monotonic()
        while True:
            u = (time.monotonic() - began) / seconds
            if u >= 1:
                break
            s, r = ease(u), 1 - ease(u)
            self.x = r ** 3 * sx + 3 * r * r * s * c1[0] + 3 * r * s * s * c2[0] + s ** 3 * x
            self.y = r ** 3 * sy + 3 * r * r * s * c1[1] + 3 * r * s * s * c2[1] + s ** 3 * y
            await self.page.mouse.move(self.x, self.y)
            await asyncio.sleep(0.007)
        self.x, self.y = float(x), float(y)
        await self.page.mouse.move(x, y)

    async def scroll(self, dy, seconds=None):
        """Wheel the page by dy CSS pixels (as far as the page lets it go)."""
        if abs(dy) < 2:
            return
        seconds = seconds or clamp(0.40 + abs(dy) / 800, 0.55, 1.9)
        began, sent = time.monotonic(), 0
        while True:
            u = min(1.0, (time.monotonic() - began) / seconds)
            step = round(dy * ease(u)) - sent
            if step:
                await self.page.mouse.wheel(0, step)
                sent += step
            if u >= 1:
                break
            await asyncio.sleep(0.011)
        await asyncio.sleep(0.28)               # let the browser's own smoothing settle

    async def scroll_to(self, top, seconds=None):
        await self.scroll(top - await self.page.evaluate("() => window.scrollY"), seconds)

    async def bring(self, target, upper=TOP + 14, lower=VIEW["height"] - 16, place=None, seconds=None):
        """Scroll only if the element is not fully between the top bar and the bottom edge.
        With place, put the element's top at that height instead."""
        box = await target.bounding_box()
        if place is not None:
            await self.scroll(box["y"] - place, seconds)
        elif box["y"] < upper:
            await self.scroll(box["y"] - upper - 26)
        elif box["y"] + box["height"] > lower:
            await self.scroll(min(box["y"] - upper, box["y"] + box["height"] - lower + 30))

    async def point(self, target, fx=None, fy=None, seconds=None):
        """Move onto an element: somewhere near its middle, not the exact centre."""
        box = await target.bounding_box()
        fx = self.random.uniform(0.38, 0.62) if fx is None else fx
        fy = self.random.uniform(0.40, 0.62) if fy is None else fy
        await self.glide(box["x"] + box["width"] * fx, box["y"] + box["height"] * fy, seconds)
        return box

    async def click(self, target, fx=None, fy=None, wait=(0.22, 0.38)):
        await target.wait_for(state="visible")
        await self.bring(target)
        before = await self.point(target, fx, fy)
        after = await target.bounding_box()
        if abs(after["y"] - before["y"]) > 2 or abs(after["x"] - before["x"]) > 2:    # the page moved meanwhile
            await self.point(target, fx, fy, seconds=0.25)
        await self.rest(*wait)
        await self.page.mouse.down()
        await asyncio.sleep(self.random.uniform(0.06, 0.09))
        await self.page.mouse.up()


async def probe(page, hand, rec):
    """A few seconds of footage to check the capture itself (size, frame rate, pointer)."""
    await hand.rest(0.8)
    await hand.point(page.locator('[data-partner="demo-u01"]'))
    await hand.rest(0.4)
    await hand.click(page.locator(f'[data-partner="{PARTNER}"]'))
    await page.wait_for_selector("#tiles-mine .tile")
    rec.mark("partner")
    await hand.rest(1.2)
    await hand.point(page.locator("#myrule"))
    await hand.rest(0.6)
    await hand.scroll(170)
    await hand.click(page.locator(f'#tiles-mine [data-item="{TREE}"]'))
    await hand.rest(1.0)
    await hand.scroll_to(0)
    await hand.rest(0.8)


async def main():
    out = os.environ.get("LIVLY_VIDEO_DIR")
    if not out:
        sys.exit("set LIVLY_VIDEO_DIR to a folder outside the repository (footage is not committed)")
    out = Path(out)
    story = probe if "--probe" in sys.argv else demo
    async with async_playwright() as p:
        # The screencast follows the browser's own scale, not the emulated one: both are set, so
        # the page is laid out at 1280 x 628 and every frame is a true 1920 x 942 render.
        launch = {"headless": True, "args": [f"--force-device-scale-factor={SCALE}"]}
        if os.environ.get("LIVLY_BROWSER_CHANNEL"):
            launch["channel"] = os.environ["LIVLY_BROWSER_CHANNEL"]
        browser = await p.chromium.launch(**launch)
        context = await browser.new_context(locale="ko-KR", viewport=VIEW, device_scale_factor=SCALE)
        await context.add_init_script(POINTER)
        page = await context.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        await page.goto(URL + "/", wait_until="networkidle")
        await page.wait_for_selector("[data-partner]")
        hand = Hand(page)
        await page.mouse.move(hand.x, hand.y)
        await asyncio.sleep(0.6)
        rec = Recorder(out)
        await rec.begin(page)
        try:
            await story(page, hand, rec)
        finally:
            await rec.end()
            await browser.close()
        assert not errors, errors
    print("done")


async def spoken(page):
    return await page.locator("#bubble-lines").inner_text()


async def answered(page, before, seconds=8.0):
    """Wait until the buddy says something else than `before`."""
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if await spoken(page) != before:
            return
        await asyncio.sleep(0.05)
    raise AssertionError("the buddy did not answer")


async def demo(page, hand, rec):
    def friend(user):
        return page.locator(f'[data-partner="{user}"]')

    def theirs(item):
        return page.locator(f'#tiles-theirs [data-item="{item}"]')

    def mine(item):
        return page.locator(f'#tiles-mine [data-item="{item}"]')

    def wish(item):
        return page.locator(f'[data-wish="{item}"]')

    async def heard(name):
        """A named moment of the take, with what the buddy is saying at it (for the log)."""
        rec.mark(name)
        print("         " + " / ".join((await spoken(page)).split("\n")), flush=True)

    async def reading(seconds, travel=0.8):
        """Rest the pointer in the bubble's lower right corner, clear of the words being read."""
        await hand.point(page.locator("#bubble"), fx=0.93, fy=0.90, seconds=travel)
        await hand.rest(seconds)

    # ---- general mode: the representative 1:N trade -----------------------------------
    rec.mark("open")
    await hand.rest(1.6)
    await hand.point(page.locator("#demo-pill"), fx=0.5, fy=0.92, seconds=1.0)     # "시연용 합성 프로필"
    await hand.rest(1.7)
    await hand.point(friend("demo-u01"), fx=0.76, fy=0.28, seconds=1.0)
    await hand.rest(0.7)
    await hand.point(friend("demo-u02"), fx=0.76, fy=0.28, seconds=0.55)
    await hand.rest(0.6)
    await hand.point(friend(PARTNER), fx=0.76, fy=0.28, seconds=0.6)
    await hand.rest(1.3)
    await hand.click(friend(PARTNER), fx=0.76, fy=0.28)
    await page.wait_for_selector("#tiles-mine .tile")
    await heard("partner")

    # their my-rule and wishlist are simply there: read them
    await hand.rest(1.0)
    await hand.point(page.locator("#myrule"), fx=0.60, fy=0.80, seconds=0.8)
    await hand.rest(2.0)
    await hand.point(page.locator("#wish-chips"), fx=0.80, fy=0.16, seconds=0.7)
    await hand.rest(1.3)
    await hand.point(wish(TREE), fx=0.90, fy=0.62, seconds=0.7)
    await hand.rest(1.0)

    # the tree they are looking for is in my bag: the chip puts it on the tray
    said = await spoken(page)
    await hand.click(wish(TREE), fx=0.90, fy=0.62)
    await page.wait_for_selector("#tray-give .tray-item")
    await answered(page, said)
    await heard("give")
    await hand.rest(1.4)

    # their bag is further down: three things for the one tree
    await hand.bring(page.locator("#tray"), place=TOP + 14)
    await hand.rest(0.5)
    for count, item in enumerate(BUNDLE, 1):
        await hand.click(theirs(item), wait=(0.30, 0.45))
        await page.wait_for_selector(f"#tray-receive .tray-item >> nth={count - 1}")
        rec.mark(f"receive{count}")
        await hand.rest(1.0 if count < len(BUNDLE) else 0.4)
    await page.wait_for_selector("#send:not([disabled])")
    await heard("advice")
    await hand.rest(0.9)

    # back up: both sides of the tray and what the buddy makes of it
    await hand.scroll_to(0)
    rec.mark("advice_view")
    await reading(7.4, travel=0.9)

    await hand.click(page.locator("#more-chip"))
    await page.wait_for_selector("#bubble-more:not([hidden])")
    rec.mark("more")
    print("         " + " / ".join((await page.locator("#bubble-more").inner_text()).split("\n")), flush=True)
    await reading(7.2, travel=0.6)

    # the player decides; the buddy asks how the player feels about this trade
    said = await spoken(page)
    await hand.click(page.locator("#send"), fx=0.8)
    await answered(page, said)
    await heard("sent")
    said = await spoken(page)
    await page.wait_for_selector("[data-answer]")
    await answered(page, said)
    await heard("ask")
    await reading(2.8, travel=0.6)
    said = await spoken(page)
    await hand.click(page.locator('[data-answer="like"]'), fx=0.86)
    await answered(page, said)
    await heard("liked")
    await hand.rest(0.5)
    await reading(3.6, travel=0.5)

    # no real partner in the demo: the player picks the partner's answer
    await hand.point(page.locator(".outcome-note"), fx=0.72, fy=0.80, seconds=0.7)
    await hand.rest(3.8)
    said = await spoken(page)
    await hand.click(page.locator('[data-result="completed"]'))
    await answered(page, said)
    await page.wait_for_selector("#after:not([hidden])")
    await heard("result")
    await hand.rest(5.2)

    # ---- a required my-rule that this trade does not fit --------------------------------
    await hand.click(page.locator("#again"))
    await page.wait_for_selector("#tiles-mine .tile")
    rec.mark("again")
    await hand.rest(0.9)
    await hand.bring(page.locator("#tray"), place=TOP + 14)
    said = await spoken(page)
    await hand.click(theirs(YOYO), wait=(0.30, 0.45))
    await page.wait_for_selector("#tray-receive .tray-item")
    await answered(page, said)
    await hand.rest(0.9)
    await hand.click(mine(SKY), wait=(0.30, 0.45))
    await page.wait_for_selector("#buddy[data-tone=care]")
    await page.wait_for_selector("#myrule .clause.pointed")
    await heard("myrule")
    await hand.rest(0.8)
    await hand.scroll_to(0)
    rec.mark("myrule_view")
    await hand.point(page.locator("#myrule"), fx=0.60, fy=0.80, seconds=0.9)    # beside the sentence the buddy points at
    await hand.rest(3.4)
    await reading(5.2, travel=0.9)

    # ---- an official condition that blocks the request ----------------------------------
    await hand.click(page.locator("#back"))
    await page.wait_for_selector("#friends:not([hidden])")
    rec.mark("friends_again")
    await hand.rest(0.8)
    await hand.bring(friend(NEWCOMER))
    await hand.point(friend(NEWCOMER), fx=0.20, fy=0.62, seconds=0.8)           # the card with the "Lv 10 미만" tag
    await hand.rest(1.3)
    await hand.click(friend(NEWCOMER), fx=0.20, fy=0.62)
    await page.wait_for_selector("#tiles-mine .tile")
    await heard("newcomer")
    await hand.rest(0.4)
    await reading(3.2, travel=0.7)
    said = await spoken(page)
    await hand.click(wish(POMPOM), fx=0.90, fy=0.62)
    await page.wait_for_selector("#tray-give .tray-item")
    await answered(page, said)
    await hand.rest(0.8)
    await hand.click(theirs(SNOW), wait=(0.30, 0.45))
    await page.wait_for_selector("#buddy[data-tone=stop]")
    await heard("blocked")
    await hand.rest(0.6)
    await hand.scroll_to(0)
    await reading(3.8, travel=0.8)
    await hand.point(page.locator("#send"), fx=0.84, fy=0.55, seconds=0.7)      # disabled: the request cannot be sent
    rec.mark("blocked_send")
    await hand.rest(2.6)

    # ---- technical demo mode: the same session's record of the 1:N trade ----------------
    await hand.click(page.locator(".tech-link"))
    rec.cut(True)
    await page.wait_for_url("**/tech")
    await page.wait_for_selector("#detail:not([hidden])")
    await page.wait_for_selector("#model .seg")
    await page.wait_for_selector("#recent .recent-row")
    await asyncio.sleep(0.6)
    rec.cut(False)
    rec.mark("tech")
    print("         " + await page.locator("#model-badge").inner_text(), flush=True)
    await hand.point(page.locator("#limits"), fx=0.86, fy=0.5, seconds=0.9)
    await hand.rest(4.6)

    # every trade looked at in this browser session is listed: open the one that was sent
    record = page.locator("#recent .recent-row", has_text="교환 성사").first
    await hand.bring(page.locator("#recent"), place=250, seconds=1.5)
    await hand.point(record, fx=0.90, fy=0.5, seconds=0.9)
    await hand.rest(1.6)
    await hand.click(record, fx=0.90, fy=0.5)
    await page.wait_for_selector('#recent .recent-row[aria-current="true"]:has-text("교환 성사")')
    rec.mark("record")
    print("         " + await page.locator("#flow-lead").inner_text(), flush=True)
    await hand.rest(2.4)

    await hand.bring(page.locator("#sec-voice"), place=TOP + 8, seconds=1.4)
    rec.mark("voice")
    await hand.point(page.locator("#voice"), fx=0.70, fy=0.34, seconds=0.8)
    await hand.rest(5.6)

    # past the profile, wishlist and my-rule sections, down to the eight styles
    await hand.bring(page.locator("#sec-model"), place=TOP + 8, seconds=4.2)
    rec.mark("model")
    rows = page.locator("#sec-model tbody tr")
    print("         " + " | ".join([" ".join((await rows.nth(i).inner_text()).split()) for i in range(await rows.count())]), flush=True)
    await hand.point(rows.nth(0), fx=0.739, fy=0.30, seconds=0.9)                # just past the end of each bar
    await hand.rest(1.6)
    await hand.point(rows.nth(3), fx=0.739, fy=0.30, seconds=1.3)
    await hand.rest(1.6)
    await hand.point(rows.nth(7), fx=0.739, fy=0.30, seconds=1.4)
    await hand.rest(4.6)

    await hand.bring(page.locator("#sec-bayes"), place=TOP + 8, seconds=1.6)
    rec.mark("bayes")
    bars = page.locator("#bayes .bar-row")
    print("         " + " | ".join([" ".join((await bars.nth(i).inner_text()).split()) for i in range(await bars.count())]), flush=True)
    await hand.point(page.locator("#bayes .facts"), fx=0.36, fy=0.92, seconds=0.9)   # "이 교환의 응답: 마음에 들어요!"
    await hand.rest(3.4)
    await hand.scroll(190)
    rec.mark("bayes_history")
    await hand.point(bars.nth(5).locator(".bar-track"), fx=0.94, fy=0.5, seconds=1.0)  # the weight that moved most
    await hand.rest(3.0)
    history = page.locator("#bayes tbody tr").first
    print("         " + " ".join((await history.inner_text()).split()), flush=True)
    await hand.point(page.locator("#bayes h3").nth(1), fx=0.22, fy=0.6, seconds=1.0)   # "응답 기록과 가중치 변화"
    await hand.rest(4.6)
    rec.mark("end")


if __name__ == "__main__":
    asyncio.run(main())
