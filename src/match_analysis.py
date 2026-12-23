"""
Turns the trained match advisor into the report that the API and the page show.

Every number comes from playing the real rules forward on copies of the match (hidden cards are
reshuffled each time) and from the value network trained on simulated matches. Nothing is a fixed
or guessed percentage, and the report says how many shuffles it used.
"""
import random
from collections import Counter
from typing import Any, Dict, List, Optional

import numpy as np

from src.engine.energy_config import calculate_matchup_damage
from src.models.match_advisor import (
    ValueNet, apply_action, clone_match, features, finish_turn, rank_values, shuffle_hidden, simple_player, visible_state,
)

SAMPLES = {"FAST": 12, "BALANCED": 32, "DEEP": 80, "TOURNAMENT": 160}
METHOD = "Look-ahead on the match rules + value network trained on simulated matches"
LIMITS = (
    "The chances are measured against this app's built-in opponent and simplified rules. "
    "They do not predict a real tournament match."
)


def percent(p: float) -> str:
    return f"{p * 100:.1f}%"


# ---------- a match from a posted state ----------

def _name(card: Any) -> str:
    if isinstance(card, dict):
        return str(card.get("card_id") or card.get("name") or card.get("card_name") or "")
    return str(card or "")


def _known_name(engine, card: Any) -> str:
    """Prefer the card id, but only when the card list has it."""
    if isinstance(card, dict):
        cid = str(card.get("card_id") or "")
        return cid if cid in engine.card_db else str(card.get("name") or card.get("card_name") or cid)
    return str(card or "")


def _pokemon(engine, data: Any) -> Optional[Dict[str, Any]]:
    if not data:
        return None
    if not isinstance(data, dict):
        data = {"name": str(data)}
    name = data.get("name") or data.get("card_name") or _name(data)
    if not name:
        return None
    pokemon = engine._create_pokemon_dict(name, engine._get_meta(data if data.get("card_id") else name))
    pokemon["max_hp"] = int(data.get("max_hp") or max(pokemon["max_hp"], int(data.get("current_hp") or 0)))
    pokemon["current_hp"] = int(data["current_hp"]) if data.get("current_hp") is not None else pokemon["max_hp"]
    energy = data.get("attached_energy") or []
    if isinstance(energy, (int, float)):
        energy = [pokemon["pokemon_type"]] * int(energy)
    pokemon["attached_energy"] = [_name(e) if isinstance(e, dict) else str(e) for e in energy]
    return pokemon


def _plain(text: Any) -> str:
    return "".join(ch for ch in str(text or "").lower().replace("é", "e") if ch.isalnum())


def position_warnings(engine, state: Dict[str, Any]) -> List[str]:
    """Cards that the card list does not have. A look-ahead with them would use a different card or none."""
    unknown = []
    for side in (state.get("player") or {}, state.get("opponent") or {}):
        cards = [side.get("active_spot") or side.get("active_pokemon"), *(side.get("bench") or side.get("bench_pokemon") or []), *(side.get("hand") or side.get("hand_cards") or [])]
        for card in filter(None, cards):
            if isinstance(card, dict) and str(card.get("card_id") or "") in engine.card_db:
                continue
            name = (card.get("name") or card.get("card_name") or card.get("card_id")) if isinstance(card, dict) else card
            meta = engine._get_meta(name) or {}
            if str(name) not in engine.card_db and _plain(name) not in {_plain(meta.get("name")), _plain(meta.get("card_name"))} and "energy" not in str(name).lower():
                unknown.append(str(name))
    return [f"Not in the card list, so the chances are not reliable: {', '.join(dict.fromkeys(unknown))}."] if unknown else []


def _matching_energy(match, cards: List[str], pokemon: List[Any]) -> List[str]:
    """A random deck would bring Energy that the visible Pokémon cannot use."""
    costs = [c for p in pokemon if p for a in p.get("attacks") or [] for c in a.get("cost") or [] if c != "Colorless"]
    if not costs:
        return cards
    return [f"Basic {costs[i % len(costs)]} Energy" if match._get_meta(c).get("card_type") == "energy" else c for i, c in enumerate(cards)]


