"""
Match advisor: a value network trained on simulated matches, plus a look-ahead over the real rules.

* `features` turns a match state into numbers. It uses only what the player can see.
* `ValueNet` gives the chance that the player wins from that state. It is trained by
  `src/train_match_advisor.py` on finished matches, never on made-up labels.
* `rank_actions` plays every legal action on a copy of the match engine and scores the result.
  Hidden cards (both decks and the opponent's hand) are shuffled first, so the advice cannot peek.
"""
import json
import os
import random
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from src.engine.energy_config import calculate_matchup_damage, validate_attack_cost

WEIGHTS_FILE = os.path.join(os.path.dirname(__file__), "..", "..", "models", "match_value_weights.json")

FEATURE_NAMES = [
    "my_prizes_taken", "opp_prizes_taken", "prize_lead", "turn",
    "my_hp", "my_hp_share", "opp_hp", "opp_hp_share",
    "my_damage_now", "my_damage_with_energy", "opp_damage_now", "opp_damage_with_energy",
    "i_can_knock_out", "i_can_knock_out_with_energy", "opp_can_knock_out", "opp_can_knock_out_with_energy",
    "my_hits_needed", "opp_hits_needed",
    "my_bench", "opp_bench", "my_bench_hp", "opp_bench_hp",
    "my_active_energy", "opp_active_energy", "my_bench_energy", "opp_bench_energy",
    "hand_size", "energy_in_hand", "basics_in_hand", "energy_attached", "card_drawn", "no_active",
]


def _damage(attack: Dict[str, Any]) -> int:
    raw = attack.get("damage") if attack.get("damage") not in (None, "") else attack.get("base_damage")
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    return int(digits) if digits else 0


@lru_cache(maxsize=50_000)
def _can_pay(energy: Tuple[str, ...], cost: Tuple[str, ...]) -> bool:
    return validate_attack_cost(list(energy), list(cost))[0]


def best_damage(attacker: Optional[Dict[str, Any]], defender: Optional[Dict[str, Any]], extra: Optional[str] = None) -> int:
    """Highest damage that the attached energy (plus one `extra` energy) can pay for against this defender."""
    if not attacker or not defender:
        return 0
    energy = list(attacker.get("attached_energy") or [])
    if extra:
        energy.append(extra)
    best = 0
    for attack in attacker.get("attacks") or []:
        damage = _damage(attack)
        if damage <= best or not _can_pay(tuple(sorted(map(str, energy))), tuple(map(str, attack.get("cost") or []))):
            continue
        final, *_ = calculate_matchup_damage(
            damage, attacker.get("pokemon_type") or "Colorless", defender.get("pokemon_type") or "Colorless",
            defender.get("weakness") or "", defender.get("resistance") or "", attacker.get("weakness") or "",
        )
        best = max(best, final)
    return best


def features(state: Dict[str, Any]) -> np.ndarray:
    me, opp = state.get("player") or {}, state.get("opponent") or {}
    flags = state.get("turn_flags") or {}
    mine, theirs = me.get("active_spot") or None, opp.get("active_spot") or None
    my_bench = [b for b in me.get("bench") or [] if b]
    opp_bench = [b for b in opp.get("bench") or [] if b]
    hand = [c for c in me.get("hand") or [] if isinstance(c, dict)]
    hp = lambda p: float((p or {}).get("current_hp") or 0)
    share = lambda p: hp(p) / max(1.0, float((p or {}).get("max_hp") or hp(p) or 1))
    energy = lambda p: len((p or {}).get("attached_energy") or [])
    my_type, opp_type = (mine or {}).get("pokemon_type"), (theirs or {}).get("pokemon_type")
    attached = bool(flags.get("energy_attached_this_turn", state.get("energy_attached_this_turn", False)))

    now, later = best_damage(mine, theirs), best_damage(mine, theirs, None if attached else my_type)
    hit, hit_later = best_damage(theirs, mine), best_damage(theirs, mine, opp_type)
    hits = lambda target, damage: min(8.0, np.ceil(hp(target) / damage)) if damage and target else 8.0
    taken = lambda side: float(side.get("prizes_taken", 6 - side.get("prizes_remaining", 6)) or 0)

    return np.array([
        taken(me) / 6, taken(opp) / 6, (taken(me) - taken(opp)) / 6, min(float(state.get("turn_number") or 1), 60) / 60,
        hp(mine) / 300, share(mine) if mine else 0, hp(theirs) / 300, share(theirs) if theirs else 0,
        now / 200, later / 200, hit / 200, hit_later / 200,
        bool(theirs and now >= hp(theirs)), bool(theirs and later >= hp(theirs)),
        bool(mine and hit >= hp(mine)), bool(mine and hit_later >= hp(mine)),
        hits(theirs, later) / 8, hits(mine, hit_later) / 8,
        len(my_bench) / 3, len(opp_bench) / 3, sum(map(hp, my_bench)) / 600, sum(map(hp, opp_bench)) / 600,
        min(energy(mine), 8) / 8, min(energy(theirs), 8) / 8, min(sum(map(energy, my_bench)), 12) / 12, min(sum(map(energy, opp_bench)), 12) / 12,
        min(len(me.get("hand") or []), 20) / 20,
        min(sum(c.get("card_type") == "energy" or c.get("supertype") == "Energy" for c in hand), 8) / 8,
        min(sum(c.get("stage") == "Basic" and c.get("card_type") == "pokemon" for c in hand), 6) / 6,
        attached, bool(flags.get("card_drawn_this_turn", state.get("card_drawn_this_turn", False))), mine is None,
    ], dtype=np.float32)


