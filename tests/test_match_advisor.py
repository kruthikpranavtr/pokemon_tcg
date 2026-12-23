"""The trained advisor, the report built on it, one match per browser, and the deck completer."""
import copy
import random

import pytest
from fastapi.testclient import TestClient

from src.api import app, deck_optimizer, rules_engine, tcg_match_engine, value_net
from src.engine.tcg_match_engine import TCGMatchEngine
from src.match_analysis import build_report, match_from_state
from src.models.match_advisor import SHARED, apply_action, clone_match, features, rank_actions, simple_player, visible_state

KEY = {"X-API-Key": "tcg-live-secret-key-2026"}


@pytest.fixture
def match():
    random.seed(11)
    engine = TCGMatchEngine(tcg_match_engine.card_db)
    engine.reset_match(auto_place_player=True)
    return engine


def snapshot(engine):
    return copy.deepcopy({k: v for k, v in engine.__dict__.items() if k not in SHARED})


def test_network_is_trained_and_better_than_guessing():
    held_out = value_net.info["held_out"]
    assert held_out["accuracy"] > held_out["accuracy_always_same_answer"] + 0.05
    wins = value_net.info["win_rate_against_the_game_ai"]
    assert wins["advisor"]["win_rate"] > wins["simple_rules"]["win_rate"] > wins["random_moves"]["win_rate"]


def test_more_prizes_and_health_mean_a_higher_chance(match):
    state = visible_state(match)
    ahead = {**state, "player": {**state["player"], "prizes_taken": 5}}
    behind = {**state, "opponent": {**state["opponent"], "prizes_taken": 5}}
    assert value_net.win_probability(ahead) > value_net.win_probability(state) > value_net.win_probability(behind)


def test_advice_does_not_change_the_match_or_look_at_hidden_cards(match):
    before, dice = snapshot(match), random.getstate()
    first = rank_actions(match, match.get_available_legal_actions(), value_net, 8, seed=3)
    assert snapshot(match) == before and random.getstate() == dice
    # Another order of the hidden cards gives the same features
    other = clone_match(match)
    other.opp_hand, other.opp_deck = other.opp_deck[:len(other.opp_hand)], other.opp_deck[len(other.opp_hand):] + other.opp_hand
    assert (features(visible_state(other)) == features(visible_state(match))).all()
    assert all(0 <= p <= 1 for _, p in first)


def test_takes_the_winning_knockout(match):
    match.player_active = match._create_pokemon_dict("Pikachu", match._get_meta("Pikachu"))
    attack = max(match.player_active["attacks"], key=lambda a: a["base_damage"])
    match.player_active["attached_energy"] = ["Lightning"] * 4
    match.opp_active["current_hp"], match.opp_bench = 10, [None, None, None]
    match.card_drawn_this_turn = match.energy_attached_this_turn = True
    match.player_hand = []
    report = build_report(match, value_net, 16)
    assert report["top_recommended_move"]["action_type"] == "ATTACK" and attack["base_damage"] > 0
    assert report["current_win_probability"] == 1.0
    assert report["top_recommended_move"]["lethal_knockout_on_active"]


def test_every_planned_step_can_be_played(match):
    for _ in range(12):
        if match.winner:
            break
        report = build_report(match, value_net, 8)
        step = report["winning_route"]["steps"][0]
        assert step["engine_action"] == report["top_recommended_move"]["action_details"]
        assert apply_action(match, step["engine_action"]), step


def test_posted_position_keeps_what_it_says(match):
    for _ in range(10):
        apply_action(match, simple_player(match, match.get_available_legal_actions()))
    state = match.get_game_state_dict()
    copy_ = match_from_state(match, state)
    assert (features(visible_state(copy_)) == features(visible_state(match))).all()


def test_unreadable_position_is_a_422():
    client = TestClient(app)
    res = client.post("/api/v1/recommend-action", headers=KEY, json={"game_state": {"player": {"active_spot": {"name": "Pikachu", "current_hp": "many"}}, "opponent": {}}})
    assert res.status_code == 422


def test_unknown_card_is_reported():
    client = TestClient(app)
    res = client.post("/analyze", json={"game_state": {"player": {"active_spot": {"name": "Qwertymon", "current_hp": 90}}, "opponent": {"active_spot": {"name": "Pikachu", "current_hp": 60}}}})
    assert res.status_code == 200 and any("Qwertymon" in w for w in res.json()["warnings"])


def test_setup_advice_names_a_card_from_the_hand():
    client = TestClient(app)
    data = client.post("/api/v1/match/start", headers=KEY, json={}).json()
    hand = {c["name"] for c in data["match_state"]["player"]["hand"]}
    assert data["ai_recommendation"]["setup_recommendation"]["recommended_main"]["card_name"] in hand


def test_two_browsers_do_not_share_a_match():
    one, two = TestClient(app), TestClient(app)
    for client in (one, two):
        assert "match_id" in client.get("/").cookies
        client.post("/api/v1/match/start", headers=KEY, json={})
        client.post("/api/v1/match/auto-place", headers=KEY)
    two.post("/api/v1/match/end-turn", headers=KEY)
    turns = [c.get("/api/v1/match/state", headers=KEY).json()["match_state"]["turn_number"] for c in (one, two)]
    assert turns[0] == 1 and turns[1] > 1


def test_deck_completer_beats_popular_cards():
    result = deck_optimizer.evaluate(60)
    assert result["found"] > 0.7 > 0.4 > result["found_with_popular_cards"]


@pytest.mark.parametrize("cards", [[], [{"name": "Dragapult ex", "count": 3}], [{"name": "Pikachu ex", "count": 9}], [{"name": "No such card"}], [{"name": "Basic Fire Energy", "count": 70}]])
def test_completed_decks_are_legal(cards):
    deck = deck_optimizer.optimize_deck(cards)
    legal, errors = rules_engine.validate_deck(deck["deck_list"])
    if cards and cards[0].get("count") == 70:
        assert deck["total_cards"] == 60
    else:
        assert legal, errors


def test_meta_decks_have_sixty_cards_and_a_source():
    data = TestClient(app).get("/api/v1/meta/decks").json()
    assert data["share_source"].startswith("https://") and data["event"]
    assert all(sum(c["count"] for c in d["core_cards"]) == 60 for d in data["archetypes"])