def match_from_state(engine, state: Dict[str, Any]):
    """
    A playable copy of a posted position. Cards that the state does not list (both decks, the opponent's
    hand) are filled with a random legal deck, because nobody can know them.
    """
    match = clone_match(engine)
    me, opp = state.get("player") or {}, state.get("opponent") or {}
    flags = {**state, **(state.get("turn_flags") or {})}
    spot = lambda side: _pokemon(match, side.get("active_spot") or side.get("active_pokemon"))

    def bench(side):
        places = [_pokemon(match, b) for b in (side.get("bench_slots") or side.get("bench") or side.get("bench_pokemon") or [])][:3]
        return places + [None] * (3 - len(places))

    match.player_active, match.player_bench = spot(me), bench(me)
    match.opp_active, match.opp_bench = spot(opp), bench(opp)
    match.player_hand = [c for c in (_known_name(match, c) for c in me.get("hand") or me.get("hand_cards") or []) if c]
    unknown = lambda: list(match.generate_rule_based_random_deck()["cards"])
    listed = [c for c in (_known_name(match, c) for c in me.get("deck") or []) if c]
    match.player_deck = listed or _matching_energy(match, unknown(), [match.player_active, *match.player_bench])[:max(1, int(me.get("deck_count") or 40))]
    theirs = _matching_energy(match, unknown(), [match.opp_active, *match.opp_bench])
    hand, deck = int(opp.get("hand_count") or 5), max(1, int(opp.get("deck_count") or 40))
    match.opp_hand, match.opp_deck = theirs[:hand], (theirs[hand:] or theirs)[:deck]
    match.player_deck_template, match.opp_deck_template = list(match.player_deck), list(match.opp_deck)
    match.player_discard, match.opp_discard, match.match_log = [], [], []
    taken = lambda side: int(side["prizes_taken"] if side.get("prizes_taken") is not None else 6 - int(side.get("prizes_remaining", 6)))
    match.player_prizes_taken, match.opp_prizes_taken = taken(me), taken(opp)
    match.player_prizes, match.opp_prizes = ["Prize"] * 6, ["Prize"] * 6
    match.turn_number = int(state.get("turn_number") or 1)
    match.is_player_turn, match.has_attacked_this_turn = True, False
    match.card_drawn_this_turn = bool(flags.get("card_drawn_this_turn"))
    match.energy_attached_this_turn = bool(flags.get("energy_attached_this_turn"))
    match.supporter_played_this_turn = bool(flags.get("supporter_played_this_turn"))
    match.retreated_this_turn = bool(flags.get("retreated_this_turn"))
    match.winner = state.get("winner")
    if match.player_prizes_taken >= 6 or match.opp_prizes_taken >= 6:
        match.winner = "Player" if match.player_prizes_taken >= 6 else "Opponent"
    match.mulligan_required = False
    match.phase = "MATCH_OVER" if match.winner else "BATTLE"
    if match.player_active is None:
        match.phase = "WAITING_FOR_PROMOTION" if any(match.player_bench) else "BATTLE"
    return match


# ---------- words for one action ----------

def _hit(attacker, defender, base) -> Dict[str, Any]:
    damage, factor, label, _ = calculate_matchup_damage(
        int(base or 0), attacker.get("pokemon_type") or "Colorless", defender.get("pokemon_type") or "Colorless",
        defender.get("weakness") or "", defender.get("resistance") or "", attacker.get("weakness") or "",
    )
    return {"base_damage": int(base or 0), "type_multiplier": factor, "matchup": label, "final_damage": damage,
            "knockout": 0 < defender.get("current_hp", 0) <= damage}


def _place(engine, action) -> str:
    target = str(action.get("target") or "active")
    if target.startswith("bench_") and target[6:].isdigit():
        pokemon = engine.player_bench[int(target[6:])]
        return f"{pokemon['name']} on the Bench" if pokemon else "the Bench"
    return engine.player_active["name"] if engine.player_active else "the Active Pokémon"


