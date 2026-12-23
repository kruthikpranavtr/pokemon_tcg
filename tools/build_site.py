"""Writes the data file of the public page (site/data.json) from the card list and the tournament decks.

    python tools/build_site.py
    python -m http.server -d site 8080
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from src.models.deck_optimizer import BASIC_ENERGY, DeckOptimizerModel  # noqa: E402


def build() -> dict:
    read = lambda name: json.loads((ROOT / "data" / name).read_text(encoding="utf-8"))
    cards = {str(c["card_id"]): c for c in read("cards_dataset.json")["cards"]}
    meta = read("tournament_meta.json")
    model = DeckOptimizerModel(cards, meta)
    rows = []
    for key in model.keys:
        cid = model.main_print[key]
        card = cards.get(cid)
        kind = "E" if key in BASIC_ENERGY or (card and card["supertype"] == "Energy") else "P" if card and card["supertype"] == "Pokémon" else "T"
        rows.append({
            "name": BASIC_ENERGY.get(key) or (card or {}).get("name") or cid.removeprefix("x:"), "kind": kind,
            **({"basic": 1} if key in BASIC_ENERGY else {}),
            **({"ace": 1} if card and "ACE SPEC" in (card.get("subtypes") or []) else {}),
            **({} if card else {"unknown": 1}),
        })
    decks = []
    for deck in model.decks:
        counts = {}
        for cid, count in deck["cards"].items():
            i = model.index[model._key(cid)]
            counts[i] = counts.get(i, 0) + count
        decks.append({"place": deck["place"], "name": deck["archetype"], "cards": [n for pair in counts.items() for n in pair]})
    return {
        "event": model.source["event"], "date": model.source["date"], "format": model.source["format"], "source": model.source["source"],
        "updated": meta["updated_at"], "shareSource": meta["share_source"],
        "types": [
            {"name": a["name"], "share": a["meta_share"], "decks": a["decks_in_dataset"], "best": a["best_place"],
             "list": [n for item in a["core_cards"] for n in (model.index[model._key(item["card_id"])], item["count"])]}
            for a in meta["archetypes"]
        ],
        "cards": rows, "decks": decks,
    }


if __name__ == "__main__":
    out = ROOT / "site" / "data.json"
    out.write_text(json.dumps(build(), ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(out, out.stat().st_size // 1024, "KB")
