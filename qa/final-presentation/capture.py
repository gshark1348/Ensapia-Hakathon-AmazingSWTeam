"""Screenshots of the service as it is now, following one trade from start to finish.

The trade is the representative one: one SR tree for an R and two N (a 1:N bundle) with a
partner who asked for exactly that tree. The same trade is shot in the general mode (what a
player sees) and in the technical demo mode (why the buddy said what it said), on a desktop
and a phone viewport. A few more screens show other situations the buddy handles.

Run against a release server (real v2 model), from the repository root:

    python -m uvicorn backend.release:app --port 8765 --workers 1
    python qa/final-presentation/capture.py                    # bundled Chromium
    LIVLY_BROWSER_CHANNEL=msedge python qa/final-presentation/capture.py

Sale states are read on the day of the run, so the buddy's sentence is the one for that day.
Earlier rounds keep their own screens: qa/final-polish/screenshots, qa/ux-redesign/screenshots
and qa/final/screenshots.

The screens are written next to this file unless LIVLY_SHOT_DIR names another folder, so a
later round can keep its own set without replacing this one:

    LIVLY_SHOT_DIR=qa/final-submission/screenshots python qa/final-presentation/capture.py
"""
import os
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

URL = os.environ.get("LIVLY_TEST_URL", "http://127.0.0.1:8765").rstrip("/")
OUT = Path(os.environ.get("LIVLY_SHOT_DIR") or Path(__file__).parent / "screenshots")
OUT.mkdir(parents=True, exist_ok=True)
VIEWS = (("desktop", {"viewport": {"width": 1280, "height": 800}}),
         ("mobile", {"viewport": {"width": 390, "height": 844}, "device_scale_factor": 2,
                     "is_mobile": True, "has_touch": True}))
PARTNER = "demo-u03"                         # 하루치: "위시템만 받아요! … 레어도는 상관없어요"
TREE = "island_tree/00304"                   # SR, on the partner's wishlist
BUNDLE = ("hom_acc_head/00095",              # R
          "hom_hair_set/00243",              # N
          "island_deco_left_front/00066")    # N, limited and no longer on sale
HAIR = "hom_hair_set/00853"                  # N, on the partner's wishlist (sent twice)
BANNER = "island_ceiling_deco/00486"         # N, on the partner's wishlist
YOYO = "island_rumble/00044"                 # SR, on the player's wishlist
MOCHI = "island_rumble/00036"                # SR, on the partner's wishlist, wished for twice as much as YOYO
SKY = "island_background/00937"              # N, not on the partner's wishlist


def tap(page, side, item):
    tab = page.locator(f"#tab-{side}")
    if tab.is_visible():
        tab.click()
    page.locator(f'#tiles-{side} [data-item="{item}"]').click()


def one_more(page, item):
    page.locator(f'#tray-give [data-item="{item}"] button[aria-label$="하나 늘리기"]').click()


def show_trade(page):
    """Desktop: top of the page. Phone: the trays, which sit below the partner card."""
    if page.locator("#tab-mine").is_visible():
        page.locator("#tray").evaluate("el => el.scrollIntoView({block: 'start'})")
    else:
        page.keyboard.press("Home")


def says(page, text):
    expect(page.locator("#bubble-lines")).to_contain_text(text)


def shot(page, name, **kwargs):
    page.wait_for_timeout(700)          # let the mascot clip and the bubble settle
    page.screenshot(path=str(OUT / f"{name}.png"), **kwargs)
    print("saved", name)