def describe(engine, action: Dict[str, Any]) -> Dict[str, Any]:
    """Label, reason and numbers for an action. The reason only states what the rules engine shows."""
    kind = action.get("action_type")
    meta = engine._get_meta(action["card_name"]) if action.get("card_name") else {}
    card = meta.get("name") or meta.get("card_name") or action.get("card_name")
    out = {"label": str(kind).replace("_", " ").capitalize(), "reason": "", "card": card, "target_name": None, "hit": None}
    if kind == "ATTACK":
        hit = _hit(engine.player_active, engine.opp_active, action.get("base_damage"))
        foe, left = engine.opp_active["name"], engine.opp_active["current_hp"]
        out.update(label=f"Attack with {action.get('attack_name')}", hit=hit, target_name=foe)
        effect = {1.5: ", type advantage +50%", 0.5: ", type disadvantage -50%"}.get(hit["type_multiplier"], "")
        out["reason"] = (f"{hit['final_damage']} damage{effect}: knocks out {foe} ({left} HP) and takes a Prize." if hit["knockout"]
                         else f"{hit['final_damage']} damage{effect}: {foe} goes from {left} to {left - hit['final_damage']} HP." if hit["final_damage"]
                         else "This attack does no damage.")
    elif kind == "DRAW_CARD":
        out.update(label="Draw a card", reason="One free card each turn.")
    elif kind == "ATTACH_ENERGY":
        place = _place(engine, action)
        out.update(label=f"Attach {card} to {place}", target_name=place, reason="One Energy each turn; it stays on the Pokémon.")
    elif kind == "EVOLVE_POKEMON":
        place = _place(engine, action)
        out.update(label=f"Evolve {place} into {card}", target_name=place, reason=f"{card} has {meta.get('hp') or '?'} HP. Attached Energy stays on it.")
    elif kind == "PLAY_BASIC_POKEMON_TO_BENCH":
        out.update(label=f"Put {card} on the Bench", reason=f"{meta.get('hp') or '?'} HP. With nobody on the Bench, one knockout loses the match.")
    elif kind == "PLAY_TRAINER":
        out.update(label=f"Play {card}", reason=str(meta.get("effect") or "").strip()[:220])
    elif kind in ("RETREAT", "PROMOTE_ACTIVE"):
        pokemon = engine.player_bench[action["bench_slot"]] or {}
        verb = "Switch to" if kind == "RETREAT" else "Send in"
        out.update(label=f"{verb} {pokemon.get('name')}", target_name=pokemon.get("name"),
                   reason=f"{pokemon.get('current_hp')} HP, {len(pokemon.get('attached_energy') or [])} Energy attached.")
    elif kind in ("END_TURN", "PASS_TURN"):
        out.update(label="End the turn", reason="No other move scored clearly better.")
    return out


# ---------- forecasts ----------

def plan_turn(engine, net: ValueNet, first: Dict[str, Any], samples: int, seed: int) -> List[Dict[str, Any]]:
    """Best moves for the rest of this turn with the cards already in hand. Cards still to be drawn are not guessed."""
    match = clone_match(engine)
    shuffle_hidden(match)
    steps, action = [], first
    for _ in range(12):
        info, prizes = describe(match, action), match.player_prizes_taken
        before, turn = Counter(match.player_hand), match.turn_number
        opponent = match.opp_active["current_hp"] if match.opp_active else 0
        if not apply_action(match, action):
            break
        ends = action["action_type"] in ("ATTACK", "END_TURN") or match.turn_number != turn or bool(match.winner)
        steps.append({"action": action, "info": info, "prizes_gained": match.player_prizes_taken - prizes, "opponent_hp": opponent})
        new_cards = Counter(match.player_hand) - before
        if ends or (new_cards and action["action_type"] != "DRAW_CARD"):
            break
        for card, count in new_cards.items():
            for _ in range(count):
                match.player_hand.remove(card)
        ranked = rank_values(match, match.get_available_legal_actions(), net, samples, seed)
        if not ranked:
            break
        action = ranked[0][0]
    return steps


