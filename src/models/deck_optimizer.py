"""
Deck completer: finishes a 60-card deck the way tournament players do.

It learns from data/tournament_decks.json (every published deck of a large Standard event). For the
cards that you already have it looks up the most similar tournament decks and adds the cards that
those decks play, in the numbers that they play them. `evaluate` measures how well this works on
decks that were kept out of the lookup.
"""
import json
import os
import random
from collections import Counter
from typing import Any, Dict, List, Optional

import numpy as np

DECKS_FILE = os.path.join(os.path.dirname(__file__), "..", "..", "data", "tournament_decks.json")
ENERGY_TYPES = ["Grass", "Fire", "Water", "Lightning", "Psychic", "Fighting", "Darkness", "Metal"]
BASIC_ENERGY = {str(i): f"Basic {kind} Energy" for i, kind in enumerate(ENERGY_TYPES, start=1)}
# Ids of older sets that API clients still send
OLD_IDS = {
    "sv1-196": "Ultra Ball", "sv3-26": "Charmander", "sv3-27": "Charmeleon", "sv3-125": "Mega Charizard X ex", "sv1-189": "Professor's Research",
    "sv1-191": "Rare Candy", "sv1-86": "Miraidon ex", "sv5-144": "Prime Catcher", "sve-2": "2", "sve-4": "4",
}


def _plain(name: Any) -> str:
    return str(name or "").lower().replace("’", "'").replace("é", "e").strip()


