"""Game-native trade experience: profile auto-load, my-rule reading, the buddy's voice and
the general / technical mode split. Run from the repository root:

    python -m unittest discover -s backend/tests -t . -v
"""
import copy
from datetime import datetime
import importlib.util
import json
from pathlib import Path
import re
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from backend import companion, myrules
from backend.analyzers import ModelAnalyzer
from backend.app import create_app
from backend.catalog import load_items
from backend.profiles import DemoProfileProvider, ProfileError, TradeBuilder, resolve_wishlist
from backend.service import TradeService
from backend.sources import STATIC, knowledge_sources, load_knowledge
from backend.tests.test_final_hardening import Personalizer
from contracts import ContractValidator

ROOT = Path(__file__).resolve().parent.parent.parent
V2 = ROOT / "models/model_v2_interaction.joblib"
HAS_ML = V2.exists() and all(importlib.util.find_spec(m) is not None for m in ("numpy", "sklearn", "joblib"))
VALIDATOR = ContractValidator()
ITEMS = load_items()
PROVIDER = DemoProfileProvider()
SCENARIOS = {s["id"]: s for s in PROVIDER.scenarios}
UNIFORM = {f"P{i}": 0.125 for i in range(1, 9)}
# Nothing with these names may leave through /api/game/*.
HIDDEN_KEYS = {"suitability_score", "assessment", "confidence", "risk_level", "weights", "observations", "token",
               "agent_results", "probabilities", "persona_id", "personalization", "analysis", "trade_request",
               "perspectives", "model_view", "official", "personal", "trace", "candidates"}
PERSONA_NAMES = ("희귀도 우선형", "위시 카운트 우선형", "고위시 아이템 보존형", "획득 난이도 중시형", "한정판 수집형",
                 "단일 아이템 가치 중시형", "개인 만족 우선형", "복합 조건 중시형")
# Things the data cannot support: how hard an item is to get, what it is worth, how a trade will end.
UNGROUNDED = ("구하기 어려", "구하기 힘", "구하기 쉽", "얻기 어려", "얻기 힘", "희귀한", "가치가", "값어치", "좋은 교환",
              "나쁜 교환", "받아 줄", "수락할", "거절할", "성사")
PERSONAS = json.loads((ROOT / "agents/personas.json").read_text(encoding="utf-8"))
# The model reads sale states on the day of the request. The representative tree's gacha is on
# sale until 2027-01-29, so the tests on the released model fix the day instead of drifting with it.
DAY = "2026-12-13"


def on(day):
    """The request clock (backend.profiles) fixed at noon KST on that day."""
    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat(f"{day}T12:00:00+09:00").astimezone(tz)
    return mock.patch("backend.profiles.datetime", Fixed)


def kinds(text):
    return [(i["kind"], i["strength"], i["via"]) for i in myrules.parse(text, ITEMS)["interpretations"]]


def walk(value, path=""):
    """Every (path, key-or-string) inside a JSON value."""
    if isinstance(value, dict):
        for key, inner in value.items():
            yield path, key
            yield from walk(inner, f"{path}/{key}")
    elif isinstance(value, list):
        for inner in value:
            yield from walk(inner, path)
    elif isinstance(value, str):
        yield path, value


def payload(scenario_id):
    scenario = SCENARIOS[scenario_id]
    return {"partner_id": scenario["partner_id"], "give": scenario["give"], "receive": scenario["receive"]}


class Flow(unittest.TestCase):
    """One browser session against an app whose model is the small test stand-in."""

    def setUp(self):
        self.app = create_app(analyzer=ModelAnalyzer("fake", Personalizer().analyze))
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

    def post(self, path, body, expect=200, client=None):
        response = (client or self.client).post(path, json=body)
        self.assertEqual(response.status_code, expect, response.text)
        return response.json()

    def advice(self, scenario_id, **kwargs):
        return self.post("/api/game/advice", payload(scenario_id), **kwargs)

    def trace(self, client=None):
        return (client or self.client).get("/api/tech/trace").json()

    def send_and_answer(self, scenario_id, answer):
        advice = self.advice(scenario_id)
        sent = self.post("/api/game/send", {"trade_id": advice["trade_id"]})
        self.assertIsNotNone(sent["ask"], "this request was expected to be followed by the preference question")
        return advice, self.post("/api/game/preference", {"trade_id": advice["trade_id"], "answer": answer})


class MyRuleReading(unittest.TestCase):
    def test_examples_from_the_brief(self):
        self.assertEqual(kinds("같은 레어도끼리 교환해요!"), [("same_rarity", "required", "contract")])
        self.assertEqual(kinds("위시템 우선이에요~"), [("wishlist_only", "preferred", "contract")])
        self.assertEqual(kinds("위시템만 받아요"), [("wishlist_only", "required", "contract")])
        self.assertEqual(kinds("나무는 나무끼리 부탁드려요"), [("group_match", "required", "extension")])
        self.assertEqual(kinds("1:1 교환만 해요"), [("same_quantity", "required", "contract")])

    def test_required_and_preferred_are_read_from_the_wording(self):
        self.assertEqual(kinds("가급적 같은 레어도로 부탁드려요")[0][1], "preferred")
        self.assertEqual(kinds("위시템이면 좋아요")[0][1], "preferred")
        self.assertEqual(kinds("반드시 같은 레어도로!")[0][1], "required")
        self.assertEqual(kinds("같은 레어도만 받아요")[0][1], "required")

    def test_negation_makes_no_rule(self):
        for text in ("레어도는 상관없어요", "같은 레어도 아니어도 돼요"):
            parsed = myrules.parse(text, ITEMS)
            self.assertEqual(parsed["rules"], [], text)
            self.assertEqual([c["status"] for c in parsed["clauses"]], ["no_constraint"], text)

    def test_several_rules_in_one_sentence_and_several_sentences(self):
        self.assertEqual([k[0] for k in kinds("같은 레어도끼리, 1:1 교환만 해요")], ["same_rarity", "same_quantity"])
        parsed = myrules.parse("같은 레어도끼리 교환해요!\n위시템 우선이에요~", ITEMS)
        self.assertEqual([(r["id"], r["kind"], r["strength"]) for r in parsed["rules"]],
                         [("r1", "same_rarity", "required"), ("r2", "wishlist_only", "preferred")])
        self.assertEqual([c["rule_ids"] for c in parsed["clauses"]], [["r1"], ["r2"]])

    def test_exception_is_kept_with_its_rule(self):
        parsed = myrules.parse("같은 레어도끼리 교환해요. 단, 위시템이면 레어도 상관없어요!", ITEMS)
        self.assertEqual([c["status"] for c in parsed["clauses"]], ["parsed", "exception"])
        self.assertEqual(len(parsed["rules"]), 1)
        # The contract cannot say "unless": the rule travels as unparsed and the checker gets the rest.
        self.assertEqual(parsed["rules"][0]["kind"], "unparsed")
        extension = parsed["extensions"]["r1"]
        self.assertEqual((extension["op"], extension["base"]["kind"], extension["unless_wishlist"]),
                         ("contract", "same_rarity", True))

    def test_what_cannot_be_read_stays_unknown(self):
        parsed = myrules.parse("분위기 맞는 아이템이면 환영이에요", ITEMS)
        self.assertEqual([(r["kind"], r["id"] in parsed["extensions"]) for r in parsed["rules"]], [("unparsed", False)])
        self.assertEqual(parsed["summary"]["unresolved_rules"], 1)
        # Half-understood sentences keep the half that was not understood.
        parsed = myrules.parse("나무는 나무끼리, 빠른 진행 원해요", ITEMS)
        self.assertEqual(parsed["clauses"][0]["status"], "partial")
        self.assertEqual([i["via"] for i in parsed["interpretations"]], ["extension", "unresolved"])
        self.assertEqual(parsed["rules"][1]["profile_text"], "빠른 진행 원해요")
        # A relaxing sentence followed by something unread is not "no rule".
        parsed = myrules.parse("레어도는 상관없어요, 분위기 맞는 것만요", ITEMS)
        self.assertEqual([r["kind"] for r in parsed["rules"]], ["unparsed"])
        # A polite tail is not a condition.
        self.assertEqual(kinds("같은 레어도끼리 교환해요, 잘 부탁드려요"), [("same_rarity", "required", "contract")])

    def test_wish_count_wording_is_not_a_wishlist_rule(self):
        parsed = myrules.parse("위시 차이는 5천 이내로 부탁드려요", ITEMS)
        self.assertEqual([(r["kind"], r.get("value")) for r in parsed["rules"]], [("max_wish_gap", 5000)])
        self.assertEqual(myrules.parse("위시 차이 1,000 이하만", ITEMS)["rules"][0]["value"], 1000)

    def test_missing_text_is_unknown_and_empty_text_is_empty(self):
        self.assertEqual(myrules.parse(None, ITEMS)["status"], "not_provided")
        self.assertEqual((myrules.parse("", ITEMS)["status"], myrules.parse("", ITEMS)["rules"]), ("parsed", []))
        builder = TradeBuilder(ITEMS, PROVIDER)
        for scenario in PROVIDER.scenarios:
            request, _, partner, _ = builder.build(scenario["partner_id"], scenario["give"], scenario["receive"])
            VALIDATOR.validate("trade_request", request)
            rules = request["engine_request"]["counterparty"]["rules"]
            self.assertEqual(rules is None, partner["raw"].get("myrule_text") is None, scenario["id"])

    def test_reading_is_deterministic(self):
        text = "같은 레어도끼리 교환해요. 단, 위시템이면 레어도 상관없어요!\n야미템은 안 받아요"
        self.assertEqual(myrules.parse(text, ITEMS), myrules.parse(text, ITEMS))


def confirmed(text):
    """[(kind, strength)] of the rules the reader is sure of; what it left 미확인 is not in here."""
    return [(i["kind"], i["strength"]) for i in myrules.parse(text, ITEMS)["interpretations"] if i["via"] != "unresolved"]


def statuses(text):
    return [c["status"] for c in myrules.parse(text, ITEMS)["clauses"]]


# Wording that names a known topic but says something the contract has no rule for. Before the
# fix the first two became "위시템만 받기" and "같은 희귀도 선호": the opposite of what was written.
NOT_A_RULE = (
    "위시템은 안 받아요", "레어도가 다르면 좋아요",
    "위시템 안 받아요", "위시템은 사양할게요", "위시템은 필요 없어요", "위시리스트에 있는 건 안 받아요",
    "위시템 빼고 다 받아요", "위시템이 아닌 것만 받아요", "위시템 아니면 좋겠어요",
    "다른 레어도끼리 교환해요", "레어도 다른 것끼리 교환 원해요", "같은 레어도는 안 받아요",
    "같은 레어도끼리는 안 해요", "같은 레어도끼리 교환 안 해요", "같은 레어도 선호 안 해요", "같은 레어도 아니면 좋아요",
    "같은 레어도 이상만 받아요", "레어도 높은 것만 받아요", "레어도 같거나 높게 부탁드려요",
    "1:1 교환은 안 해요", "1:2 교환만 해요", "2:1도 가능해요", "SR 1개에 R 2개 받아요",
    "위시 차이 5천 이상만 받아요", "위시 많은 것만 받아요", "위시 수 비슷하게 부탁드려요",
    "같은 레어도 또는 위시템이면 받아요", "같은 레어도이거나 위시템이면 돼요", "나무는 같은 레어도끼리만 해요",
    "나무랑 배경은 안 받아요", "야미템 말고 가챠템만 받아요", "나무는 배경끼리",
    "위시템만 드려요", "위시템 위주로 드려요", "한정템은 안 드려요", "나무는 안 드려요", "같은 레어도로만 드려요",
)
NO_CONSTRAINT = (
    "레어도는 상관없어요", "레어도 무관", "레어도 달라도 괜찮아요", "레어도가 달라도 돼요", "레어도 안 맞춰도 돼요",
    "레어도 맞추지 않아도 돼요", "같은 레어도 아니어도 돼요", "같은 레어도일 필요 없어요", "꼭 같은 레어도일 필요는 없어요",
    "같은 레어도가 필수는 아니에요", "1:1 아니어도 돼요", "수량 안 맞아도 괜찮아요", "수량 무관",
    "같은 수량이 아니어도 괜찮아요", "레어도나 수량은 상관없어요",
    "위시템 아니어도 돼요", "위시템만 받는 건 아니에요", "위시템 우선은 아니에요", "위시템 말고 다른 것도 받아요", "위시 무관",
    "위시 차이는 상관없어요", "위시 차이 안 봐요", "위시 수 안 봐요",
    "나무끼리 아니어도 돼요", "나무는 나무끼리 안 해도 돼요", "야미템도 받아요",
    "아무거나 괜찮아요", "조건 없어요", "마이룰 없어요", "제한 없어요!", "자유롭게 제안 주세요", "뭐든 환영이에요", "다 받아요",
)


