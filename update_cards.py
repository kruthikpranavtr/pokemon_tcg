"""
Adds newly released Pokémon TCG cards to data/cards_dataset.json.

    git clone --depth 1 https://github.com/PokemonTCG/pokemon-tcg-data ../pokemon-tcg-data
    python update_cards.py ../pokemon-tcg-data

* Adds every playable card of the sets that are missing. Alternate-art prints of a card that is
  already there are skipped, the same as in the original list.
* Fills in the regulation mark and says whether each card is legal in Standard.
* Existing cards keep their ids, so saved decks and collections stay valid.
Run it again after each new set. Running it twice changes nothing.
"""
import collections
import json
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
DATASET = os.path.join(BASE, "data", "cards_dataset.json")
# Since 10 April 2026 only these marks and later ones are legal in Standard
FIRST_LEGAL_MARK = "H"
FIRST_NEW_RELEASE = "2026/04/01"  # older sets are in the original list already

# Well-known cards that the built-in decks use. If the list has no card of that name, the latest print is added.
CLASSICS = [
    "Squirtle", "Wartortle", "Blastoise", "Charizard", "Venusaur", "Ralts", "Kirlia", "Gardevoir", "Machop", "Machoke", "Machamp",
    "Houndour", "Houndoom", "Zapdos", "Lapras", "Snorlax", "Eevee", "Tauros", "Mewtwo", "Geodude", "Abra", "Meowth", "Gastly", "Psyduck",
    "Poké Ball", "Nest Ball", "Super Rod", "Energy Retrieval", "Pal Pad", "Arven", "Iono", "Professor's Research", "Boss's Orders",
]

RARITY = {"Common": "Common", "Uncommon": "Uncommon", "Rare": "Rare", "Double Rare": "Ultra Rare", "Ultra Rare": "Ultra Rare", "ACE SPEC Rare": "Ultra Rare"}
SYMBOL = {"Grass": "{G}", "Fire": "{R}", "Water": "{W}", "Lightning": "{L}", "Psychic": "{P}", "Fighting": "{F}", "Darkness": "{D}", "Metal": "{M}", "Dragon": "{N}", "Colorless": "●"}


def digits(text):
    found = "".join(ch for ch in str(text or "") if ch.isdigit())
    return int(found) if found else 0


def same_card(card):
    """Prints of one card share the name, HP and attacks (Trainers: the name is enough)."""
    name = card["name"].replace("’", "'").lower()
    if card["card_type"] != "pokemon":
        return (name,)
    return (name, card["hp"], tuple((a["name"].replace("’", "'").lower(), str(a["damage"])) for a in card["attacks"]))


def tidy(name):
    """The source writes both "Nidoran♀" and "Nidoran ♀"."""
    return name.replace(" ♀", "♀").replace(" ♂", "♂") if name else name