def opponent_reply(engine, first: Dict[str, Any], samples: int, seed: int) -> Dict[str, Any]:
    """What the built-in opponent did after this move, counted over `samples` shuffles."""
    knocked_out, damage = 0, []
    keep = random.getstate()
    for i in range(samples):
        random.seed(seed + i)
        match = clone_match(engine)
        shuffle_hidden(match)
        turn = match.turn_number
        apply_action(match, first)
        while match.turn_number == turn and not match.winner:
            options = match.get_available_legal_actions()
            move = simple_player(match, options)
            if move["action_type"] in ("ATTACK", "END_TURN"):
                health = (match.player_active or {}).get("current_hp", 0)
                lost = match.opp_prizes_taken
                active = match.player_active
                apply_action(match, move)
                down = match.opp_prizes_taken > lost or match.winner == "Opponent"
                knocked_out += down
                damage.append(health if down else max(0, health - (active or {}).get("current_hp", 0)))
                break
            if not apply_action(match, move):
                break
    random.setstate(keep)
    n = max(1, samples)
    return {"knockout_chance": knocked_out / n, "average_damage": float(np.mean(damage)) if damage else 0.0, "samples": samples}


def turns_to_win(engine, samples: int, seed: int, limit: int = 600) -> Dict[str, Any]:
    """Finishes the match many times with simple play on both sides."""
    turns, wins = [], 0
    keep = random.getstate()
    for i in range(samples):
        random.seed(seed + i)
        match = clone_match(engine)
        shuffle_hidden(match)
        for _ in range(limit):
            if match.winner:
                break
            apply_action(match, simple_player(match, match.get_available_legal_actions()))
        if match.winner == "Player":
            wins += 1
            turns.append(match.turn_number - engine.turn_number + 1)
    random.setstate(keep)
    return {"turns": int(np.median(turns)) if turns else None, "won": wins, "played": samples}


def rank_openings(engine, net: ValueNet, samples: int = 24, seed: int = 1) -> Dict[str, Any]:
    """Tries each Basic Pokémon of the opening hand as the Active Pokémon."""
    names = list(dict.fromkeys(c for c in engine.player_hand if engine._get_meta(c).get("card_type") == "pokemon" and engine._get_meta(c).get("stage") == "Basic"))
    if engine.phase != "SETUP" or engine.player_active is not None or not names:
        return {}
    rows, keep = [], random.getstate()
    for name in names:
        results = []
        for i in range(samples):
            random.seed(seed + i)
            match = clone_match(engine)
            shuffle_hidden(match)
            match.place_initial_pokemon(name, "active")
            match.auto_place_initial_pokemon()
            finish_turn(match)
            results.append(float(match.winner == "Player") if match.winner else float(net.predict(features(visible_state(match)))[0]))
        meta = engine._get_meta(name)
        attacks = meta.get("attacks") or []
        p = float(np.mean(results))
        rows.append({
            "card_name": meta.get("name") or name, "card_id": meta.get("card_id"), "hp": meta.get("hp") or 70,
            "max_damage": max([a.get("base_damage") or 0 for a in attacks], default=0),
            "energy_speed": min([len(a.get("cost") or []) for a in attacks], default=0),
            "winning_probability": round(p, 4), "winning_probability_pct": percent(p),
            "strategic_reason": f"Started {samples} times with shuffled decks and played to the next turn.",
        })
    random.setstate(keep)
    rows.sort(key=lambda r: r["winning_probability"], reverse=True)
    main, bench = {**rows[0], "recommended_for": "main"}, [{**r, "recommended_for": "bench"} for r in rows[1:4]]
    summary = f"Start with {main['card_name']} as the Active Pokémon ({main['winning_probability_pct']} chance to win)"
    summary += f" and put {', '.join(b['card_name'] for b in bench)} on the Bench." if bench else "."
    return {"recommended_main": main, "recommended_bench": bench, "all_evaluations": rows, "summary": summary, "samples": samples}