class MyRuleAccuracy(unittest.TestCase):
    """The reader must rather leave a sentence 미확인 than confirm a rule that was not written."""

    def test_the_reported_misreadings_are_left_unread(self):
        for text in ("위시템은 안 받아요", "레어도가 다르면 좋아요"):
            parsed = myrules.parse(text, ITEMS)
            self.assertEqual([r["kind"] for r in parsed["rules"]], ["unparsed"], text)
            self.assertEqual((parsed["extensions"], statuses(text)), ({}, ["unparsed"]), text)
            self.assertEqual(parsed["summary"]["unresolved_rules"], 1, text)

    def test_a_known_word_in_an_unknown_sentence_makes_no_rule(self):
        for text in NOT_A_RULE:
            parsed = myrules.parse(text, ITEMS)
            self.assertEqual(confirmed(text), [], text)
            self.assertEqual(parsed["extensions"], {}, text)
            # … and it is not read as "no rule" either: the sentence is kept as 미확인.
            self.assertEqual([r["kind"] for r in parsed["rules"]], ["unparsed"], text)
            self.assertEqual(statuses(text), ["unparsed"], text)

    def test_two_negatives_are_the_rule_itself(self):
        cases = {"레어도가 다르면 안 받아요": "same_rarity", "레어도가 다르면 거절해요": "same_rarity",
                 "레어도 안 맞으면 안 해요": "same_rarity", "같은 레어도 아니면 교환 안 해요": "same_rarity",
                 "1:1이 아니면 안 해요": "same_quantity", "개수 다르면 안 받아요": "same_quantity",
                 "위시템 아니면 안 받아요": "wishlist_only", "위시템 아니면 거절해요": "wishlist_only",
                 "위시템 아닌 건 안 받아요": "wishlist_only", "위시 외에는 안 받아요": "wishlist_only",
                 "위시리스트에 없는 건 안 받아요": "wishlist_only", "위시템 말고는 안 받아요": "wishlist_only",
                 "나무 아니면 안 받아요": "only_group", "나무 말고는 안 받아요": "only_group",
                 "나무만 안 받아요": "forbid_group", "나무 빼고 다 받아요": "forbid_group", "가챠템은 사양해요": "forbid_group"}
        for text, kind in cases.items():
            self.assertEqual(confirmed(text), [(kind, "required")], text)
        self.assertEqual(myrules.parse("위시 차이 5천 이상이면 안 받아요", ITEMS)["rules"][0]["value"], 4999)
        self.assertEqual(myrules.parse("위시 차이 2천 넘으면 죄송해요", ITEMS)["rules"][0]["value"], 2000)

    def test_lifting_a_constraint_makes_no_rule(self):
        for text in NO_CONSTRAINT:
            parsed = myrules.parse(text, ITEMS)
            self.assertEqual((parsed["rules"], statuses(text)), ([], ["no_constraint"]), text)

    def test_required_and_preferred(self):
        cases = {"같은 레어도면 좋겠어요": "preferred", "같은 레어도 선호해요": "preferred", "레어도 같으면 좋겠어요": "preferred",
                 "같은 레어도 필수예요": "required", "레어도는 같아야 해요": "required", "같은 레어도끼리, 필수예요": "required",
                 "가능하면 위시템으로 부탁드려요": "preferred", "꼭 위시템으로 부탁드려요": "required",
                 "위시템은 꼭 받고 싶어요": "preferred",          # a wish, however strong, refuses nothing
                 "위시템만 주세요": "required", "위시템만 부탁드려요": "required", "가급적 위시템만 부탁드려요": "preferred",
                 "위시리스트 참고해 주세요": "preferred", "위시템이면 더 좋아요": "preferred",
                 "1:1 교환 선호해요": "preferred", "수량 맞춰서 교환하고 싶어요": "preferred", "반드시 1:1": "required",
                 "웬만하면 나무는 나무끼리": "preferred"}
        for text, strength in cases.items():
            self.assertEqual([s for _, s in confirmed(text)], [strength], text)
        # An adverb in front covers the list; a cue on one item does not leak to the next.
        self.assertEqual(confirmed("가급적 같은 레어도로, 1:1로 부탁드려요"),
                         [("same_rarity", "preferred"), ("same_quantity", "preferred")])
        self.assertEqual(confirmed("같은 레어도 우선이에요, 1:1로 부탁드려요"),
                         [("same_rarity", "preferred"), ("same_quantity", "required")])
        # "…, 아니어도 괜찮아요" turns the rule before it into a preference.
        for text in ("같은 레어도끼리 교환해요, 아니어도 괜찮아요", "같은 레어도끼리 교환해요. 아니어도 괜찮아요",
                     "같은 레어도 우선이지만 필수는 아니에요", "같은 레어도끼리 교환해요. 레어도 달라도 괜찮아요"):
            self.assertEqual(confirmed(text), [("same_rarity", "preferred")], text)
        self.assertEqual(confirmed("위시템만 받아요. 위시템 아니어도 괜찮아요"), [("wishlist_only", "preferred")])

    def test_compound_sentences(self):
        cases = {"레어도는 상관없지만 수량은 맞춰 주세요": [("same_quantity", "required")],
                 "수량은 상관없고 레어도는 맞춰 주세요": [("same_rarity", "required")],
                 "레어도 상관없이 위시템만 받아요": [("wishlist_only", "required")],
                 "위시템만 받는데 레어도는 안 봐요": [("wishlist_only", "required")],
                 "레어도랑 수량 맞춰 주세요": [("same_rarity", "required"), ("same_quantity", "required")],
                 "같은 레어도끼리, 위시템만 받아요": [("same_rarity", "required"), ("wishlist_only", "required")],
                 "위시템만 받고 야미템은 안 받아요": [("wishlist_only", "required"), ("forbid_group", "required")],
                 "위시템 아니어도 되지만 위시템이면 좋아요": [("wishlist_only", "preferred")],
                 "죄송하지만 위시템만 받아요": [("wishlist_only", "required")],
                 "SR↔SR, R↔R 교환해요": [("group_match", "required"), ("group_match", "required")]}
        for text, expected in cases.items():
            self.assertEqual(confirmed(text), expected, text)
        # The half that was read is kept, the other half stays 미확인 as a rule of its own.
        parsed = myrules.parse("위시템 드릴게요, 같은 레어도로 주세요", ITEMS)
        self.assertEqual([(r["kind"], r["profile_text"]) for r in parsed["rules"]],
                         [("same_rarity", parsed["clauses"][0]["text"]), ("unparsed", "위시템 드릴게요")])
        self.assertEqual(statuses("위시템 드릴게요, 같은 레어도로 주세요"), ["partial"])

    def test_exceptions(self):
        attached = myrules.parse("같은 레어도끼리 교환해요. 위시템은 예외예요", ITEMS)
        self.assertEqual((attached["extensions"]["r1"]["unless_wishlist"], statuses("같은 레어도끼리 교환해요. 위시템은 예외예요")),
                         (True, ["parsed", "exception"]))
        self.assertTrue(myrules.parse("같은 레어도끼리 교환하는데 위시템이면 상관없어요", ITEMS)["extensions"]["r1"]["unless_wishlist"])
        # An exception that says more than "위시템이면 괜찮아요" cannot be evaluated: the rule is not enforced.
        for text in ("1:1 교환만 해요. 단 위시템이면 1:2도 괜찮아요", "위시템만 받아요. 단, 나무는 괜찮아요",
                     "위시템만 받지만 나무는 예외예요", "같은 레어도끼리 교환해요. 단, 나무는 예외",
                     "같은 레어도끼리 교환해요. 판종템은 레어도 상관없어요"):
            parsed = myrules.parse(text, ITEMS)
            self.assertEqual((confirmed(text), parsed["extensions"]), ([], {}), text)
            self.assertTrue(parsed["rules"], text)
        # "예외 없어요" is not an exception.
        for text in ("같은 레어도끼리 교환해요. 위시템도 예외 없어요", "같은 레어도끼리 교환해요. 단, 위시템이어도 예외 없어요"):
            parsed = myrules.parse(text, ITEMS)
            self.assertEqual((confirmed(text), parsed["extensions"], statuses(text)),
                             ([("same_rarity", "required")], {}, ["parsed", "note"]), text)
        # An exception about rarity is not attached to a rule about quantity.
        parsed = myrules.parse("1:1 교환만 해요. 단, 위시템이면 레어도 상관없어요", ITEMS)
        self.assertEqual(([(r["kind"], r["strength"]) for r in parsed["rules"]], parsed["extensions"]),
                         ([("same_quantity", "required")], {}))
        # "단, …" that adds a condition is one more rule; "단, …" about something else changes nothing.
        self.assertEqual(confirmed("위시템 우선이에요. 단, 야미템은 안 받아요"),
                         [("wishlist_only", "preferred"), ("forbid_group", "required")])
        self.assertEqual(confirmed("같은 레어도끼리 교환해요. 단, 수량은 상관없어요"), [("same_rarity", "required")])

    def test_a_sentence_that_widens_what_is_accepted_unsettles_a_ban(self):
        for text in ("위시템만 받아요. 야미템도 받아요", "위시템만 받아요. 다 받아요", "가챠템은 안 받아요. 판종템은 괜찮아요"):
            self.assertEqual(confirmed(text), [], text)
            self.assertEqual(myrules.parse(text, ITEMS)["rules"][0]["kind"], "unparsed", text)
        self.assertEqual(confirmed("위시템 우선이에요. 야미템도 받아요"), [("wishlist_only", "preferred")])
        self.assertEqual(confirmed("같은 레어도끼리 교환해요. 야미템도 받아요"), [("same_rarity", "required")])
        self.assertEqual(confirmed("야미템만 받아요. 야미템도 받아요"), [("only_group", "required")])

    def test_every_reading_fits_the_contract_and_keeps_every_sentence(self):
        samples = NOT_A_RULE + NO_CONSTRAINT + ("위시템만 받고 야미템은 안 받아요", "나무 빼고 다 받아요",
                                                 "같은 레어도끼리 교환해요. 위시템은 예외예요", "위시 차이 5천 이상이면 안 받아요")
        for text in samples:
            parsed = myrules.parse(text, ITEMS)
            for clause in parsed["clauses"]:        # an unread sentence always leaves a rule behind
                self.assertEqual(bool(clause["rule_ids"]), clause["status"] in ("parsed", "partial", "unparsed"), text)
            builder = TradeBuilder(ITEMS, CustomProvider({"myrule_text": text, "wishlist": []}))
            line = lambda item_id: [{"item_id": item_id, "quantity": 1}]
            request, extensions, _, _ = builder.build("you", line("island_tree/00304"), line("island_tree/00313"))
            VALIDATOR.validate("trade_request", request)
            self.assertEqual(set(extensions["rules"]), set(parsed["extensions"]), text)

    def test_an_unread_sentence_is_never_checked_as_its_opposite(self):
        service = TradeService()

        def outcome(text, give):
            partner = {"myrule_text": text, "wishlist": [{"item_id": "island_background/00918"}]}
            builder = TradeBuilder(ITEMS, CustomProvider(partner))
            line = lambda item_id: [{"item_id": item_id, "quantity": 1}]
            request, extensions, _, _ = builder.build("you", line(give), line("island_tree/00313"))
            view = service.analyze(request, extensions)
            return [c["status"] for c in view["personal"]["checks"]], view["analysis"]["rule_conflicts"]

        # "위시템은 안 받아요" used to be checked as "위시템만 받아요": an item off the wishlist was
        # reported as breaking a required rule, and a wishlist item as welcome.
        for give in ("island_tree/00304", "island_background/00918"):
            self.assertEqual(outcome("위시템은 안 받아요", give), (["unknown"], []), give)
            self.assertEqual(outcome("레어도가 다르면 좋아요", give), (["unknown"], []), give)
        # The rule that IS written is still checked.
        self.assertEqual(outcome("위시템만 받아요", "island_tree/00304")[0], ["fail"])
        self.assertEqual(outcome("위시템 아니면 안 받아요", "island_background/00918")[0], ["pass"])


