"""The card list used by the server, the training script and the tests, so that all three play the same cards."""
import json
import os
import sqlite3
from typing import Any, Dict

from src.engine.energy_config import CANONICAL_BASIC_ENERGIES

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CARDS_FILE = os.path.join(BASE_DIR, "data", "cards_dataset.json")
DB_FILE = os.environ.get("POKEMON_TCG_DB") or os.path.join(BASE_DIR, "data", "pokemon_tcg.db")


def load_card_db(with_database: bool = True) -> Dict[str, Dict[str, Any]]:
    with open(CARDS_FILE, encoding="utf-8") as f:
        cards = {str(c["card_id"]): c for c in json.load(f)["cards"]}

    # The database adds cards that only it knows. It never replaces a card of the list:
    # its rows have no subtypes, and without those the one-Supporter-per-turn rule did not work.
    if with_database and os.path.exists(DB_FILE):
        try:
            conn = sqlite3.connect(DB_FILE)
            conn.row_factory = sqlite3.Row
            rows = [dict(r) for r in conn.execute("SELECT * FROM master_cards")]
            conn.close()
        except sqlite3.Error as e:
            print(f"Notice: the card table could not be read: {e}")
            rows = []
        for row in rows:
            card_id = str(row.get("card_id") or "").strip()
            if not card_id or card_id in cards:
                continue
            try:
                extra = json.loads(row.get("raw_json") or "{}")
                row["attacks"] = json.loads(row.get("attacks_json") or "[]")
            except ValueError:
                extra, row["attacks"] = {}, []
            row["card_name"] = row.get("name") or row.get("card_name") or ""
            cards[card_id] = {**extra, **{k: v for k, v in row.items() if v not in (None, "")}}

    for energy_type, energy in CANONICAL_BASIC_ENERGIES.items():
        for key in (energy["card_id"], energy["card_name"], energy["card_name"].lower(), f"{energy_type.lower()} energy", f"basic {energy_type.lower()} energy"):
            cards[key] = dict(energy)
    return cards