# ---------- the report ----------

ROUTE_TYPE = {"PLAY_BASIC_POKEMON_TO_BENCH": "BENCH_POKEMON", "PLAY_TRAINER": "PLAY_ITEM"}


def _spread(values: np.ndarray) -> List[float]:
    half = 1.96 * values.std(ddof=1) / np.sqrt(len(values)) if len(values) > 1 else 0.5
    return [max(0.0, float(values.mean() - half)), min(1.0, float(values.mean() + half))]


def build_report(engine, net: ValueNet, samples: int = 32, mode: str = "BALANCED") -> Dict[str, Any]:
    samples = max(8, min(160, int(samples)))
    seed = random.randrange(1 << 30)
    base = {"status": "success", "model_architecture": METHOD, "operational_mode": mode, "limits": LIMITS, "model": net.info}

    if engine.phase == "SETUP":
        setup = rank_openings(engine, net, samples=max(16, samples // 2), seed=seed)
        best = setup.get("recommended_main")
        p = best["winning_probability"] if best else None
        return {**base, "status": "setup", "setup_recommendation": setup, "current_win_probability": p,
                "current_win_probability_pct": percent(p) if best else "–", "top_recommended_move": None, "all_recommended_moves": [],
                "best_move": f"Start with {best['card_name']}" if best else "Draw a new hand (no Basic Pokémon)",
                "why": best["strategic_reason"] if best else "A match needs at least one Basic Pokémon.", "winning_route": None}

    if engine.winner:
        p = 1.0 if engine.winner == "Player" else 0.0
        return {**base, "status": "match_over", "winner": engine.winner, "current_win_probability": p, "current_win_probability_pct": percent(p),
                "setup_recommendation": {}, "top_recommended_move": None, "all_recommended_moves": [], "winning_route": None,
                "best_move": "The match is over", "why": f"Winner: {engine.winner}."}

    ranked = rank_values(engine, engine.get_available_legal_actions(), net, samples, seed)
    if not ranked:
        return {**base, "status": "terminal_or_no_actions", "current_win_probability": None, "current_win_probability_pct": "–",
                "setup_recommendation": {}, "top_recommended_move": None, "all_recommended_moves": [], "winning_route": None,
                "best_move": "No legal move", "why": "The position has no Active Pokémon that can play."}

    moves = []
    for rank, (action, values) in enumerate(ranked, start=1):
        info, p = describe(engine, action), float(values.mean())
        hit = info["hit"] or {}
        moves.append({
            "rank": rank, "action_type": action["action_type"], "action_name": info["label"],
            "card_id": engine._get_meta(action["card_name"]).get("card_id") if action.get("card_name") else None,
            "card_name": info["card"] or action.get("attack_name"), "target": action.get("target"), "target_pokemon": info["target_name"],
            "expected_win_probability": round(p, 4), "expected_win_probability_pct": percent(p), "samples": samples,
            "lethal_knockout_on_active": bool(hit.get("knockout")), "damage_dealt": hit.get("final_damage", 0),
            "action_details": action, "strategic_rationale": info["reason"],
        })
    best_action, best_values = ranked[0]
    best, p = moves[0], float(best_values.mean())
    stop = next((float(v.mean()) for a, v in ranked if a["action_type"] == "END_TURN"), p)
    low, high = _spread(best_values)

    steps = plan_turn(engine, net, best_action, max(8, samples // 3), seed)
    forecast = turns_to_win(engine, max(12, samples // 2), seed)
    reply = opponent_reply(engine, best_action, samples, seed)
    needed = max(0, 6 - engine.player_prizes_taken)
    route, left = [], needed
    for number, step in enumerate(steps, start=1):
        left -= step["prizes_gained"]
        action, info = step["action"], step["info"]
        route.append({
            "step": number, "phase": "This turn", "action": info["label"], "action_type": ROUTE_TYPE.get(action["action_type"], action["action_type"]),
            "engine_action": action, "card_name": action.get("card_name"), "attack_name": action.get("attack_name"),
            "target": action.get("target"), "bench_slot": action.get("bench_slot"), "target_pokemon": info["target_name"],
            "damage": (info["hit"] or {}).get("final_damage", 0), "base_damage": action.get("base_damage"),
            "prizes_gained": step["prizes_gained"], "remaining_needed": left, "strategic_impact": info["reason"],
        })
    summary = (f"Won {forecast['won']} of {forecast['played']} play-outs with simple play, usually in {forecast['turns']} turns." if forecast["turns"]
               else f"Won none of {forecast['played']} play-outs with simple play.")

    attack = next((s for s in route if s["action_type"] == "ATTACK"), None)
    hit = next((s["info"]["hit"] for s in steps if s["info"]["hit"]), None)
    ko = reply["knockout_chance"]
    risk = "HIGH" if ko >= 0.5 else "MEDIUM" if ko >= 0.2 else "LOW"
    return {
        **base,
        "current_win_probability": round(p, 4), "current_win_probability_pct": percent(p),
        "top_recommended_move": best, "all_recommended_moves": moves[:6], "ranked_moves_count": len(moves),
        "setup_recommendation": {},
        "best_move": best["action_name"], "why": best["strategic_rationale"],
        "winning_route": {
            "summary": summary, "estimated_turns_to_victory": forecast["turns"], "target_prizes_total": needed, "steps": route,
            "key_condition": "Plan for this turn with the cards in your hand. It is worked out again after every card you draw or play.",
        },
        "mathematical_analysis": {
            "win_probability_before": round(stop, 4), "win_probability_before_pct": percent(stop),
            "win_probability_after": round(p, 4), "win_probability_after_pct": percent(p),
            "expected_improvement": f"{(p - stop) * 100:+.1f} points compared with ending the turn now",
        },
        "alternative_moves": [{
            "rank": m["rank"], "action": m["action_details"], "action_name": m["action_name"],
            "win_probability": m["expected_win_probability"], "win_probability_pct": m["expected_win_probability_pct"],
            "delta_percentage_points": round((m["expected_win_probability"] - p) * 100, 1),
            "delta_str": f"{(m['expected_win_probability'] - p) * 100:+.1f}",
            "counterfactual_reasoning": m["strategic_rationale"],
        } for m in moves[1:6]],
        "top_opponent_responses": [
            {"description": "Knocks out your Active Pokémon", "probability": round(ko, 3), "probability_pct": percent(ko)},
            {"description": "Your Active Pokémon stays in play", "probability": round(1 - ko, 3), "probability_pct": percent(1 - ko)},
        ],
        "most_dangerous_response": {
            "description": "Opponent knocks out your Active Pokémon next turn", "probability": percent(ko),
            "best_counter_move": f"On average {reply['average_damage']:.0f} damage to your Active Pokémon in {samples} shuffles.",
        },
        "mathematical_calculations": {
            "formula": (f"{hit['base_damage']} base × {hit['type_multiplier']:g} type = {hit['final_damage']} damage" if hit else "No attack in this plan"),
            "damage_breakdown": hit or {},
            "knockout_probability": 1.0 if hit and hit["knockout"] else 0.0,
            "knockout_probability_pct": "yes" if hit and hit["knockout"] else "no",
            "expected_value_ev": round(p - stop, 4), "expected_prizes": attack["prizes_gained"] if attack else 0,
        },
        "risk_assessment": {"risk_level": risk, "risk_score": round(ko, 3), "rationale": f"Active Pokémon knocked out in {percent(ko)} of the shuffles."},
        "confidence": {"confidence_level": 0.95, "confidence_interval_95": f"[{percent(low)}, {percent(high)}]", "simulations_conducted": samples},
        "information_honesty_audit": {
            "KNOWN": ["Your hand and board", "Opponent's board", "Discard piles and Prize counts"],
            "UNKNOWN": ["Order of both decks", "Opponent's hand", "Prize cards"],
            "METHOD": f"Unknown cards are shuffled again in each of {samples} look-aheads.",
        },
    }