class WishlistMatching(unittest.TestCase):
    def test_id_then_exact_name_then_single_fragment(self):
        name = ITEMS["island_tree/00304"]["name_ko"]
        resolved = resolve_wishlist([{"item_id": "island_tree/00229"}, {"name": name}, name[:-2]], ITEMS)
        self.assertEqual([e["method"] for e in resolved["entries"]][:2], ["item_id", "exact_name"])
        self.assertEqual(resolved["item_ids"][:2], ["island_tree/00229", "island_tree/00304"])

    def test_ambiguous_and_unknown_names_are_never_chosen(self):
        partner = TradeBuilder(ITEMS, PROVIDER).loaded("demo-u03")["wishlist"]
        ambiguous = [e for e in partner["entries"] if e["status"] == "ambiguous"]
        self.assertEqual(len(ambiguous), 1)
        self.assertGreater(len(ambiguous[0]["candidates"]), 1)
        self.assertIsNone(ambiguous[0]["item_id"])
        self.assertFalse(set(ambiguous[0]["candidates"]) & set(partner["item_ids"]))
        self.assertEqual(set(partner["uncertain"]), set(ambiguous[0]["candidates"]))
        missing = resolve_wishlist([{"name": "무지개 솜사탕 나무"}, {"item_id": "nope/0"}], ITEMS)
        self.assertEqual((missing["item_ids"], missing["summary"]["not_found"]), ([], 2))

    def test_no_wishlist_is_unknown_not_empty(self):
        self.assertEqual((resolve_wishlist(None, ITEMS)["known"], resolve_wishlist(None, ITEMS)["item_ids"]), (False, None))
        self.assertEqual(resolve_wishlist([], ITEMS)["item_ids"], [])


class CustomProvider:
    """A tiny profile source, to reach cases the bundled demo profiles do not contain."""
    source = {"kind": "synthetic_test", "connected_to_game": False}
    notice = "test"
    viewer_id = "me"

    def __init__(self, partner):
        base = {"hom_level": 20, "transfer_id_registered": True, "gp_balance": 500, "not_tradeable": []}
        self.profiles = {
            "me": {**base, "user_id": "me", "nickname": "나", "friends": ["you"], "myrule_text": "", "wishlist": [],
                   "inventory": {"hom_acc_lefthand/00151": 2, "island_background/00918": 2, "island_tree/00304": 2}},
            "you": {**base, "user_id": "you", "nickname": "너", "friends": ["me"],
                    "inventory": {"island_background/00930": 2, "island_tree/00313": 2}, **partner}}

    def get(self, user_id):
        return self.profiles.get(user_id)

    def all(self):
        return list(self.profiles.values())


class ExtendedChecks(unittest.TestCase):
    """Rules the contract cannot express are decided by the existing rule checker."""

    service = TradeService()

    def check(self, partner, give, receive, extensions=True):
        builder = TradeBuilder(ITEMS, CustomProvider(partner))
        request, ext, _, _ = builder.build("you", [{"item_id": give, "quantity": 1}], [{"item_id": receive, "quantity": 1}])
        view = self.service.analyze(request, ext if extensions else None)
        return view, view["personal"]["checks"][0]

    def test_tree_for_tree(self):
        rule = {"myrule_text": "나무는 나무끼리 부탁드려요", "wishlist": []}
        view, check = self.check(rule, "island_tree/00304", "island_tree/00313")
        self.assertEqual(check["status"], "pass")
        view, check = self.check(rule, "island_background/00918", "island_tree/00313")
        self.assertEqual((check["status"], view["personal"]["status"]), ("fail", "required_mismatch"))
        self.assertTrue(view["analysis"]["rule_conflicts"])          # same road as any required my-rule
        view, check = self.check(rule, "island_background/00918", "island_background/00930")
        self.assertEqual(check["status"], "not_applicable")           # no tree on either side
        self.assertEqual(view["analysis"]["rule_conflicts"], [])

    def test_without_extensions_the_existing_behaviour_is_unchanged(self):
        rule = {"myrule_text": "나무는 나무끼리 부탁드려요", "wishlist": []}
        view, check = self.check(rule, "island_background/00918", "island_tree/00313", extensions=False)
        self.assertEqual((check["status"], check["code"]), ("unknown", "unparsed"))
        self.assertEqual(view["analysis"]["rule_conflicts"], [])

    def test_exception_relaxes_only_wishlist_items(self):
        text = "같은 레어도끼리 교환해요. 단, 위시템이면 레어도 상관없어요!"
        tree, back = ITEMS["island_tree/00313"], ITEMS["island_background/00918"]
        self.assertNotEqual(tree["rarity"], back["rarity"], "fixture must differ in rarity")
        _, check = self.check({"myrule_text": text, "wishlist": [{"item_id": "island_background/00918"}]},
                              "island_background/00918", "island_tree/00313")
        self.assertEqual((check["status"], check["details"]["exception_applied"]), ("pass", True))
        view, check = self.check({"myrule_text": text, "wishlist": []}, "island_background/00918", "island_tree/00313")
        self.assertEqual((check["status"], view["personal"]["status"]), ("fail", "required_mismatch"))

    def test_ambiguous_wishlist_name_is_unknown_not_a_violation(self):
        partner = {"myrule_text": "위시템만 받아요", "wishlist": [{"name": "티켓 레플리카"}]}
        view, check = self.check(partner, "hom_acc_lefthand/00151", "island_tree/00313")
        self.assertEqual(check["status"], "unknown")
        self.assertTrue(check["details"]["wishlist_ambiguous"])
        self.assertEqual(view["analysis"]["rule_conflicts"], [])
        view, check = self.check(partner, "island_background/00918", "island_tree/00313")   # not a candidate at all
        self.assertEqual((check["status"], view["personal"]["status"]), ("fail", "required_mismatch"))

    def test_items_must_come_from_the_owners_bag(self):
        builder = TradeBuilder(ITEMS, PROVIDER)
        line = lambda item_id: [{"item_id": item_id, "quantity": 1}]
        with self.assertRaises(ProfileError):
            builder.build("demo-u01", line("island_tree/00229"), line("island_tree/00229"))      # not mine
        with self.assertRaises(ProfileError):
            builder.build("demo-me", line("island_tree/00304"), line("island_tree/00299"))       # myself
        with self.assertRaises(ProfileError):
            builder.build("nobody", line("island_tree/00304"), line("island_tree/00229"))