class DeckOptimizerModel:
    def __init__(self, card_db: Dict[str, Any], meta_db: Dict[str, Any], decks_file: str = DECKS_FILE):
        self.card_db, self.meta_db = card_db, meta_db
        with open(decks_file, encoding="utf-8") as f:
            data = json.load(f)
        self.source = {key: data[key] for key in ("event", "date", "format", "source")}
        self.decks = data["decks"]
        self.name_map: Dict[str, str] = {}
        for cid, card in card_db.items():
            self.name_map.setdefault(_plain(card.get("name")), str(card.get("card_id") or cid))
        # The same card is printed in several sets: decks are compared by card name
        self.main_print: Dict[str, str] = {}
        for deck in self.decks:
            for cid in deck["cards"]:
                self.main_print.setdefault(self._key(cid), cid)
        self.keys = sorted(self.main_print)
        self.index = {key: i for i, key in enumerate(self.keys)}
        self.matrix = np.zeros((len(self.decks), len(self.keys)), np.float32)
        for row, deck in enumerate(self.decks):
            for cid, count in deck["cards"].items():
                self.matrix[row, self.index[self._key(cid)]] += count
        # A card that few decks play says more about the deck than Ultra Ball does
        self.weight = np.log(len(self.decks) / np.maximum(1, (self.matrix > 0).sum(0))) + 0.05
        self.archetypes = {a["archetype_id"]: a for a in meta_db.get("archetypes", [])}

    def _key(self, cid: str) -> str:
        if cid in BASIC_ENERGY:
            return cid
        return _plain((self.card_db.get(cid) or {}).get("name") or cid.removeprefix("x:"))

    def _resolve(self, item: Any) -> Optional[str]:
        item = item if isinstance(item, dict) else {"card_id": item}
        for value in (item.get("card_id"), item.get("name"), item.get("card_name")):
            value = str(value or "").strip()
            value = OLD_IDS.get(value, value)
            if value in self.card_db:
                return value
            for cid, energy in BASIC_ENERGY.items():
                if _plain(value) == _plain(energy):
                    return cid
            if _plain(value) in self.name_map:
                return self.name_map[_plain(value)]
        return None

    def expected_counts(self, have: Dict[str, int], neighbours: int = 12, skip: Optional[int] = None):
        """Average number of copies of every card in the tournament decks that look most like `have`."""
        mine = np.zeros(len(self.keys), np.float32)
        for key, count in have.items():
            if key in self.index:
                mine[self.index[key]] = count
        overlap = (np.minimum(self.matrix, mine) * self.weight).sum(1)
        if skip is not None:
            overlap[skip] = -1
        order = np.argsort(-overlap, kind="stable")[:neighbours]
        share = np.maximum(overlap[order], 1e-3)
        return (self.matrix[order] * (share / share.sum())[:, None]).sum(0), order, mine

    def complete(self, have: Dict[str, int], skip: Optional[int] = None, size: int = 60):
        deck = Counter(have)
        expected, order, _ = self.expected_counts(have, skip=skip)
        special = lambda key: "ACE SPEC" in ((self.card_db.get(self.main_print.get(key, "")) or {}).get("subtypes") or [])
        ace = any(special(key) for key in deck)
        while sum(deck.values()) < size:
            missing = expected - np.array([deck.get(key, 0) for key in self.keys])
            for i in np.argsort(-missing, kind="stable"):
                key = self.keys[i]
                if key not in BASIC_ENERGY and deck[key] >= 4 or special(key) and ace or key not in BASIC_ENERGY and self.main_print[key] not in self.card_db:
                    continue
                deck[key] += 1
                ace = ace or special(key)
                break
        return deck, order

    def build_around(self, have: Dict[str, int], prints: Dict[str, str]) -> Counter:
        """For cards that no tournament deck plays: their evolution line, the Trainers that most decks play, and Energy."""
        deck, types = Counter(have), Counter()
        for key, count in have.items():
            card = self.card_db.get(prints.get(key, ""), {})
            if card.get("card_type") != "pokemon":
                continue
            for cost in [c for a in card.get("attacks") or [] for c in a.get("cost") or []]:
                if cost in ENERGY_TYPES:
                    types[cost] += count
            for _ in range(2):  # Stage 2 -> Stage 1 -> Basic
                cid = self.name_map.get(_plain(card.get("evolves_from")))
                if not cid:
                    break
                card, before = self.card_db[cid], self._key(cid)
                deck[before] = max(deck[before], min(4, count + 1))
                prints.setdefault(before, cid)
        average, trainers = self.matrix.mean(0), 0
        for i in np.argsort(-average, kind="stable"):
            key = self.keys[i]
            card = self.card_db.get(self.main_print[key]) or {}
            if card.get("card_type") != "trainer" or "ACE SPEC" in (card.get("subtypes") or []) or sum(deck.values()) >= 46:
                continue
            add = min(4, max(1, round(self.matrix[self.matrix[:, i] > 0, i].mean())), 46 - sum(deck.values()))
            if deck[key] < add:
                deck[key] = add
        kinds = [str(ENERGY_TYPES.index(kind) + 1) for kind, _ in types.most_common(3)] or ["1"]
        for n in range(60 - sum(deck.values())):
            deck[kinds[n % len(kinds)]] += 1
        return deck

    def optimize_deck(self, seed_cards: Optional[List[Dict[str, Any]]] = None, target_archetype: Optional[str] = None) -> Dict[str, Any]:
        have, prints, unknown, left_out = Counter(), {}, [], 0
        for item in seed_cards or []:
            cid = self._resolve(item)
            if not cid:
                unknown.append(str(item.get("name") or item.get("card_id")))
                continue
            key = self._key(cid)
            limit = 60 if key in BASIC_ENERGY else 1 if "ACE SPEC" in (self.card_db[cid].get("subtypes") or []) else 4
            wanted = have[key] + int(item.get("count", 1))
            room = min(limit, 60 - (sum(have.values()) - have[key]))
            left_out += max(0, wanted - room)
            have[key] = min(wanted, room)
            prints[key] = cid
        notes = []
        if unknown:
            notes.append(f"Not in the card list: {', '.join(unknown)}.")
        if left_out:
            notes.append(f"{left_out} cards were left out (at most 4 copies of a card, 1 ACE SPEC, 60 cards).")

        archetype = self.archetypes.get(target_archetype or "")
        if target_archetype and not archetype:
            notes.append(f"No current tournament deck is called '{target_archetype}'.")
        if not have and not archetype:
            archetype = max(self.archetypes.values(), key=lambda a: a["meta_share"])
            notes.append(f"No starting cards: this is the best placed list of the most played deck, {archetype['name']}.")
        if archetype and not have:
            deck = Counter()
            for item in archetype["core_cards"]:
                key = self._key(item["card_id"])
                deck[key] += item["count"]
                prints.setdefault(key, item["card_id"])
            similar = []
        else:
            known = [key for key in have if key in self.index and key not in BASIC_ENERGY]
            if known:
                deck, order = self.complete(have)
                similar = [self.decks[i] for i in order]
            else:
                deck, similar = self.build_around(have, prints), []
                notes.append(f"None of the {len(self.decks)} tournament decks plays these cards. The list has their evolution line, common Trainers and Energy.")
        rows = []
        for key, count in deck.items():
            cid = prints.get(key) or self.main_print[key]
            card = self.card_db[cid]
            rows.append({"card_id": cid, "name": BASIC_ENERGY.get(cid) or card.get("name"), "supertype": card.get("supertype"), "count": int(count), "added": int(count - have.get(key, 0))})
        rows.sort(key=lambda r: ({"Pokémon": 0, "Trainer": 1}.get(r["supertype"], 2), -r["count"], r["name"]))
        names = Counter(d["archetype"] for d in similar)
        return {
            "archetype": archetype["name"] if archetype and not have else (names.most_common(1)[0][0] if names else None),
            "total_cards": int(sum(deck.values())), "deck_list": rows,
            "similar_decks": [{"place": d["place"], "archetype": d["archetype"]} for d in sorted(similar, key=lambda d: d["place"])[:5]],
            "learned_from": {**self.source, "decks": len(self.decks)}, "notes": notes,
        }

    def evaluate(self, tests: int = 100, hidden: int = 20, seed: int = 0) -> Dict[str, float]:
        """Hides cards of real decks, completes them from the other decks, and counts the right ones."""
        rng = random.Random(seed)
        average = self.matrix.mean(0)
        found = common = 0
        for row in rng.sample(range(len(self.decks)), tests):
            cards = [key for key, count in zip(self.keys, self.matrix[row]) for _ in range(int(count))]
            rng.shuffle(cards)
            gone, have = Counter(cards[:hidden]), Counter(cards[hidden:])
            deck, _ = self.complete(have, skip=row)
            found += sum(((deck - have) & gone).values())
            # Baseline: add the cards that all decks play most
            popular = Counter(have)
            for i in np.argsort(-average, kind="stable"):
                key = self.keys[i]
                while sum(popular.values()) < 60 and popular[key] < round(average[i] + 0.5) and (key in BASIC_ENERGY or popular[key] < 4):
                    popular[key] += 1
            common += sum(((popular - have) & gone).values())
        return {"tests": tests, "hidden_cards": hidden, "found": round(found / tests / hidden, 3), "found_with_popular_cards": round(common / tests / hidden, 3)}