def run(browser, view, options):
    context = browser.new_context(locale="ko-KR", **options)
    errors = []
    page = context.new_page()
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

    # 1. pick a partner  2. their wishlist and my-rule are loaded and read
    page.goto(URL + "/", wait_until="networkidle")
    page.wait_for_selector("[data-partner]")
    shot(page, f"{view}_01_friends")
    page.click(f'[data-partner="{PARTNER}"]')
    page.wait_for_selector("#tiles-mine .tile")
    shot(page, f"{view}_02_partner_profile_loaded")

    # 3. pick items  4. the buddy's advice: 밤나팔꽃 나무 (SR) for 해골 (R) + 히나 인형 머리카락 (N) + 도토리 나뭇가지 (N)
    tap(page, "mine", TREE)
    for item in BUNDLE:
        tap(page, "theirs", item)
    page.wait_for_selector("#tray-receive .tray-item >> nth=2")
    page.wait_for_selector("#send:not([disabled])")
    says(page, "생각이 갈릴 수 있겠어요")
    show_trade(page)
    shot(page, f"{view}_03_bundle_advice")
    page.click("#more-chip")
    page.wait_for_selector("#bubble-more:not([hidden])")
    shot(page, f"{view}_04_bundle_more")

    # 5. the player decides  6. the buddy asks, learns from the answer and reacts to the result
    page.click("#send")
    page.wait_for_selector("[data-answer]")
    shot(page, f"{view}_05_preference_question")
    page.click('[data-answer="like"]')
    page.wait_for_selector('[data-result="completed"]')
    shot(page, f"{view}_06_preference_answer")
    page.click('[data-result="completed"]')
    page.wait_for_selector("#after:not([hidden])")
    shot(page, f"{view}_07_result_reaction")

    # the same trade in the technical demo mode (same browser session, nothing re-run)
    tech = context.new_page()
    tech.on("pageerror", lambda e: errors.append("tech: " + str(e)))
    tech.on("console", lambda m: errors.append("tech: " + m.text) if m.type == "error" else None)
    tech.goto(URL + "/tech", wait_until="networkidle")
    tech.wait_for_selector("#detail:not([hidden])")
    tech.wait_for_selector("#model .seg")
    expect(tech.locator("#voice")).to_contain_text("분석을 한 문장으로 옮긴 근거")
    tech.keyboard.press("Home")
    shot(tech, f"{view}_11_tech_overview")
    # A section taller than the window is scrolled while it is captured, and the sticky
    # top bar would then cover part of it: let the bar scroll away for the section shots.
    tech.locator(".top").evaluate("el => { el.style.position = 'static'; }")
    for number, section in (("12", "voice"), ("13", "myrule"), ("14", "personal"), ("15", "model"), ("16", "bayes")):
        tech.locator(f"#sec-{section}").screenshot(path=str(OUT / f"{view}_{number}_tech_{section}.png"))
        print("saved", f"{view}_{number}_tech_{section}")
    if view == "desktop":
        shot(tech, f"{view}_17_tech_full_page", full_page=True)
    tech.close()

    # other situations: the bundle the other way round (숏헤어 ×2 + 현수막 ×1 for 야미 요요타마 ×1, both sides' wish items)
    page.click("#again")
    tap(page, "mine", HAIR)
    one_more(page, HAIR)
    tap(page, "mine", BANNER)
    tap(page, "theirs", YOYO)
    page.wait_for_selector("#send:not([disabled])")
    says(page, "레어도는 받는 쪽이 높아서")
    show_trade(page)
    shot(page, f"{view}_08_other_direction")
    # … one item the partner did not ask for: the required my-rule is said plainly, before anything else
    page.locator(f'#tray-give [data-item="{BANNER}"] .remove').click()
    tap(page, "mine", SKY)
    page.wait_for_selector("#buddy[data-tone=care]")
    page.keyboard.press("Home")
    shot(page, f"{view}_09_required_myrule_conflict")
    # … a wish item on both sides, where the one the player sends is looked for by far more people
    page.click("#clear")
    tap(page, "mine", MOCHI)
    tap(page, "theirs", YOYO)
    page.wait_for_selector("#send:not([disabled])")
    says(page, "찾는 분이 훨씬 많은 아이템이에요")
    show_trade(page)
    shot(page, f"{view}_18_sends_more_sought")
    # … and an official condition that blocks the request (the partner is below Hom level 10)
    page.click("#back")
    page.click('[data-partner="demo-u08"]')
    page.wait_for_selector("#tiles-mine .tile")
    tap(page, "mine", "livly_all/00416")
    tap(page, "theirs", "island_rug/00039")
    page.wait_for_selector("#buddy[data-tone=stop]")
    page.keyboard.press("Home")
    shot(page, f"{view}_10_official_condition")
    context.close()
    assert not errors, errors


with sync_playwright() as p:
    launch = {"headless": True}
    if os.environ.get("LIVLY_BROWSER_CHANNEL"):
        launch["channel"] = os.environ["LIVLY_BROWSER_CHANNEL"]
    browser = p.chromium.launch(**launch)
    for view, options in VIEWS:
        run(browser, view, options)
    browser.close()
print("done")