class GeneralMode(Flow):
    def test_pages(self):
        home = self.client.get("/").text
        self.assertIn("교환 도우미", home)
        self.assertIn("play.js", home)
        self.assertIn("기술 데모 모드", self.client.get("/tech").text)
        self.assertIn("mode-badge", self.client.get("/classic").text)          # the earlier dashboard is kept
        for path in ("/play.js", "/play.css", "/tech.js", "/tech.css", "/app.js"):
            self.assertEqual(self.client.get(path).status_code, 200, path)
        # The general screen has no place for scores, weights or persona reports.
        for path in ("/", "/play.js"):
            text = self.client.get(path).text
            for word in ("적합도", "가중치", "페르소나", "수락 확률", "성사 가능성", "suitability", "weights"):
                self.assertNotIn(word, text, f"{word} in {path}")

    def test_profiles_are_marked_as_synthetic(self):
        boot = self.client.get("/api/game/bootstrap").json()
        self.assertIn("합성", boot["notice"])
        self.assertIn("실제 게임 이용자", boot["notice"])
        self.assertEqual((boot["source"]["kind"], boot["source"]["connected_to_game"]), ("synthetic_demo", False))
        self.assertEqual(len(boot["partners"]), 9)
        self.assertNotIn(boot["me"]["user_id"], [p["user_id"] for p in boot["partners"]])
        detail = self.client.get("/api/game/partners/demo-u01").json()
        self.assertEqual(detail["partner"]["myrule"]["text"], "같은 레어도끼리 교환해요!\n위시템 우선이에요~")
        self.assertTrue(all(i["item_id"] in ITEMS for i in detail["partner"]["inventory"]))
        self.assertEqual(self.client.get("/api/game/partners/nobody").status_code, 404)

    def test_partner_and_items_are_all_the_user_gives(self):
        advice = self.advice("mutual_wish")
        self.assertEqual(set(payload("mutual_wish")), {"partner_id", "give", "receive"})
        trade = self.trace()["trade"]
        request, raw = trade["trade_request"], trade["profile"]["partner_raw"]
        VALIDATOR.validate("trade_request", request)
        self.assertEqual(request["trade_id"], advice["trade_id"])
        counterparty = request["engine_request"]["counterparty"]
        self.assertEqual(request["counterparty_rules_text"], raw["myrule_text"])
        self.assertEqual([(r["kind"], r["strength"]) for r in counterparty["rules"]],
                         [("same_rarity", "required"), ("wishlist_only", "preferred")])
        self.assertEqual(counterparty["wishlist"], trade["wishlist"]["partner"]["item_ids"])
        self.assertEqual(len(counterparty["wishlist"]), len(raw["wishlist"]))      # every entry was matched
        self.assertEqual(counterparty["inventory"], raw["inventory"])
        self.assertEqual(counterparty["hom_level"], raw["hom_level"])
        self.assertEqual(request["engine_request"]["profile_origin"], "synthetic")
        self.assertEqual(request["engine_request"]["are_friends"], True)

    def test_another_partner_gives_another_result(self):
        give = [{"item_id": "hom_makeup_eye/00679", "quantity": 1}]
        seen = {}
        for partner, receive in (("demo-u01", "island_tree/00316"), ("demo-u07", "island_tree/00296"),
                                 ("demo-u05", "island_background/00915")):
            advice = self.post("/api/game/advice", {"partner_id": partner, "give": give,
                                                    "receive": [{"item_id": receive, "quantity": 1}]})
            trade = self.trace()["trade"]
            seen[partner] = (advice["companion"]["topic"], tuple(advice["companion"]["lines"]),
                             json.dumps(trade["trade_request"]["engine_request"]["counterparty"]["rules"], sort_keys=True),
                             tuple(trade["trade_request"]["engine_request"]["counterparty"]["wishlist"]))
        self.assertEqual(seen["demo-u01"][0], "required_conflict")
        self.assertEqual(seen["demo-u07"][0], "partner_wish")           # the exception applies to a wishlist item
        self.assertEqual(len({v[1] for v in seen.values()}), 3)
        self.assertEqual(len({v[2] for v in seen.values()}), 3)
        self.assertEqual(len({v[3] for v in seen.values()}), 3)

    def test_required_and_preferred_are_told_apart(self):
        required = self.advice("rarity_conflict")
        trade = self.trace()["trade"]
        self.assertEqual((required["companion"]["topic"], required["companion"]["tone"]), ("required_conflict", "care"))
        self.assertEqual(trade["personal"]["status"], "required_mismatch")
        self.assertEqual(trade["analysis"]["suitability_score"], 0)
        self.assertTrue(required["can_send"])                             # the player still decides
        self.assertEqual(required["companion"]["highlight_rules"], ["r1"])
        preferred = self.advice("preferred_mismatch")
        trade = self.trace()["trade"]
        self.assertEqual(preferred["companion"]["topic"], "preferred_mismatch")
        self.assertEqual(trade["personal"]["status"], "preference_mismatch")
        self.assertEqual(trade["analysis"]["rule_conflicts"], [])
        self.assertNotEqual(trade["analysis"]["suitability_score"], 0)

    def test_unreadable_myrule_is_not_applied(self):
        self.advice("unparsed_rule")
        trade = self.trace()["trade"]
        unknown = [c for c in trade["personal"]["checks"] if c["code"] == "unparsed" and not c["details"].get("extension")]
        self.assertTrue(unknown)
        self.assertEqual({c["status"] for c in unknown}, {"unknown"})
        self.assertEqual(trade["analysis"]["rule_conflicts"], [])
        self.assertGreater(trade["myrule"]["summary"]["unresolved_rules"], 0)
        detail = self.client.get("/api/game/partners/demo-u06").json()["partner"]
        self.assertIn(False, [c["understood"] for c in detail["myrule"]["clauses"]])

    def test_official_violation_blocks_the_request(self):
        for scenario in ("single_copy", "low_level", "not_friends"):
            with self.subTest(scenario=scenario):
                advice = self.advice(scenario)
                trade = self.trace()["trade"]
                self.assertEqual((advice["companion"]["topic"], advice["can_send"]), ("official_fail", False))
                self.assertEqual(trade["official"]["status"], "blocked")
                self.assertEqual(trade["analysis"]["suitability_score"], 0)
                self.post("/api/game/send", {"trade_id": advice["trade_id"]}, expect=409)
                self.assertEqual(trade["results"], [])

    def test_nothing_numeric_or_technical_reaches_the_general_screen(self):
        bodies = [self.client.get("/api/game/bootstrap").json(), self.client.get("/api/game/partners/demo-u03").json()]
        spoken = []
        for scenario, answer in (("wish_gap", "like"), ("info_scarce", None), ("tree_for_tree", "dislike"),
                                 ("rarity_conflict", None), ("low_level", None)):
            advice = self.advice(scenario)
            bodies.append(advice)
            spoken += advice["companion"]["lines"] + advice["companion"]["more"]
            if not advice["can_send"]:
                continue
            sent = self.post("/api/game/send", {"trade_id": advice["trade_id"]})
            bodies.append(sent)
            if sent["ask"] and answer:
                bodies.append(self.post("/api/game/preference", {"trade_id": advice["trade_id"], "answer": answer}))
            bodies.append(self.post("/api/game/result", {"trade_id": advice["trade_id"], "result": "completed"}))
        for body in bodies:
            keys = {key for _, key in walk(body)}
            self.assertFalse(keys & HIDDEN_KEYS, keys & HIDDEN_KEYS)
            for part in ("companion", "ask"):
                spoken += (body.get(part) or {}).get("lines", [])
        self.assertGreater(len(spoken), 12)
        for line in spoken:
            for word in companion.FORBIDDEN + PERSONA_NAMES:
                self.assertNotIn(word, line)
            self.assertIsNone(re.search(r"\d+\s*(점|퍼센트)|0\.\d", line), line)

    def test_both_modes_show_one_analysis(self):
        for scenario in ("mutual_wish", "tree_conflict", "exception_applies", "info_scarce"):
            with self.subTest(scenario=scenario):
                advice = self.advice(scenario)
                trace = self.trace()
                trade = trace["trade"]
                self.assertEqual(trade["trade_id"], advice["trade_id"])
                spoken = trade["companion"]["spoken"]
                self.assertEqual({k: spoken[k] for k in advice["companion"]}, advice["companion"])
                self.assertEqual(trade["companion"]["trace"]["can_send"], advice["can_send"])
                # Running the pipeline again on what the technical mode shows gives the same analysis.
                again = self.app.state.service.analyze(copy.deepcopy(trade["trade_request"]), trade["extensions"])
                self.assertEqual(again["analysis"], trade["analysis"])
                self.assertEqual(again["personal"], trade["personal"])
                self.assertEqual(again["official"], trade["official"])
                self.assertTrue(any(c["spoken"] for c in trade["companion"]["trace"]["candidates"]))
        self.assertEqual(len(trace["trades"]), 4)
        self.assertEqual(len(trace["limits"]), 4)

    def test_explicit_answers_are_learned_and_unsure_is_not(self):
        advice, answered = self.send_and_answer("wish_gap", "like")
        self.assertTrue(answered["learned"])
        personal = self.trace()["trade"]["personalization"]
        self.assertEqual(personal["at_analysis"]["weights"], UNIFORM)
        self.assertEqual(personal["current"]["observations"], 1)
        self.assertNotEqual(personal["current"]["weights"], UNIFORM)
        self.assertEqual((personal["history"][0]["decision"], personal["history"][0]["updated"]), ("accept", True))
        learned = personal["current"]["weights"]
        self.post("/api/game/preference", {"trade_id": advice["trade_id"], "answer": "like"}, expect=409)   # once
        # the next request is not followed by a question, the one after is
        skipped = self.advice("info_scarce")
        self.assertIsNone(self.post("/api/game/send", {"trade_id": skipped["trade_id"]})["ask"])
        _, unsure = self.send_and_answer("tree_for_tree", "unsure")
        self.assertFalse(unsure["learned"])
        personal = self.trace()["trade"]["personalization"]
        self.assertEqual(personal["current"]["observations"], 1)
        self.assertEqual(personal["current"]["weights"], learned)
        self.assertEqual((personal["history"][-1]["decision"], personal["history"][-1]["updated"]), (None, False))

    def test_dislike_is_learned_as_reject(self):
        _, answered = self.send_and_answer("wish_gap", "dislike")
        self.assertTrue(answered["learned"])
        history = self.trace()["trade"]["personalization"]["history"]
        self.assertEqual(history[0]["decision"], "reject")
        self.assertNotEqual(history[0]["weights_after"], history[0]["weights_before"])
        self.post("/api/game/preference", {"trade_id": "game-unknown", "answer": "like"}, expect=409)

    def test_violating_proposals_are_never_asked_about(self):
        advice = self.advice("rarity_conflict")
        sent = self.post("/api/game/send", {"trade_id": advice["trade_id"]})
        self.assertIsNone(sent["ask"])
        personal = self.trace()["trade"]["personalization"]
        self.assertFalse(personal["at_analysis"]["eligible"])
        self.assertIn("취향 학습에서 제외", personal["ask"]["reason"])
        self.post("/api/game/preference", {"trade_id": advice["trade_id"], "answer": "like"}, expect=409)
        self.assertEqual(personal["current"]["observations"], 0)

    def test_result_is_recorded_and_kept_apart_from_preference(self):
        advice = self.advice("tree_for_tree")
        self.post("/api/game/result", {"trade_id": advice["trade_id"], "result": "completed"}, expect=409)   # not sent yet
        self.post("/api/game/send", {"trade_id": advice["trade_id"]})
        self.post("/api/game/send", {"trade_id": advice["trade_id"]}, expect=409)                           # only once
        done = self.post("/api/game/result", {"trade_id": advice["trade_id"], "result": "rejected"})
        self.assertEqual(done["status"], "rejected")
        trade = self.trace()["trade"]
        results = [r["trade_result"] for r in trade["results"]]
        self.assertEqual([r["result"] for r in results], ["pending", "rejected"])
        for result in results:
            VALIDATOR.validate("trade_result", result)
            self.assertTrue(result["is_simulated"])
            self.assertEqual(result["previous_suitability_score"], trade["analysis"]["suitability_score"])
        self.assertEqual(trade["personalization"]["current"]["observations"], 0)     # the outcome teaches nothing
        self.post("/api/game/result", {"trade_id": advice["trade_id"], "result": "done"}, expect=422)

    def test_bad_requests_are_refused(self):
        line = lambda item_id, quantity=1: [{"item_id": item_id, "quantity": quantity}]
        bad = [{"partner_id": "nobody", "give": line("island_tree/00304"), "receive": line("island_tree/00229")},
               {"partner_id": "demo-u01", "give": line("island_tree/00229"), "receive": line("island_tree/00229")},
               {"partner_id": "demo-u01", "give": [], "receive": line("island_tree/00229")},
               {"partner_id": "demo-u01", "give": line("island_tree/00304", 0), "receive": line("island_tree/00229")},
               {"partner_id": "demo-u01", "give": line("island_tree/00304"), "receive": line("not/real")}]
        for body in bad:
            self.post("/api/game/advice", body, expect=422)
        self.assertFalse(self.trace()["available"])
        self.post("/api/game/send", {"trade_id": "game-000000000000"}, expect=409)

    def test_sessions_do_not_see_each_other(self):
        self.advice("mutual_wish")
        with TestClient(self.app) as other:
            self.assertFalse(self.trace(other)["available"])
        self.assertTrue(self.trace()["available"])

    def test_an_older_draft_cannot_be_sent(self):
        first = self.advice("mutual_wish")
        self.advice("tree_for_tree")
        self.post("/api/game/send", {"trade_id": first["trade_id"]}, expect=409)


INTERJECTION = re.compile(rf"^({'|'.join(companion.INTERJECTIONS)})[!?,]\s*")


def one_sentence(line):
    """A leading "앗!" belongs to its sentence; anything after another full stop is a second one."""
    return re.search(r"[.!?~]\s+\S", INTERJECTION.sub("", line)) is None