def convert(src, code, card_id):
    src = {**src, "name": tidy(src["name"]), "evolvesFrom": tidy(src.get("evolvesFrom"))}
    kind = {"Trainer": "trainer", "Energy": "energy"}.get(src["supertype"], "pokemon")
    tags = src.get("subtypes") or []
    if kind == "pokemon":
        stage = next((t for t in ("Stage 2", "Stage 1", "Basic") if t in tags), None)
        if stage is None:
            return None  # an older mechanic that this game does not support
        subtypes = [stage] + [t for t in ("ex", "Mega") if t in tags or (t == "Mega" and "MEGA" in tags)]
    elif kind == "trainer":
        stage = None
        main = next((t for t in ("Supporter", "Stadium", "Item") if t in tags), "Item")
        subtypes = ["Tool" if any("Tool" in t for t in tags) else main] + (["ACE SPEC"] if "ACE SPEC" in tags else [])
    else:
        stage, subtypes = None, ["Basic Energy" if "Basic" in tags else "Special Energy"]

    attacks = [
        {"name": a["name"], "damage": a.get("damage") or "", "base_damage": digits(a.get("damage")),
         "cost": [c for c in a.get("cost") or [] if c != "Free"], "cost_raw": "".join(SYMBOL.get(c, "") for c in a.get("cost") or []), "text": a.get("text") or ""}
        for a in src.get("attacks") or []
    ]
    pick = lambda i, key: attacks[i][key] if len(attacks) > i else None
    pair = lambda key: [{"type": w["type"], "value": w["value"]} for w in src.get(key) or []]
    text = "" if kind == "pokemon" else "\n".join(r for r in src.get("rules") or [] if not r.startswith("You may play"))
    types = src.get("types") or []
    images = {"trainer": f"placeholder_{subtypes[0].lower()}.svg", "energy": "placeholder_energy.svg"}
    return {
        "card_id": card_id, "dataset_id": card_id, "card_name": src["name"], "name": src["name"],
        "card_type": kind, "supertype": {"pokemon": "Pokémon"}.get(kind, kind.capitalize()),
        "pokemon_type": types[0] if types else (subtypes[0] if kind == "trainer" else "Colorless"), "types": types,
        "stage": stage, "subtypes": subtypes, "evolves_from": src.get("evolvesFrom"), "hp": digits(src.get("hp")) or None,
        "attack_1_name": pick(0, "name"), "attack_1_damage": pick(0, "damage"), "attack_1_energy": pick(0, "cost") or [],
        "attack_2_name": pick(1, "name"), "attack_2_damage": pick(1, "damage"), "attack_2_energy": pick(1, "cost") or [],
        "ability": (src.get("abilities") or [{}])[0].get("name"), "attacks": attacks,
        "abilities": [{"name": a["name"], "text": a["text"]} for a in src.get("abilities") or []],
        "weakness": pair("weaknesses")[0]["type"] if src.get("weaknesses") else "", "weaknesses": pair("weaknesses"),
        "resistance": pair("resistances")[0]["type"] if src.get("resistances") else "", "resistances": pair("resistances"),
        "retreat_cost": src.get("convertedRetreatCost", 0),
        "image": (src.get("images") or {}).get("small") or "/static/card_images/" + images.get(kind, "placeholder_pokemon.svg"),
        "rarity": RARITY.get(src.get("rarity"), "Special" if "Rare" in (src.get("rarity") or "") else "Common"),
        "rule": "n/a", "category": "n/a", "expansion": code, "collection_no": src["number"], "effect": text,
        "effects": [{"text": text, "type": {"Supporter": "SUPPORTER_EFFECT", "Stadium": "STADIUM_EFFECT"}.get(subtypes[0], "ITEM_EFFECT")}] if kind == "trainer" else [],
    }


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    source = sys.argv[1]
    with open(DATASET, encoding="utf-8") as f:
        cards = json.load(f)["cards"]
    with open(os.path.join(source, "sets", "en.json"), encoding="utf-8") as f:
        sets = sorted(json.load(f), key=lambda s: s["releaseDate"])
    prints = {}
    for s in sets:
        with open(os.path.join(source, "cards", "en", f"{s['id']}.json"), encoding="utf-8") as f:
            for card in json.load(f):
                prints[(s.get("ptcgoCode"), card["number"].lstrip("0"))] = card

    known = {same_card(c) for c in cards}
    next_id = max(int(c["card_id"]) for c in cards if str(c["card_id"]).isdigit()) + 1
    added = collections.Counter()
    for s in sets:
        if s["releaseDate"] < FIRST_NEW_RELEASE:
            continue
        with open(os.path.join(source, "cards", "en", f"{s['id']}.json"), encoding="utf-8") as f:
            for src in json.load(f):
                # Reprints of old cards for collectors have no mark and cannot be played in Standard
                if not src.get("regulationMark"):
                    continue
                card = convert(src, s.get("ptcgoCode") or s["id"].upper(), str(next_id))
                if card is None or same_card(card) in known:
                    continue
                known.add(same_card(card))
                card["regulation_mark"] = src["regulationMark"]
                cards.append(card)
                next_id += 1
                added[f"{s['name']} ({s['releaseDate']})"] += 1

    names = {c["name"].replace("’", "'").lower() for c in cards}
    released = {s.get("ptcgoCode"): s["releaseDate"] for s in sets}
    for name in CLASSICS:
        found = [(code, card) for (code, _), card in prints.items() if code and card["name"].split(" (")[0].replace("’", "'") == name and card["supertype"] != "Energy"]
        found = [(code, card) for code, card in found if card["supertype"] == "Trainer" or card.get("attacks")]
        if name.lower() in names or not found:
            continue
        code, src = max(found, key=lambda item: (item[1].get("regulationMark") or "", released.get(item[0]) or "", -len(item[1]["number"])))
        card = convert({**src, "name": name}, code, str(next_id))
        card["regulation_mark"] = src.get("regulationMark")
        cards.append(card)
        next_id += 1
        added["Classic cards for the built-in decks"] += 1

    # Trainers and Energy stay legal in every print as long as one print of the same name is legal
    legal_names = {c["name"].replace("’", "'") for c in prints.values() if c["supertype"] != "Pokémon" and (c.get("regulationMark") or "") >= FIRST_LEGAL_MARK}
    for c in cards:
        src = prints.get((c["expansion"], str(c["collection_no"]).lstrip("0")))
        same = src and src["name"].replace("’", "'").lower() == c["name"].replace("’", "'").lower()
        mark = c.get("regulation_mark") or (src.get("regulationMark") if same else None)
        c["regulation_mark"] = mark
        basic_energy = "Basic Energy" in c["subtypes"]
        # None: the print was not found (some promos), so its mark is not known
        c["standard_legal"] = None if not mark and not basic_energy and not same else bool(basic_energy or (mark and mark >= FIRST_LEGAL_MARK) or (c["card_type"] != "pokemon" and c["name"].replace("’", "'") in legal_names))

    with open(DATASET, "w", encoding="utf-8") as f:
        json.dump({"cards": cards}, f, ensure_ascii=False, indent=1)
    print(f"{sum(added.values())} cards added, {len(cards)} in total, {sum(c['standard_legal'] is True for c in cards)} legal in Standard")
    for name, count in added.items():
        print(f"  {count:4}  {name}")


if __name__ == "__main__":
    main()