class ValueNet:
    """Small feed-forward network, run with numpy so the server needs no deep-learning library."""

    def __init__(self, path: str = WEIGHTS_FILE):
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if data["features"] != FEATURE_NAMES:
            raise ValueError("The weights were trained with other features. Run src/train_match_advisor.py again.")
        self.mean, self.std = np.array(data["mean"], np.float32), np.array(data["std"], np.float32)
        self.layers = [(np.array(w, np.float32), np.array(b, np.float32)) for w, b in data["layers"]]
        self.info = data.get("info", {})

    def predict(self, x: np.ndarray) -> np.ndarray:
        h = (np.atleast_2d(x) - self.mean) / self.std
        for i, (w, b) in enumerate(self.layers):
            h = h @ w + b
            if i < len(self.layers) - 1:
                h = np.maximum(h, 0)
        return 1 / (1 + np.exp(-np.clip(h[:, 0], -15, 15)))

    def win_probability(self, state: Dict[str, Any]) -> float:
        winner = state.get("winner")
        if winner:
            return 1.0 if winner == "Player" else 0.0
        me, opp = state.get("player") or {}, state.get("opponent") or {}
        if me.get("prizes_remaining", 6) <= 0:
            return 1.0
        if opp.get("prizes_remaining", 6) <= 0:
            return 0.0
        return float(self.predict(features(state))[0])


# ---------- look-ahead on the real match engine ----------

SHARED = {"card_db", "_meta_cache", "_name_index", "three_stage_families", "two_stage_families", "basic_families", "trainer_pool",
          "valid_energy_types", "player_deck_template", "opp_deck_template"}


def _copy_pokemon(pokemon):
    """A Pokémon changes only in its HP and attached energy during play, or is replaced as a whole."""
    if not isinstance(pokemon, dict):
        return pokemon
    return {**pokemon, "attached_energy": list(pokemon.get("attached_energy") or []), "attachedEnergy": list(pokemon.get("attachedEnergy") or [])}


def clone_match(engine):
    """Copy of a match that can be played on without changing the real one."""
    new = object.__new__(type(engine))
    for key, value in engine.__dict__.items():
        if key == "match_log":
            value = []
        elif key not in SHARED and isinstance(value, (list, dict)):
            value = _copy_pokemon(value) if isinstance(value, dict) else [_copy_pokemon(v) for v in value]
        new.__dict__[key] = value
    return new


def visible_state(engine) -> Dict[str, Any]:
    """The parts of the match that `features` reads, without building the full state for the page."""
    return {
        "turn_number": engine.turn_number, "winner": engine.winner,
        "energy_attached_this_turn": engine.energy_attached_this_turn, "card_drawn_this_turn": engine.card_drawn_this_turn,
        "player": {"active_spot": engine.player_active, "bench": engine.player_bench, "prizes_taken": engine.player_prizes_taken,
                   "hand": [engine._get_meta(c) for c in engine.player_hand]},
        "opponent": {"active_spot": engine.opp_active, "bench": engine.opp_bench, "prizes_taken": engine.opp_prizes_taken},
    }


def shuffle_hidden(engine, rng=random):
    """Only the player's own hand is known: reshuffle everything else."""
    rng.shuffle(engine.player_deck)
    unknown = engine.opp_hand + engine.opp_deck + engine.opp_prizes
    rng.shuffle(unknown)
    hand, deck = len(engine.opp_hand), len(engine.opp_deck)
    engine.opp_hand, engine.opp_deck, engine.opp_prizes = unknown[:hand], unknown[hand:hand + deck], unknown[hand + deck:]


def _slot(engine, action: Dict[str, Any]) -> Optional[int]:
    """Bench position (0-2) for an action that names a bench Pokémon in any of the formats in use."""
    filled = [i for i, b in enumerate(engine.player_bench) if b]
    if isinstance(action.get("bench_slot"), int):
        index = action["bench_slot"]
        # Actions built from the compact bench list count only the filled places
        return filled[index] if action.get("compact_bench") and index < len(filled) else index
    target = str(action.get("target") or "").lower()
    digits = "".join(ch for ch in target if ch.isdigit())
    if "bench" in target and digits:
        return int(digits)
    return None