class BuddyVoice(Flow):
    def test_templates_never_judge_score_or_decide(self):
        lines = companion.all_templates()
        self.assertGreater(len(lines), 80)
        for line in lines:
            for word in companion.FORBIDDEN + PERSONA_NAMES:
                self.assertNotIn(word, line)

    def test_the_buddy_talks_like_a_friend_not_like_a_report(self):
        lines = companion.all_templates()
        for line in lines:
            for word in companion.STIFF:
                self.assertNotIn(word, line)
            self.assertTrue(one_sentence(line), line)
        # The two lines the team asked for, as written.
        self.assertIn("앗! 서로 갖고 싶었던 아이템이네요!", companion.TOPIC_LINES["mutual_wish"][0])
        asked = {companion.ask_line(seed)["lines"][0] for seed in map(str, range(20))}
        self.assertIn("집사님은 이번 교환이 마음에 드세요?", asked)
        self.assertTrue(all(line.endswith("집사님은 이번 교환이 마음에 드세요?") for line in asked), asked)

    def test_the_buddy_is_neither_noisy_nor_childish(self):
        lines = companion.all_templates()
        for line in lines:
            body = INTERJECTION.sub("", line)
            self.assertLessEqual(body.count("!"), 1, line)                 # one exclamation at most
            self.assertIsNone(INTERJECTION.match(body), line)              # … and one interjection at most
            self.assertIsNone(re.search(r"!!|\?\?|~|ㅋ|ㅎ|ㅠ|ㅜ|♡|♥", line), line)
            self.assertIsNone(re.search(r"(해용|했당|이당|예용|쪄요|뿅|쿵야|데헷|용~)", line), line)
        loud = [line for line in lines if INTERJECTION.match(line)]
        self.assertLess(len(loud), len(lines) / 3, "interjections are for the moments that earn them")
        for scenario in SCENARIOS:                # never two interjections in one speech bubble
            spoken = self.advice(scenario)["companion"]["lines"]
            self.assertLessEqual(sum(bool(INTERJECTION.match(line)) for line in spoken), 1, spoken)

    def test_violations_are_said_plainly(self):
        # Official conditions: the first sentence says what cannot be done.
        blocked = ("수 없어요", "수 없는", "모자라요", "까지예요", "끝났어요", "되어야", "등록해야")
        for key, lines in companion.OFFICIAL_LINES.items():
            self.assertTrue(any(word in lines[0] for word in blocked), (key, lines[0]))
        # Required my-rules: who asked for it, that it is their written rule, and what is off now.
        for table in (companion.REQUIRED_LINES, companion.REQUIRED_SOME, companion.REQUIRED_EXCEPTION):
            for kind, line in table.items():
                self.assertIn("{nick}님", line, kind)
                self.assertIn("적어 ", line, kind)
                self.assertTrue(one_sentence(line), line)
        seen = {}
        for scenario in ("rarity_conflict", "tree_conflict", "wishlist_only_conflict", "gap_rule_conflict",
                         "exception_not_met", "single_copy", "low_level", "not_friends"):
            advice = self.advice(scenario)
            seen[scenario] = advice["companion"]["lines"][0]
            nick = TradeBuilder(ITEMS, PROVIDER).loaded(SCENARIOS[scenario]["partner_id"])["nickname"]
            if scenario != "single_copy":         # that one is about the player's own item
                self.assertIn(f"{nick}님", seen[scenario])
        self.assertIn("레어도가 서로 달라요", seen["rarity_conflict"])
        self.assertIn("지금 고른 아이템은 위시리스트에 없어요", seen["wishlist_only_conflict"])
        self.assertIn("5,000", seen["gap_rule_conflict"])
        self.assertIn("짝이 맞지 않아요", seen["tree_conflict"])
        for scenario in ("single_copy", "low_level", "not_friends"):
            self.assertIn("수 없어요", seen[scenario])
            self.assertFalse(self.advice(scenario)["can_send"])

    def test_the_avatar_goes_by_its_korean_game_name(self):
        # The Korean game writes the avatar as 홈 (official help: "홈 레벨 10 이상"); 호무 is the
        # Japanese reading. Nothing a user sees may carry the old word: the screens, what the buddy
        # says, the rule checks and the evidence list, which is read from the community-knowledge file.
        old = "호무"
        self.assertIn("홈 레벨이 아직 10이 안 돼서", self.advice("low_level")["companion"]["lines"][0])
        for page in ("play.html", "play.js", "tech.html", "tech.js", "index.html", "app.js"):
            self.assertNotIn(old, (ROOT / "frontend" / page).read_text(encoding="utf-8"), page)
        bodies = [self.client.get(path).json() for path in
                  ("/api/game/bootstrap", "/api/game/partners/demo-u08", "/api/tech/profiles", "/api/presets")]
        for scenario in SCENARIOS:
            bodies.append(self.advice(scenario))
            bodies.append(self.trace())
        for preset in self.client.get("/api/presets").json()["presets"]:     # the earlier dashboard (/classic)
            bodies.append(self.post("/api/analyze", preset["trade_request"]))
        for body in bodies:
            self.assertNotIn(old, json.dumps(body, ensure_ascii=False))
        for table in (companion.OFFICIAL_LINES, companion.INTRO_LINES):
            self.assertNotIn(old, json.dumps([lines for lines in table.values()], ensure_ascii=False))
        self.assertNotIn(old, json.dumps({**STATIC, **knowledge_sources(load_knowledge())}, ensure_ascii=False))

    def test_a_bundle_is_not_blamed_as_a_whole(self):
        # Two wishlist items and one that is not: only "one of them" breaks "위시템만 받아요".
        mixed = {"partner_id": "demo-u03",
                 "give": [{"item_id": "hom_hair_set/00853", "quantity": 2},
                          {"item_id": "island_background/00937", "quantity": 1}],
                 "receive": [{"item_id": "island_rumble/00044", "quantity": 1}]}
        spoken = self.post("/api/game/advice", mixed)["companion"]
        self.assertEqual(spoken["topic"], "required_conflict")
        self.assertIn("하루치님은 위시템만 받는다고 적어 두셨는데", spoken["lines"][0])
        self.assertIn("지금 고른 아이템 중에 위시리스트에 없는 게 있어요", spoken["lines"][0])
        self.assertLessEqual(len(spoken["lines"]), 2)

    def test_advice_is_at_most_two_sentences_and_fits_the_situation(self):
        topics = {}
        for scenario in SCENARIOS:
            advice = self.advice(scenario)["companion"]
            topics[scenario] = advice["topic"]
            self.assertTrue(1 <= len(advice["lines"]) <= 2, advice["lines"])
            for line in advice["lines"]:
                self.assertTrue(one_sentence(line), f"more than one sentence: {line}")
            self.assertIn(advice["base"], {"idle", "thinking", "waiting", "working", "error", "sleep"})
            self.assertIn(advice["play"], {None, "greet", "jump", "success", "surprise"})
        for scenario in ("rarity_conflict", "tree_conflict", "wishlist_only_conflict", "gap_rule_conflict", "exception_not_met"):
            self.assertEqual(topics[scenario], "required_conflict", scenario)
        for scenario in ("single_copy", "low_level", "not_friends"):
            self.assertEqual(topics[scenario], "official_fail", scenario)
        self.assertEqual(topics["mutual_wish"], "mutual_wish")
        self.assertEqual(topics["preferred_mismatch"], "preferred_mismatch")
        self.assertEqual(topics["exception_applies"], "partner_wish")
        self.assertGreaterEqual(len(set(topics.values())), 6)

    def test_result_reaction_depends_on_outcome_and_situation(self):
        seen = {}
        for scenario in ("tree_for_tree", "rarity_conflict"):
            for outcome in ("completed", "rejected", "expired", "cancelled"):
                advice = self.advice(scenario)
                self.post("/api/game/send", {"trade_id": advice["trade_id"]})
                seen[scenario, outcome] = tuple(self.post(
                    "/api/game/result", {"trade_id": advice["trade_id"], "result": outcome})["companion"]["lines"])
        for scenario in ("tree_for_tree", "rarity_conflict"):
            self.assertEqual(len({seen[scenario, o] for o in ("completed", "rejected", "expired", "cancelled")}), 4)
        for outcome in ("completed", "rejected"):       # the same outcome reads differently after a my-rule conflict
            self.assertNotEqual(seen["tree_for_tree", outcome], seen["rarity_conflict", outcome])

    def test_question_cadence(self):
        ask = lambda **kw: companion.ask_policy(**{"eligible": True, "enabled": True, "already_answered": False,
                                                   "answers": 0, "sends_since_ask": 0, "asked_before": False, **kw})[0]
        self.assertTrue(ask())
        self.assertFalse(ask(asked_before=True, sends_since_ask=0))
        self.assertTrue(ask(asked_before=True, sends_since_ask=1))
        self.assertFalse(ask(asked_before=True, sends_since_ask=1, answers=3))     # less often once it knows more
        self.assertTrue(ask(asked_before=True, sends_since_ask=2, answers=3))
        self.assertFalse(ask(eligible=False))
        self.assertFalse(ask(enabled=False))
        self.assertFalse(ask(already_answered=True))
        self.assertEqual([label for _, label in companion.ASK_OPTIONS],
                         ["마음에 들어요!", "제 취향은 아니에요.", "아직 잘 모르겠어요."])

    def test_taste_is_only_mentioned_with_enough_answers(self):
        feedback = lambda *answers: [{"answer": a, "updated": a != "unsure"} for a in answers]
        personal = {"observations": 3, "eligible": True, "assessment": "favorable"}
        self.assertIsNone(companion.taste_hint(personal, feedback("like", "like"))["hint"])
        self.assertIsNone(companion.taste_hint(personal, feedback("like", "unsure", "unsure", "unsure"))["hint"])
        self.assertIsNone(companion.taste_hint(None, feedback("like", "like", "like"))["hint"])
        self.assertIsNone(companion.taste_hint(personal, feedback("dislike", "dislike", "like"))["hint"])   # mixed signals
        self.assertIsNone(companion.taste_hint({**personal, "eligible": False}, feedback("like", "like", "like"))["hint"])
        self.assertEqual(companion.taste_hint(personal, feedback("like", "like", "like"))["hint"], "like")
        # Even then it is a question back to the player, never a statement about their taste.
        for line in companion.TASTE_ASIDES.values():
            self.assertTrue(line.rstrip().endswith("?"), line)

    def test_every_second_sentence_is_one_sentence(self):
        asides = (companion.REQUIRED_ASIDES + list(companion.PREFERRED_ASIDES.values())
                  + list(companion.TASTE_ASIDES.values()) + [companion.UNPARSED_ASIDE, companion.HESITANT_ASIDE])
        for line in asides:
            self.assertTrue(one_sentence(line), line)

    def test_taste_line_appears_after_three_matching_answers(self):
        for scenario in ("wish_gap", "tree_for_tree", "info_scarce", "exception_applies", "mutual_wish"):
            advice = self.advice(scenario)
            sent = self.post("/api/game/send", {"trade_id": advice["trade_id"]})
            if sent["ask"]:
                self.post("/api/game/preference", {"trade_id": advice["trade_id"], "answer": "like"})
        trade = self.trace()["trade"]
        self.assertEqual(trade["personalization"]["current"]["observations"], 3)
        advice = self.advice("unparsed_rule")
        taste = self.trace()["trade"]["companion"]["trace"]["taste"]
        self.assertEqual((taste["answers"], taste["likes"]), (3, 3))
        self.assertLessEqual(len(advice["companion"]["lines"]), 2)


def row(name, rarity="N", wish=1000, sale="on_sale", limited=False, category="Hom - 의상", quantity=1):
    """One line of the comparison table, with only the facts the buddy reads."""
    return {"item_id": name, "name": name, "rarity": rarity, "wish_count": wish, "wish_observed_date": "2026-11-08",
            "sale_state": sale, "sale_label": sale, "is_limited": limited, "category": category, "quantity": quantity}


TREE = row("밤나무", "SR", 7500, category="Island - 나무")                       # a gacha tree, on sale
SKULL = row("해골", "R", 3000, sale="not_applicable", limited=None)             # 야미 상점: no sale period
DOLL = row("인형 머리", "N", 5400, sale="not_applicable", limited=None)
TWIG = row("나뭇가지", "N", 600, sale="ended", limited=True)                     # limited, sale over
# accept − reject per view, from the partner's seat (who receives what the player sends)
SPLIT = {"P1": .9, "P2": -.4, "P3": -.3, "P4": -.7, "P5": -.3, "P6": .9, "P7": .7, "P8": .1}
ALL_FOR = {p: .8 for p in SPLIT}
ALL_AGAINST = {p: -.8 for p in SPLIT}


def made_view(give, receive, leans, assessment="neutral", mode="model", conflicts=()):
    results = [{"persona_id": p, "probabilities": {"accept": (1 + lean) / 2, "reject": (1 - lean) / 2, "abstain": 0.0}}
               for p, lean in leans.items()]
    return {"mode": {"kind": mode}, "official": {"checks": []}, "personal": {"checks": []},
            "analysis": {"assessment": assessment, "rule_conflicts": list(conflicts), "agent_results": results},
            "comparison": {"give": give, "receive": receive, "signals": []},
            "trade_request": {"engine_request": {"counterparty": {"rules": [{"id": "r1"}]}}}}


def said(view, wanted=(), mine=(), personal=None, feedback=(), **kwargs):
    partner = {"nickname": "하루치", "wishlist": {"item_ids": list(wanted), "entries": []}}
    viewer = {"wishlist": {"item_ids": list(mine)}}
    spoken, trace = companion.advise(view, partner, viewer, ITEMS, seed="t", personas=PERSONAS,
                                     personalization=personal, feedback=feedback, **kwargs)
    return spoken, trace


