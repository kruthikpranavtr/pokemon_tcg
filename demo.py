"""Command line demo: complete a deck, then play a match with the trained advisor. Run: python demo.py"""
import json
import random

from src.card_store import load_card_db
from src.engine.rules_engine import RulesEngine
from src.engine.tcg_match_engine import TCGMatchEngine
from src.match_analysis import build_report
from src.models.deck_optimizer import DeckOptimizerModel
from src.models.match_advisor import ValueNet, apply_action


def main():
    cards = load_card_db()
    with open("data/tournament_meta.json", encoding="utf-8") as f:
        optimizer = DeckOptimizerModel(cards, json.load(f))

    print("1. A 60-card deck around Dragapult ex")
    deck = optimizer.optimize_deck([{"name": "Dragapult ex", "count": 3}])
    legal, errors = RulesEngine(cards).validate_deck(deck["deck_list"])
    print(f"   Built like {deck['archetype']} decks of {deck['learned_from']['event']}. Legal: {legal} {errors or ''}")
    print("   " + ", ".join(f"{c['count']} {c['name']}" for c in deck["deck_list"]))

    print("\n2. The advisor plays a match")
    random.seed(7)
    engine, net = TCGMatchEngine(cards), ValueNet()
    engine.reset_match(auto_place_player=True)
    turn = 0
    while not engine.winner and engine.turn_number < 60:
        report = build_report(engine, net, samples=12)
        if engine.turn_number != turn:
            turn = engine.turn_number
            print(f"   Turn {turn}, chance to win {report['current_win_probability_pct']}")
        print(f"      {report['best_move']}")
        if not apply_action(engine, report["top_recommended_move"]["action_details"]):
            break
    print(f"   Winner: {engine.winner}. Prizes {engine.player_prizes_taken} to {engine.opp_prizes_taken}.")


if __name__ == "__main__":
    main()
