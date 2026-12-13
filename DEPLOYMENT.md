# Deployment / final demonstration

The release bundles two trained student models in models/ and serves v2
(models/model_v2_interaction.joblib, persona-interaction Logistic Regression)
by default. The release entrypoint checks the SHA-256 of the file it serves and
requires the real ML adapter; a missing file, a hash mismatch or an unknown
release name stops start-up (no fallback to Mock). No API key or LLM is needed.
Use a single worker because personalization is scoped to in-memory browser
sessions, not a persistent production account.

Rollback to the previous model without a code change: set the environment
variable `LIVLY_RELEASE_MODEL=v1` (models/model.joblib) and restart. `/api/meta`
reports which model is answering (`model.release`, `model.name`, `model.version`).

## Local (Windows PowerShell, Python 3.12)

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r backend/requirements.txt -r ml/requirements-runtime.txt
.venv\Scripts\python -m uvicorn backend.release:app --host 127.0.0.1 --port 8000 --workers 1
```

Open http://127.0.0.1:8000. Confirm /api/health is {"status":"ok","mode":"model"}
and that /api/meta shows `"model":{"name":"logistic_interaction","version":"2.0.0","release":"v2",...}`.

Three pages are served by the same process:

| Path | Page |
| --- | --- |
| `/` | General mode: pick a partner, pick items, hear the buddy, decide |
| `/tech` | Technical demo mode: the same analysis opened up (profile, wishlist match, my-rule reading, checks, 8-persona model output, Bayesian weights, line choice, contract JSON) |
| `/classic` | The analysis dashboard from before the UX redesign (tag `v1.0-pre-ux-redesign`), unchanged |

Real-browser check against the running server (needs `pip install playwright`
and an installed Chromium or Edge; on Windows set LIVLY_BROWSER_CHANNEL=msedge,
or CHROMIUM_PATH to msedge.exe). It walks `/classic`, then `/` and `/tech` on a
desktop and a phone viewport:

```powershell
$env:LIVLY_TEST_URL = "http://127.0.0.1:8000"
$env:LIVLY_BROWSER_CHANNEL = "msedge"
.venv\Scripts\python tests/browser_release_smoke.py
```

Partner profiles come from `backend/demo_profiles.json` (synthetic demo
profiles; nothing is connected to the game). Another source can be plugged in
without a code change: `LIVLY_PROFILE_PROVIDER=package.module:callable`, where
the callable returns an object with `source`, `notice`, `viewer_id`,
`get(user_id)` and `all()` (see `backend/profiles.py`). A broken target stops
start-up; it never falls back to the demo profiles silently.

## Docker

```
docker build -t livly-release .
docker run -p 7860:7860 livly-release                         # v2
docker run -p 7860:7860 -e LIVLY_RELEASE_MODEL=v1 livly-release   # previous model
```

The image was not built on the development PC used for the final check (no
Docker there). The same files and the same start command were rehearsed from a
copy of the Dockerfile's COPY list with a runtime-only virtual environment
(qa/final/scripts/06_deploy_mirror.py); the build itself is verified by the
GitHub Actions workflow `.github/workflows/q6-release.yml`.

## Render

Repository owner: merge the release PR (or choose the release branch for a
pre-merge preview). Use the render.yaml Blueprint or create a Python Web
Service with the same build/start commands and Python version. Free plan
may cold-start and lose session data on restart. Open the deployed URL once a
few minutes before a demonstration: it wakes the instance and caches the 33
character frames (6.4 MB; they are served with a one-day cache lifetime). Check
the actual deployed URL before submission. Never use a Mock demo in place of a real model
without clearly labeling it.

Public demo: https://livly-trade-helper.onrender.com (`/`, `/tech`, `/classic`),
a Render free-plan web service built from `main` with the commands in
render.yaml. Checked against that URL on 2026-12-14: /api/health is
{"status":"ok","mode":"model"}; /api/meta reports logistic_interaction 2.0.0
(release v2) with the same model SHA-256 as a local server; the served pages
and scripts are byte-identical to `main` at `cab591d`;
`tests/browser_release_smoke.py` passes against the URL (Edge, desktop and
phone viewports); and the representative 1:N trade, walked on a desktop and a
phone viewport, gives the same lines, 8-persona output and weights as a local
server on the same day. The instance sleeps after 15 minutes without traffic
and takes about a minute to wake.

## Demo sequence

General mode (`/`), then the technical demo mode (`/tech`) in a second tab of
the same browser. The technical tab follows the general tab by itself.

The representative case is a 1:N trade: one SR item for one R and two N items.
Rarity alone does not settle it, so the wish counts, the partner's wishlist and
my-rule, the make-up of the bundle and the eight views all come into play.

1. `/`: point out the "시연용 합성 프로필" label. Choose 하루치: the my-rule
   ("위시템만 받아요! 죄송해요 ㅠㅠ / 레어도는 상관없어요") and the wishlist appear
   without typing anything.
2. From 내 가방 pick 아치에 피는 밤나팔꽃 나무 (SR). From 하루치's bag pick 수상한
   해골 (R), 벽장에 잠든 히나 인형의 머리카락 (N) and 도토리 숲의 작은 나뭇가지 (N).
   The buddy says two sentences: "와, 하루치님이 찾던 나무예요!", then what the
   analysis means: "레어도는 보내는 쪽이 높지만, 받는 쪽엔 판매가 끝난 한정
   아이템도 있어서 생각이 갈릴 수 있겠어요." It is in its thinking pose, not
   cheering, because the eight views are split. Nothing is blocked: the
   official conditions pass and the required my-rule is met. "조금 더 알려 줘"
   names the item behind the sentence (도토리 숲의 작은 나뭇가지 is a limited
   item whose sale has ended; whether it will be sold again is not known) and
   the postage. No score, no ratio, no item-count arithmetic.
3. Send the request. The buddy asks "집사님은 이번 교환이 마음에 드세요?"; answer
   "마음에 들어요!". Choose the partner's reply (demo only) and see the reaction.
4. `/tech` (second tab): the same trade. "캐릭터 대사와 선택 근거" shows why
   that sentence was said: the two differences (rarity on the sending side, a
   limited item whose sale has ended on the receiving side), the views that
   look at each difference first (희귀도 우선형; 획득 난이도 중시형 and 한정판
   수집형), which way those views lean, and that both directions match. The
   8-persona table is split: three lean to accept, four to decline and one is
   close to even. The Bayesian panel shows the weights before and after the
   answer from step 3. Also shown: the raw profile, wishlist matching, my-rule
   clauses and structured rules, rule checks, the contract JSON and the
   recorded TradeResult.
5. Back on `/`, "다른 교환 해 보기": the other direction. Send 바람에 흩날리는
   여행자의 숏헤어 ×2 (the + button) and 스트라이프 현수막·레드, receive 야미
   요요타마 (SR). Both sides are wishlist items: "앗! 서로 갖고 싶었던
   아이템이네요!", followed by "다만 레어도는 받는 쪽이 높아서 생각이 갈릴 수
   있겠어요." A bundle is not good or bad because of its size.
6. Replace 스트라이프 현수막·레드 with 새 떼가 지나가는 낮 하늘. The buddy says
   plainly that 하루치 only takes wishlist items and that one of the chosen
   items is not on the wishlist, highlights that my-rule sentence, and leaves
   the decision to the player.
7. Back to the friend list, choose 새싹집사 (Hom level 8) and pick 스노우 캠프
   폼폼 and 소복이 쌓인 눈: an official condition blocks the request and the
   send button is disabled.
8. `/tech`: the scenario buttons run every case through the same API. The
   first two are the bundle trades above; the fifteen 1:1 cases (mutual
   wishlist, same-rarity rule, exception clause, unreadable my-rule, ambiguous
   wishlist name, official conditions) are unchanged. The my-rule playground
   parses any sentence, including the ones the reader declines to confirm
   ("위시템은 안 받아요", "레어도가 다르면 좋아요").
9. `/classic` is the earlier dashboard, if the previous flow (presets, manual
   input, own-preference panel, reset) needs to be shown.

In step 4 the weights move because, seen from the player's side, the eight
views disagree about this trade. In step 5 they would not: every view agrees
from the player's side, so an answer carries no information there.

The sentences in steps 2 and 5 are the ones for the day of the demonstration:
sale states are read on the day of the request, and the model's output follows
them. The tree's gacha is on sale until 2027-01-29. From the day after, the
eight views no longer split on the trade in step 2, and the buddy names the
same two differences without saying that views may differ (covered by a test
that fixes the date).

Earlier sequence (still valid on `/classic`): confirm the ML model badge, select
the similar-conditions preset, review the 8 persona views, choose the proposal
in the own-preference panel and confirm the weights and count change; reject
another eligible preset; select the official-block and mandatory-rule-block
presets (score gate, disabled feedback); reset the preference state.

## Public-demo boundaries

- Preference state and the outcome history shown in the page belong to the
  browser session (HttpOnly, SameSite=strict cookie). Another visitor never
  sees them, even with the same trade ID. Sessions live in memory: 6 hours of
  inactivity or a restart clears them; at most 256 sessions, and sessions
  without feedback are dropped first.
- Responses carry a Content-Security-Policy (same-origin scripts only),
  X-Frame-Options, X-Content-Type-Options and Referrer-Policy; request bodies
  over 256 KB are refused.
- There is no login, no rate limiting and no persistent storage. The server
  keeps the last 500 outcome events in memory for the optional result sink.
  Treat the deployment as a demonstration, not as a production service.
- The general mode uses the same session cookie. Per browser session the
  server keeps the last 6 proposals in full (that is what `/tech` reads) and
  at most 128 such sessions. `/api/tech/*` only returns the caller's own
  session, the bundled synthetic profiles and the parse of a text the caller
  sent; it exposes no other visitor's data.
- All partner profiles are synthetic demo profiles and are labelled as such in
  the page and in the API (`source.connected_to_game: false`). No request is
  sent to the game or to any other player; the partner's reply in the general
  mode is chosen by the presenter, and inventories do not change after a
  completed trade.
- `/api/game/*` responses are built from a whitelist: no score, weight,
  probability or persona judgement leaves through them. Those are shown only
  in `/tech`, with the note that they are not a real acceptance probability
  and not a validated diagnosis of the player.

Verified on 2026-12-13 with the real v2 model on a local server: unit and
regression suites, all 360 stored scenarios through the service, API checks,
and a real-browser run on desktop and phone viewports in which the preference
buttons were seen to call POST /api/preferences and change the count and the
weights (logs, results and screenshots under qa/final/). Not verified on that
PC: `docker build` and the hosted URL. Check the browser CI on the exact
release tree before deployment.

UX redesign (branch `feature/game-native-trade-experience`), verified on
2026-12-13 with the real v2 model on a local server: both unit suites (88 + 85
tests; the 128 earlier tests pass unmodified) and
`tests/browser_release_smoke.py` in Edge, which walks `/classic`, `/` and
`/tech` on desktop and phone viewports with no console error (screenshots under
qa/ux-redesign/). Not verified on that PC: `node --check` of the new scripts
(no Node there; the scripts ran in the browser), `docker build`, and the hosted
URL. The 360-scenario run and the latency figures were measured before the
redesign; the model files, training code and contract schemas are unchanged.

Final presentation round (branch `fix/final-presentation-quality`), verified on
2026-12-13 with the real v2 model on a local server: both unit suites (88 + 124
tests) and `tests/browser_release_smoke.py` in Edge on desktop and phone
viewports with no console error (screenshots under qa/final-presentation/).
Not verified on that PC: `node --check` of the scripts (no Node there; the
scripts ran in the browser), `docker build`, and the hosted URL. The model
files, training code and contract schemas are unchanged.

Final submission round (branch `fix/final-terminology`), verified on
2026-12-13 with the real v2 model on a local server: both unit suites (88 + 125
tests), `node --check` of the three page scripts, and
`tests/browser_release_smoke.py` in Edge on desktop and phone viewports with no
console error (screenshots under qa/final-submission/). The only change to the
service is wording: wherever a player or a reader of the technical demo sees
the avatar's name, it is now the Korean game term 홈. Internal names
(`hom_level`, the `hom_*` category keys), the contract schemas and the model
files are unchanged. The demo video was recorded at commit `c2fcf18`, tagged
`v2.0-final-submission`, with the scripts in qa/final-submission/video/; the
video file itself is not in the repository. The branch was then merged with
main, which had added the introduction report under report/ and made the same
wording fix, there also in the contract note (contracts/eligibility.md) and in
one source summary of agents/domain_knowledge.json (text listed as evidence;
the frozen models do not read it). Both unit suites and the browser run were
repeated on the merged tree. Not verified on that PC: `docker build` (the CI
workflow builds the image). The hosted URL was checked on 2026-12-14; see
Render above.

No human validity or real acceptance probability is claimed. See
ml/EVALUATION.md for evaluation details.