class LineSelectionPolicy(unittest.TestCase):
    """What the buddy chooses to say. The analysis is kept simple in the telling, not replaced by
    one fact the screen already shows; and nothing is said that the data and the model do not carry."""

    def test_camps_come_from_the_persona_definitions(self):
        # First primary criterion; a view that weighs three or more differences explains none of them.
        self.assertEqual(companion.camps(PERSONAS), {"P1": "rarity", "P2": "demand", "P3": "demand",
                                                     "P4": "supply", "P5": "supply", "P7": "wishlist"})
        self.assertEqual(companion.camps(None), {})

    def test_differences_are_dataset_facts_only(self):
        found = lambda give, receive: {(c["dimension"], c["side"], c["what"]) for c in companion.contrasts(give, receive)}
        gacha = row("가챠", "N", 1000)
        self.assertEqual(found([TREE], [SKULL]), {("rarity", "give", None), ("demand", "give", "sought")})
        # A route alone says nothing: a 야미 상점 item is not called scarce, and "sale ended" is
        # only set against items that are on sale.
        self.assertEqual(found([gacha], [row("야미", "N", 1000, sale="not_applicable", limited=None)]), set())
        self.assertEqual(found([row("끝난 가챠", "N", 1000, sale="ended")],
                               [row("야미", "N", 1000, sale="not_applicable", limited=None)]), set())
        self.assertEqual(found([row("끝난 가챠", "N", 1000, sale="ended")], [gacha]), {("supply", "give", "ended")})
        self.assertEqual(found([gacha], [row("모름", "N", 1000, sale=None)]), set())
        self.assertEqual(found([gacha], [row("한정", "N", 1000, sale="ended", limited=True)]),
                         {("supply", "receive", "limited_ended")})
        self.assertEqual(found([row("한정A", "N", 1000, sale="ended", limited=True)],
                               [row("한정B", "N", 1000, sale="ended", limited=True)]), set())
        # "Sought by far more": twice as many wishes as any single item across. Never a sum of a bundle.
        self.assertEqual(found([row("a", wish=1999)], [row("b", wish=1000)]), set())
        self.assertEqual(found([row("a", wish=2000)], [row("b", wish=1000)]), {("demand", "give", "sought")})
        three = [row(n, wish=3000) for n in "abc"]
        self.assertEqual(found(three, [row("d", wish=5000)]), set())                   # 9,000 in all, yet no item stands out
        self.assertEqual(found(three, [row("d", wish=6000)]), {("demand", "receive", "sought")})
        self.assertEqual(found([row("a", wish=None)], [row("b", wish=9000)]), set())   # unknown stays unknown
        self.assertEqual(found([row("a", rarity=None)], [row("b", rarity="SR")]), set())
        # Quantities are not a difference the buddy talks about.
        self.assertEqual(found([row("a", quantity=3)], [row("b")]), set())

    def test_split_views_are_explained_by_what_differs(self):
        spoken, trace = said(made_view([TREE], [SKULL, DOLL, TWIG], SPLIT), wanted=["밤나무"])
        self.assertEqual(spoken["topic"], "partner_wish")
        self.assertEqual(spoken["lines"][1], "레어도는 보내는 쪽이 높지만, 받는 쪽엔 판매가 끝난 한정 아이템도 있어서 "
                                             "생각이 갈릴 수 있겠어요.")
        self.assertIn("찾던 나무", spoken["lines"][0])
        self.assertEqual((spoken["tone"], spoken["mood"]), ("calm", "curious"))
        self.assertEqual(spoken["more"], ["‘나뭇가지’는 판매가 끝난 한정 아이템인데, 다시 판매될지는 저도 몰라요."])
        reading = trace["reading"]
        self.assertEqual((reading["kind"], reading["views"]["state"]), ("tension", "differ"))
        self.assertEqual(reading["views"]["accept"], ["P1", "P6", "P7"])
        self.assertEqual(reading["views"]["reject"], ["P2", "P3", "P4", "P5"])
        self.assertEqual([(c["dimension"], c["side"], c["camp"], c["backed"], c["spoken"]) for c in reading["contrasts"]],
                         [("rarity", "give", ["P1"], True, True), ("supply", "receive", ["P4", "P5"], True, True)])
        self.assertEqual(trace["aside"], "styles_mixed")
        self.assertIn("기여도 계산이 아닙니다", reading["note"])
        # One-to-one, the same point reads "받는 건 …".
        spoken, _ = said(made_view([TREE], [TWIG], SPLIT), wanted=["밤나무"])
        self.assertEqual(spoken["lines"][1], "레어도는 보내는 쪽이 높지만, 받는 건 판매가 끝난 한정 아이템이라서 "
                                             "생각이 갈릴 수 있겠어요.")

    def test_a_difference_is_a_reason_only_when_the_views_back_it(self):
        # The limited item is a fact, but the views that look at it first do not lean on it here:
        # it is not offered as the reason, only as something to look at when asked.
        unbacked = {**SPLIT, "P4": .1, "P5": 0.0, "P2": -.6, "P3": -.6}
        spoken, trace = said(made_view([TREE], [SKULL, DOLL, TWIG], unbacked), wanted=["밤나무"])
        self.assertEqual(spoken["lines"][1], "다만 레어도는 보내는 쪽이 높아서 생각이 갈릴 수 있겠어요.")
        self.assertEqual(trace["reading"]["kind"], "reason")
        self.assertIn("‘나뭇가지’는 판매가 끝난 한정 아이템인데, 다시 판매될지는 저도 몰라요.", spoken["more"])
        # No difference the views back: the split is still told, without a made-up reason.
        plain = {"P1": 0.0, "P2": -.5, "P3": -.5, "P4": .5, "P5": .5, "P6": 0.0, "P7": 0.0, "P8": 0.0}
        spoken, trace = said(made_view([row("a")], [row("b")], plain), wanted=["a"])
        self.assertEqual(spoken["lines"][1], companion.SPLIT_ASIDE)
        self.assertEqual((trace["reading"]["kind"], trace["reading"]["contrasts"]), ("differ", []))

    def test_split_views_are_never_called_a_good_trade(self):
        # Scored "favorable" overall, yet two views lean away: no praise, and not the cheering tone.
        leans = {**ALL_FOR, "P2": -.6, "P3": -.6}
        for wanted in (["a"], []):
            spoken, trace = said(made_view([row("a")], [row("b")], leans, "favorable"), wanted=wanted,
                                 personal={"assessment": "favorable", "eligible": True})
            text = " ".join(spoken["lines"])
            self.assertEqual(trace["reading"]["views"]["state"], "differ")
            self.assertIn("생각이 갈릴", text)
            self.assertNotIn("걸리는 데", text)
            self.assertNotEqual(spoken["tone"], "good")
        self.assertEqual(spoken["lines"], ["딱히 걸리는 점은 없어요.", companion.SPLIT_ASIDE])       # nothing else to lead with

    def test_most_views_leaning_away_is_said_gently_and_with_its_reason(self):
        give, receive = [row("a", "R", 1500, sale="ended")], [row("b", "SR", 4400, category="Island - 나무")]
        spoken, trace = said(made_view(give, receive, {**ALL_AGAINST, "P7": .9, "P4": 0.0, "P5": 0.0}, "unfavorable"),
                             wanted=["a"])
        self.assertEqual(spoken["lines"][1], "다만 레어도는 받는 쪽이 높아서 조금 망설이는 분도 있을 것 같아요.")
        self.assertEqual((trace["reading"]["kind"], spoken["tone"]), ("hesitant_reason", "calm"))
        for line in spoken["lines"] + spoken["more"]:            # hedged: nobody is told what the partner will do
            self.assertIsNone(re.search(r"거절|안 받|받지 않을", line), line)
        spoken, _ = said(made_view([row("a")], [row("b")], ALL_AGAINST, "unfavorable"))
        self.assertEqual(spoken["topic"], "styles_hesitant")
        self.assertEqual(spoken["lines"], [companion.render(line, nick="하루치") for line in companion.TOPIC_LINES["styles_hesitant"][0]])

    def test_agreement_with_nothing_to_add_stays_a_light_reaction(self):
        both_seats = {"assessment": "favorable", "eligible": True}
        agree = made_view([row("a", category="Island - 나무")], [row("b")], ALL_FOR, "favorable")
        spoken, trace = said(agree, wanted=["a"], personal=both_seats)
        self.assertIn("여러모로 떠올려 봐도 걸리는 데가 없어요!", spoken["lines"])
        self.assertEqual((spoken["tone"], trace["reading"]["kind"]), ("good", "welcome"))
        # Agreed from the partner's seat only: praise would be one-sided, so the reaction stands alone.
        spoken, trace = said(agree, wanted=["a"], personal={"assessment": "unfavorable", "eligible": True})
        self.assertEqual(len(spoken["lines"]), 1)
        self.assertIn("찾던 나무", spoken["lines"][0])
        self.assertIsNone(trace["reading"]["kind"])
        # No wishlist match and nothing to read: a light line, or nothing more.
        spoken, _ = said(made_view([row("a")], [row("b")], {p: 0.0 for p in SPLIT}))
        self.assertEqual(spoken["topic"], "all_clear")
        # A reaction to a mutual wish keeps its own second sentence when nothing needs adding.
        spoken, _ = said(made_view([row("a")], [row("b")], ALL_FOR, "favorable"), wanted=["a"], mine=["b"], personal=both_seats)
        self.assertEqual(spoken["topic"], "mutual_wish")
        self.assertIn(spoken["lines"], [list(v) for v in companion.TOPIC_LINES["mutual_wish"]])

    def test_what_the_player_sends_more_of_is_a_plain_remark(self):
        # Everyone would take it — because the player sends the item far more people look for.
        view = made_view([row("a", "SR", 28000)], [row("b", "SR", 13500)], ALL_FOR, "favorable")
        spoken, trace = said(view, wanted=["a"], mine=["b"], personal={"assessment": "favorable", "eligible": True})
        self.assertEqual(spoken["topic"], "mutual_wish")
        self.assertEqual(spoken["lines"][1], "다만 보내는 건 찾는 분이 훨씬 많은 아이템이에요.")
        self.assertEqual((trace["reading"]["kind"], trace["aside"], spoken["tone"]), ("heads_up", "balance", "calm"))
        # It is a fact about the items and claims nothing about views, so it needs no backing.
        spoken, trace = said(made_view([row("a", "SR")], [row("b", "N")], {p: 0.0 for p in SPLIT}))
        self.assertEqual(spoken["lines"], ["레어도는 보내는 쪽이 더 높아요.", "집사님이 괜찮다면 저도 좋아요!"])
        self.assertFalse(trace["reading"]["contrasts"][0]["backed"])
        # Differences both ways and no split: the two facts side by side, and the choice left open.
        view = made_view([row("a", "SR")], [row("b", "N", sale="ended", limited=True)], {p: 0.0 for p in SPLIT})
        spoken, trace = said(view)
        self.assertEqual(spoken["lines"], ["레어도는 보내는 쪽이 높지만, 받는 건 판매가 끝난 한정 아이템이에요.",
                                           "집사님 마음이 가는 쪽으로 골라 봐요!"])
        self.assertEqual(trace["reading"]["kind"], "both_ways")
        self.assertNotIn("갈릴", " ".join(spoken["lines"]))

    def test_violations_come_before_any_reading(self):
        fail = {"id": "c1", "code": "friends", "scope": "trade", "status": "fail", "title": "친구", "details": {}}
        view = made_view([TREE], [SKULL, DOLL, TWIG], SPLIT)
        view["official"]["checks"] = [fail]
        spoken, trace = said(view, wanted=["밤나무"])
        self.assertEqual((spoken["topic"], trace["can_send"]), ("official_fail", False))
        self.assertNotIn("갈릴", " ".join(spoken["lines"]))
        broken = {"id": "p1", "code": "same_rarity", "status": "fail", "details": {"rule_id": "r1"}}
        view = made_view([TREE], [SKULL, DOLL, TWIG], SPLIT, "unfavorable", conflicts=["r1"])
        view["personal"]["checks"] = [broken]
        spoken, trace = said(view, wanted=["밤나무"])
        self.assertEqual(spoken["topic"], "required_conflict")
        self.assertIn("같은 레어도끼리만", spoken["lines"][0])
        self.assertIsNone(trace["reading"])                       # a broken rule is not weighed against anything
        self.assertEqual(spoken["highlight_rules"], ["r1"])

    def test_what_the_partner_wrote_comes_before_the_reading(self):
        prefers = {"id": "p2", "code": "same_rarity", "status": "preference_mismatch", "details": {"rule_id": "r2"}}
        view = made_view([TREE], [SKULL, DOLL, TWIG], SPLIT)
        view["personal"]["checks"] = [prefers]
        spoken, trace = said(view, wanted=["밤나무"])
        self.assertEqual(spoken["lines"][1], "다만 하루치님은 같은 레어도를 더 좋아하신대요.")
        self.assertEqual(trace["aside"], "preferred_mismatch")
        # The reading is not lost: it waits, whole, for "조금 더 알려 줘".
        self.assertEqual(spoken["more"][:3], ["레어도는 보내는 쪽이 높지만, 받는 쪽엔 판매가 끝난 한정 아이템도 있어요.",
                                              "‘나뭇가지’는 판매가 끝난 한정 아이템인데, 다시 판매될지는 저도 몰라요.",
                                              "집사님마다 생각이 조금 갈릴 수 있는 교환이에요."])
        self.assertNotEqual(spoken["tone"], "good")
        self.assertEqual(trace["reading"]["said"], "요청 시에만(‘조금 더 알려 줘’)")

    def test_an_empty_profile_is_not_all_there_is_to_say(self):
        view = made_view([row("a", "SR")], [row("b", "SR", 9000)], {**ALL_AGAINST, "P7": 0.0}, "unfavorable")
        view["trade_request"]["engine_request"]["counterparty"]["rules"] = []
        spoken, _ = said(view)
        self.assertEqual(spoken["topic"], "info_scarce")
        self.assertEqual(spoken["lines"], ["하루치님은 위시리스트랑 마이룰을 비워 두셨네요.",
                                           "받는 건 찾는 분이 훨씬 많은 아이템이라서 조금 망설이는 분도 있을 것 같아요."])
        # … but a split with no reason to name does not push its own second sentence out.
        view = made_view([row("a")], [row("b")], {**ALL_FOR, "P2": -.6, "P3": -.6})
        view["trade_request"]["engine_request"]["counterparty"]["rules"] = []
        spoken, _ = said(view)
        self.assertEqual(spoken["lines"][1], "그럼 집사님 마음에 드는 걸로 골라 봐요!")
        self.assertIn("집사님마다 생각이 조금 갈릴 수 있는 교환이에요.", spoken["more"])

    def test_the_players_own_answers_are_woven_in(self):
        likes = [{"answer": "like", "updated": True}] * 3
        liked = {"assessment": "favorable", "eligible": True, "observations": 3}
        view = made_view([TREE], [SKULL, DOLL, TWIG], SPLIT)
        spoken, trace = said(view, wanted=["밤나무"], personal=liked, feedback=likes)
        self.assertEqual(spoken["lines"][1], companion.TASTE_SPLIT_ASIDES["like"])
        self.assertEqual(trace["aside"], "taste_like")
        # What differs is still there for the asking, without the conclusion said twice.
        self.assertEqual(spoken["more"], ["레어도는 보내는 쪽이 높지만, 받는 쪽엔 판매가 끝난 한정 아이템도 있어요.",
                                          "‘나뭇가지’는 판매가 끝난 한정 아이템인데, 다시 판매될지는 저도 몰라요."])
        # Two answers are not enough to speak of taste: the reading itself is said.
        spoken, _ = said(view, wanted=["밤나무"], personal=liked, feedback=likes[:2])
        self.assertIn("생각이 갈릴 수 있겠어요.", spoken["lines"][1])
        # A player who keeps liking such trades is asked about that instead of being reminded again.
        gap = made_view([row("a", "SR", 28000)], [row("b", "SR", 13500)], ALL_FOR, "favorable")
        spoken, _ = said(gap, wanted=["a"], mine=["b"], personal=liked, feedback=likes)
        self.assertEqual(spoken["lines"][1], companion.TASTE_ASIDES["like"])
        spoken, _ = said(gap, wanted=["a"], mine=["b"], personal=liked, feedback=[])
        self.assertEqual(spoken["lines"][1], "다만 보내는 건 찾는 분이 훨씬 많은 아이템이에요.")
        for line in list(companion.TASTE_ASIDES.values()) + list(companion.TASTE_SPLIT_ASIDES.values()):
            self.assertTrue(line.endswith("?"), line)              # asked back, never stated

    def test_without_a_model_nothing_is_read_into_the_trade(self):
        view = made_view([TREE], [SKULL, DOLL, TWIG], SPLIT, mode="mock")
        self.assertIsNone(companion.read(view, PERSONAS))
        spoken, trace = said(view, wanted=["밤나무"])
        self.assertEqual(len(spoken["lines"]), 1)                  # the reaction, and no more
        self.assertIsNone(trace["reading"])
        self.assertFalse([line for line in spoken["lines"] + spoken["more"] if "갈릴" in line or "망설" in line])

    def test_every_sentence_it_can_put_together_keeps_the_voice(self):
        lines = companion.insight_templates()
        self.assertGreater(len(lines), 150)
        self.assertTrue(set(lines) <= set(companion.all_templates()))
        for line in lines:
            self.assertTrue(one_sentence(line), line)
            self.assertLessEqual(len(line), 70, line)
            self.assertIsNone(re.search(r"\d", line), line)
            for word in companion.FORBIDDEN + companion.STIFF + PERSONA_NAMES + UNGROUNDED:
                self.assertNotIn(word, line)
        # "Sale ended" never stands as "cannot be had again".
        for what, line in companion.DETAIL.items():
            if "ended" in what:
                self.assertIn("다시 판매될지는 저도 몰라요", line)