def apply_action(engine, action: Dict[str, Any]) -> bool:
    """Plays one action. False means that the rules did not allow it."""
    kind = action.get("action_type")
    name = action.get("card_name") or action.get("card_id")
    slot = _slot(engine, action)
    target = "active" if slot is None else f"bench_{slot}"
    if kind == "DRAW_CARD":
        return engine.draw_card() is not None
    if kind == "ATTACK":
        result = engine.execute_attack(action.get("attack_name") or "", action.get("base_damage") or 0)
    elif kind in ("END_TURN", "PASS_TURN"):
        result = engine.end_turn()
    elif kind == "ATTACH_ENERGY":
        result = engine.attach_energy(name, target)
    elif kind in ("PLAY_BASIC_POKEMON_TO_BENCH", "BENCH_BASIC_POKEMON"):
        result = engine.play_basic_pokemon_to_bench(name)
    elif kind == "EVOLVE_POKEMON":
        result = engine.evolve_pokemon(name, target)
    elif kind in ("PLAY_TRAINER", "PLAY_ITEM", "PLAY_SUPPORTER", "PLAY_STADIUM"):
        result = engine.play_trainer_card(name)
    elif kind in ("RETREAT", "PROMOTE_ACTIVE"):
        result = engine.switch_or_retreat(slot if slot is not None else 0)
    else:
        return False
    return result.get("status") != "error"


ORDER = {"PROMOTE_ACTIVE": 0, "DRAW_CARD": 1, "EVOLVE_POKEMON": 2, "ATTACH_ENERGY": 3, "PLAY_BASIC_POKEMON_TO_BENCH": 4, "PLAY_TRAINER": 5, "ATTACK": 6, "END_TURN": 7}


def simple_choices(actions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The next obvious thing to do: draw, evolve, attach to the Active, bench, attack as hard as possible."""
    options = [a for a in actions if a["action_type"] in ORDER and not (a["action_type"] == "ATTACH_ENERGY" and a["target"] != "active")]
    first = min((ORDER[a["action_type"]] for a in options), default=7)
    best = [a for a in options if ORDER[a["action_type"]] == first]
    return [max(best, key=lambda a: a.get("base_damage") or 0)] if first == 6 else best


def simple_player(engine, actions: List[Dict[str, Any]], rng=random) -> Dict[str, Any]:
    return rng.choice(simple_choices(actions) or [{"action_type": "END_TURN"}])


def finish_turn(engine, rng=random, limit: int = 25):
    """Plays the rest of the turn with the simple rules, up to the start of the player's next turn."""
    turn = engine.turn_number
    for _ in range(limit):
        if engine.winner or engine.turn_number != turn:
            return
        apply_action(engine, simple_player(engine, engine.get_available_legal_actions(), rng))


def rank_values(engine, actions: List[Dict[str, Any]], net: ValueNet, samples: int = 8, seed: Optional[int] = None, margin: float = 0.03, z: float = 1.5) -> List[Tuple[Dict[str, Any], np.ndarray]]:
    """
    Legal actions with the win probability after each one in every shuffle, best first.
    Every action is tried in the same `samples` shuffles of the hidden cards. The rest of the turn and the
    opponent's reply are played out, then the network judges the position at the start of the next turn.
    The obvious move stays first unless another one is clearly better in those same shuffles, because
    small differences are only noise.
    """
    if seed is None:
        seed = random.randrange(1 << 30)
    keep = random.getstate()  # looking ahead must not change the shuffles of the real match
    seen, table = set(), []
    obvious = [id(a) for a in simple_choices(actions)]
    for action in actions:
        # Two copies of the same card in hand are the same move
        same = (action.get("action_type"), action.get("card_name") or action.get("card_id"), action.get("target"), action.get("bench_slot"), action.get("attack_name"))
        if same in seen:
            continue
        seen.add(same)
        values, rows, where = [], [], []
        for i in range(samples):
            random.seed(seed + i)
            trial = clone_match(engine)
            shuffle_hidden(trial)
            turn = trial.turn_number
            if not apply_action(trial, action):
                break
            if trial.turn_number == turn:
                finish_turn(trial)
            if trial.winner:
                values.append(1.0 if trial.winner == "Player" else 0.0)
            else:
                where.append(len(values))
                values.append(0.0)
                rows.append(features(visible_state(trial)))
        if rows:
            for i, p in zip(where, net.predict(np.array(rows)).tolist()):
                values[i] = p
        if len(values) == samples:
            table.append((action, np.array(values)))
    random.setstate(keep)
    table.sort(key=lambda item: item[1].mean(), reverse=True)
    first = next((i for i, (action, _) in enumerate(table) if id(action) in obvious), None)
    if first:
        base = table[first][1]
        gain = table[0][1] - base
        if gain.mean() < margin + z * gain.std(ddof=1) / np.sqrt(samples):
            table.insert(0, table.pop(first))
    return table


def rank_actions(engine, actions: List[Dict[str, Any]], net: ValueNet, samples: int = 8, **options) -> List[Tuple[Dict[str, Any], float]]:
    """Like `rank_values`, with the average win probability of each action."""
    return [(action, float(values.mean())) for action, values in rank_values(engine, actions, net, samples, **options)]