HERO = "one_for_many"


def quantity(lines):
    return sum(line["quantity"] for line in lines)


class RepresentativeTrade(Flow):
    """The trade the README and the demo lead with: one SR for an R and two N. Rarity alone does
    not settle it, item counts are never turned into value, and the 1:1 scenarios all stay."""

    def test_it_is_a_bundle_where_rarity_wishes_wishlist_and_my_rule_all_matter(self):
        scenario = SCENARIOS[HERO]
        self.assertEqual(PROVIDER.scenarios[0]["id"], HERO)                      # the first one the demo offers
        self.assertEqual((quantity(scenario["give"]), quantity(scenario["receive"])), (1, 3))
        given = ITEMS[scenario["give"][0]["item_id"]]
        received = [ITEMS[line["item_id"]] for line in scenario["receive"]]
        self.assertEqual((given["rarity"], sorted(item["rarity"] for item in received)), ("SR", ["N", "N", "R"]))
        # Rarity and demand point different ways: an N here is wished for more than the R,
        # and no single received item is wished for as much as the SR.
        wishes = {item["rarity"] + item["item_id"]: item["wish_count_current"] for item in received}
        self.assertEqual(len(set(wishes.values())), 3)
        self.assertGreater(max(v for k, v in wishes.items() if k.startswith("N")),
                           max(v for k, v in wishes.items() if k.startswith("R")))
        self.assertGreater(given["wish_count_current"], max(wishes.values()))
        self.assertEqual(len({item["acquisition_channel"] for item in [given, *received]}), 3)
        builder = TradeBuilder(ITEMS, PROVIDER)
        partner, viewer = builder.loaded(scenario["partner_id"]), builder.viewer()
        self.assertIn(given["item_id"], partner["wishlist"]["item_ids"])         # she asked for exactly this
        self.assertFalse({item["item_id"] for item in received} & set(viewer["wishlist"]["item_ids"]))
        self.assertEqual([(i["kind"], i["strength"]) for i in partner["myrule"]["interpretations"]],
                         [("wishlist_only", "required")])
        self.assertEqual(partner["myrule"]["summary"]["no_constraint"], 1)       # "레어도는 상관없어요"
        self.assertEqual(partner["myrule"]["summary"]["unresolved_rules"], 0)

    def test_it_is_allowed_and_breaks_no_required_my_rule(self):
        advice = self.advice(HERO)
        self.assertTrue(advice["can_send"])
        trade = self.trace()["trade"]
        VALIDATOR.validate("trade_request", trade["trade_request"])
        self.assertEqual(trade["official"]["status"], "passed_on_inputs")
        self.assertFalse([c["id"] for c in trade["official"]["checks"] if c["status"] in ("fail", "unknown")])
        self.assertEqual(trade["personal"]["status"], "matched")
        self.assertEqual([(c["code"], c["status"]) for c in trade["personal"]["checks"]], [("wishlist_only", "pass")])
        self.assertFalse(trade["analysis"]["rule_conflicts"])

    def test_item_counts_are_never_turned_into_value(self):
        for scenario in (HERO, "many_for_one"):
            self.advice(scenario)
            signals = {signal["code"]: signal for signal in self.trace()["trade"]["signals"]}
            self.assertIn("wish_bundle", signals)                # wish counts of a bundle are not added up
            self.assertIn("합산해서 비교하지 않아요", signals["wish_bundle"]["title"])
            self.assertEqual(signals["different_quantities"]["level"], "context")  # a fact, not a warning
            self.assertFalse([code for code, signal in signals.items() if signal["level"] == "caution"])

    def test_the_buddy_stays_short_and_the_general_screen_stays_simple(self):
        advice = self.advice(HERO)
        lines = advice["companion"]["lines"]
        self.assertEqual(advice["companion"]["topic"], "partner_wish")
        self.assertTrue(1 <= len(lines) <= 2, lines)
        # The wishlist match is a short reaction, not the item name read back from the screen.
        self.assertIn(lines[0], ("하루치님이 찾던 나무네요!", "와, 하루치님이 찾던 나무예요!"))
        self.assertNotIn("아치에 피는 밤나팔꽃 나무", " ".join(lines))
        self.assertIsNone(re.search(r"\d|SR|대\s*\d|개씩", " ".join(lines)), lines)    # no counting, no ratio
        sent = self.post("/api/game/send", {"trade_id": advice["trade_id"]})
        self.assertTrue(sent["ask"]["lines"][-1].endswith("집사님은 이번 교환이 마음에 드세요?"), sent["ask"]["lines"])
        answered = self.post("/api/game/preference", {"trade_id": advice["trade_id"], "answer": "like"})
        for body in (advice, sent, answered):
            keys = {key for _, key in walk(body)}
            self.assertFalse(keys & HIDDEN_KEYS, keys & HIDDEN_KEYS)

    def test_the_other_direction_is_a_scenario_too(self):
        # Three N for one SR, both sides' wish items: the same partner, the bundle the other way round.
        scenario = SCENARIOS["many_for_one"]
        self.assertEqual((quantity(scenario["give"]), quantity(scenario["receive"])), (3, 1))
        advice = self.advice("many_for_one")
        self.assertTrue(advice["can_send"])
        self.assertEqual(advice["companion"]["topic"], "mutual_wish")
        self.assertEqual(advice["companion"]["lines"][0], "앗! 서로 갖고 싶었던 아이템이네요!")
        self.assertEqual(self.trace()["trade"]["personal"]["status"], "matched")

    def test_the_one_to_one_scenarios_are_all_still_there(self):
        single = [s["id"] for s in PROVIDER.scenarios if quantity(s["give"]) == quantity(s["receive"]) == 1]
        self.assertEqual(len(single), 15)
        self.assertEqual(len(PROVIDER.scenarios), 17)
        listed = self.client.get("/api/tech/profiles").json()["scenarios"]
        self.assertEqual([s["id"] for s in listed[:2]], [HERO, "many_for_one"])
        self.assertEqual(len(listed[0]["receive_names"]), 3)
        self.assertTrue(any(name.endswith("×2") for name in listed[1]["give_names"]), listed[1]["give_names"])


class MockMode(Flow):
    def setUp(self):
        self.app = create_app()
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

    def test_works_without_a_model_and_says_so_in_the_technical_mode(self):
        advice = self.advice("rarity_conflict")
        self.assertEqual(advice["companion"]["topic"], "required_conflict")        # deterministic checks still speak
        clear = self.advice("mutual_wish")
        self.assertEqual(clear["companion"]["topic"], "mutual_wish")
        sent = self.post("/api/game/send", {"trade_id": clear["trade_id"]})
        self.assertIsNone(sent["ask"])                                             # nothing to learn into
        trace = self.trace()
        self.assertEqual(trace["mode"]["kind"], "mock")
        self.assertFalse(trace["personalization_enabled"])
        self.assertIsNone(trace["trade"]["analysis"]["suitability_score"])
        self.assertNotIn("agent_results", trace["trade"]["analysis"])
        topics = [c["topic"] for c in trace["trade"]["companion"]["trace"]["candidates"]]
        self.assertFalse([t for t in topics if t.startswith("styles_")])           # no model, no model talk

    def test_myrule_playground(self):
        parsed = self.post("/api/tech/myrule", {"text": "나무는 나무끼리 부탁드려요\n1:1 교환만 해요"})
        self.assertEqual([r["kind"] for r in parsed["rules"]], ["unparsed", "same_quantity"])
        self.assertEqual(parsed["extensions"]["r1"]["op"], "group_match")
        self.assertEqual(self.post("/api/tech/myrule", {"text": None})["status"], "not_provided")
        self.post("/api/tech/myrule", {"text": 3}, expect=422)
        profiles = self.client.get("/api/tech/profiles").json()
        self.assertEqual(len(profiles["profiles"]), 10)
        self.assertEqual(len(profiles["scenarios"]), 17)
        self.assertFalse(profiles["source"]["connected_to_game"])


@unittest.skipUnless(HAS_ML, "frozen v2 model or ML runtime missing")
class WithTheReleasedModel(Flow):
    """The same flow on the frozen v2 model (not a fixture). Nothing here retrains or rewrites it."""

    @classmethod
    def setUpClass(cls):
        from ml.inference import Analyzer
        cls.analyzer = Analyzer(V2)

    def setUp(self):
        clock = on(DAY)
        clock.start()
        self.addCleanup(clock.stop)
        self.app = create_app(analyzer=ModelAnalyzer("v2", self.analyzer.analyze))
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

    def test_every_demo_scenario_reaches_its_situation(self):
        for scenario in PROVIDER.scenarios:
            with self.subTest(scenario=scenario["id"]):
                advice = self.advice(scenario["id"])
                self.assertEqual(advice["companion"]["topic"], scenario["expect"])
                trade = self.trace()["trade"]
                VALIDATOR.validate("trade_analysis", trade["analysis"])
                self.assertEqual(len(trade["analysis"]["agent_results"]), 8)

    def test_model_output_is_passed_through_untouched(self):
        self.advice("tree_for_tree")
        trade = self.trace()["trade"]
        direct = self.analyzer.analyze(copy.deepcopy(trade["trade_request"]))
        self.assertEqual(direct["agent_results"], trade["analysis"]["agent_results"])
        self.assertEqual(direct["suitability_score"], trade["analysis"]["suitability_score"])
        self.advice("tree_conflict")                       # an extension-only violation still zeroes the score
        trade = self.trace()["trade"]
        self.assertEqual((trade["analysis"]["suitability_score"], trade["analysis"]["assessment"]), (0, "unfavorable"))
        self.assertTrue(trade["analysis"]["rule_conflicts"])

    def test_real_answers_move_the_real_weights(self):
        _, answered = self.send_and_answer("wish_gap", "like")
        self.assertTrue(answered["learned"])
        current = self.trace()["trade"]["personalization"]["current"]
        self.assertEqual(current["observations"], 1)
        self.assertNotEqual(current["weights"], UNIFORM)
        self.assertAlmostEqual(sum(current["weights"].values()), 1.0, places=6)

    def verdicts(self):
        results = self.trace()["trade"]["analysis"]["agent_results"]
        return [max(a["probabilities"], key=a["probabilities"].get) for a in results]

    def test_the_representative_bundle_divides_the_eight_views(self):
        advice = self.advice(HERO)
        spoken = advice["companion"]
        self.assertEqual(spoken["topic"], "partner_wish")
        # Simple outside: a reaction, then what the analysis means in one sentence. (The model
        # reads sale states on the day of the request, so this is the line while the tree's
        # gacha is on sale; the limited twig's sale ended in 2022.)
        self.assertEqual(spoken["lines"][1:], ["레어도는 보내는 쪽이 높지만, 받는 쪽엔 판매가 끝난 한정 아이템도 있어서 "
                                               "생각이 갈릴 수 있겠어요."])
        self.assertIn(spoken["lines"][0], ("하루치님이 찾던 나무네요!", "와, 하루치님이 찾던 나무예요!"))
        self.assertNotEqual(spoken["tone"], "good")                             # split views are not cheered on
        self.assertEqual(spoken["more"][0], "‘도토리 숲의 작은 나뭇가지’는 판매가 끝난 한정 아이템인데, "
                                            "다시 판매될지는 저도 몰라요.")
        trade = self.trace()["trade"]                                           # … complex inside
        analysis, reading = trade["analysis"], trade["companion"]["trace"]["reading"]
        verdicts = self.verdicts()
        self.assertEqual(len(verdicts), 8)
        self.assertGreaterEqual(verdicts.count("accept"), 3, verdicts)
        self.assertGreaterEqual(verdicts.count("reject"), 3, verdicts)
        self.assertEqual(analysis["assessment"], "neutral")
        self.assertFalse(analysis["rule_conflicts"])
        # Each half of the sentence is a fact in the data and is backed by the views that look at it first.
        self.assertEqual((reading["kind"], reading["views"]["state"]), ("tension", "differ"))
        said = {(c["dimension"], c["side"]): c for c in reading["contrasts"] if c["spoken"]}
        self.assertEqual(set(said), {("rarity", "give"), ("supply", "receive")})
        self.assertTrue(all(c["backed"] for c in said.values()))
        self.assertGreater(said["rarity", "give"]["camp_lean"], 0)             # the partner would receive the SR
        self.assertLess(said["supply", "receive"]["camp_lean"], 0)             # … and part with the limited item

    def test_the_same_bundle_is_read_again_when_the_analysis_changes(self):
        # The day after the tree's gacha ends the model no longer splits on this trade. The two facts
        # are the same, so they are still said, but nothing claims that views differ: the sentence is
        # composed from the analysis of the day, not stored for the representative case.
        with on("2027-01-30"):
            spoken = self.advice(HERO)["companion"]
            reading = self.trace()["trade"]["companion"]["trace"]["reading"]
        self.assertIn(spoken["lines"][0], ("하루치님이 찾던 나무네요!", "와, 하루치님이 찾던 나무예요!"))
        self.assertEqual(spoken["lines"][1:], ["레어도는 보내는 쪽이 높지만, 받는 쪽엔 판매가 끝난 한정 아이템도 있어요."])
        self.assertEqual((reading["kind"], reading["views"]["state"]), ("both_ways", "welcome"))
        self.assertFalse([line for line in spoken["lines"] + spoken["more"] if "갈릴" in line or "망설" in line])

    def test_the_line_follows_the_analysis_over_many_trades(self):
        # Bundles and single items across every partner: whatever is said has its ground in the trace.
        import random
        rng = random.Random(20261213)
        builder = TradeBuilder(ITEMS, PROVIDER)
        mine = sorted(builder.viewer()["inventory"])
        bags = {p["user_id"]: sorted(builder.loaded(p["user_id"])["inventory"]) for p in builder.partners()}
        kinds_seen, checked = set(), 0
        for _ in range(400):
            partner = rng.choice(sorted(bags))
            give = rng.sample(mine, rng.choice((1, 1, 2, 3)))
            receive = rng.sample(bags[partner], rng.choice((1, 1, 2, 3)))
            reply = self.client.post("/api/game/advice", json={
                "partner_id": partner, "give": [{"item_id": i, "quantity": 1} for i in give],
                "receive": [{"item_id": i, "quantity": 1} for i in receive]})
            if reply.status_code != 200:
                continue
            spoken = reply.json()["companion"]
            trade = self.trace()["trade"]
            reading = trade["companion"]["trace"]["reading"]
            text = " ".join(spoken["lines"])
            self.assertTrue(1 <= len(spoken["lines"]) <= 2, spoken["lines"])
            self.assertTrue(all(one_sentence(line) for line in spoken["lines"]), spoken["lines"])
            self.assertLessEqual(len(spoken["more"]), 5)
            if spoken["topic"] in ("official_fail", "required_conflict"):
                self.assertIsNone(reading)                 # a violation is never softened by other talk
                self.assertNotIn("갈릴", text)
                continue
            checked += 1
            state = reading["views"]["state"]
            kinds_seen.add(reading["kind"])
            if "생각이 갈릴" in text:                       # only when the views really are split
                self.assertEqual(state, "differ", text)
            if "망설" in text:                              # only when most of them lean away
                self.assertEqual(state, "hesitant", text)
            if "걸리는 데가 없어요" in text or "걸리는 데 없이" in text:     # only when they agree, from both seats
                self.assertEqual((state, reading["views"]["player_side"]), ("welcome", "favorable"), text)
            if state in ("differ", "hesitant"):
                self.assertNotEqual(spoken["tone"], "good", text)
            for contrast in reading["contrasts"]:
                if contrast["spoken"] and reading["kind"] in ("tension", "reason", "hesitant_reason"):
                    self.assertTrue(contrast["backed"], (text, contrast))      # a reason needs its backing
            for line in spoken["lines"] + spoken["more"]:
                for word in companion.FORBIDDEN + PERSONA_NAMES + UNGROUNDED:
                    self.assertNotIn(word, line)
        self.assertGreater(checked, 60)
        self.assertGreaterEqual(len(kinds_seen & {"tension", "reason", "differ", "hesitant_reason", "heads_up",
                                                  "both_ways", "welcome", None}), 6, kinds_seen)

    def test_an_answer_about_the_representative_bundle_moves_the_weights(self):
        # Seen from the player's side the eight views disagree as well, so one answer is informative.
        advice = self.advice(HERO)
        sent = self.post("/api/game/send", {"trade_id": advice["trade_id"]})
        self.assertIsNotNone(sent["ask"])
        self.assertTrue(self.post("/api/game/preference", {"trade_id": advice["trade_id"], "answer": "like"})["learned"])
        trade = self.trace()["trade"]                      # the same trade is what the technical mode shows
        self.assertEqual(trade["trade_id"], advice["trade_id"])
        current = trade["personalization"]["current"]
        self.assertEqual(current["observations"], 1)
        self.assertAlmostEqual(sum(current["weights"].values()), 1.0, places=6)
        self.assertGreater(max(current["weights"].values()), 0.15)
        self.assertLess(min(current["weights"].values()), 0.10)
        self.assertTrue(any(weight > 0.125 for weight in current["weights"].values()))

    def test_the_number_of_items_does_not_decide_a_bundle(self):
        # Same partner, same shape, different items: what is in the bundle decides, not how many.
        def assessed(give, receive):
            self.post("/api/game/advice", {"partner_id": "demo-u03",
                                           "give": [{"item_id": i, "quantity": q} for i, q in give],
                                           "receive": [{"item_id": i, "quantity": q} for i, q in receive]})
            return self.trace()["trade"]["analysis"]["assessment"]
        hair, banner, mochi, tree = ("hom_hair_set/00853", "island_ceiling_deco/00486", "island_rumble/00036",
                                     "island_tree/00304")
        yoyo, skull, doll, leaf, twig = ("island_rumble/00044", "hom_acc_head/00095", "hom_hair_set/00243",
                                         "livly_all/00332", "island_deco_left_front/00066")
        three_for_one = {assessed([(hair, 2), (banner, 1)], [(yoyo, 1)]),
                         assessed([(mochi, 1), (hair, 1), (banner, 1)], [(yoyo, 1)])}
        one_for_three = {assessed([(tree, 1)], [(skull, 1), (doll, 1), (twig, 1)]),
                         assessed([(mochi, 1)], [(skull, 1), (doll, 1), (leaf, 1)]),
                         assessed([(hair, 1)], [(yoyo, 1), (leaf, 2)])}
        self.assertEqual(three_for_one, {"neutral", "favorable"})
        self.assertEqual(one_for_three, {"neutral", "favorable", "unfavorable"})


if __name__ == "__main__":
    unittest.main()
