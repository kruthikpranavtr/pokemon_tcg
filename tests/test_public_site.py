"""The public page (site/) must complete decks like the Python model does."""
import json
import subprocess

import pytest

from tools.build_site import ROOT, build

SCRIPT = """
import { prepare, complete } from './deck.js';
import { readFileSync } from 'node:fs';
const data = JSON.parse(readFileSync(0, 'utf8')), model = prepare(data);
let seed = 1; const random = () => (seed = seed * 16807 % 2147483647) / 2147483647;
let found = 0, tests = 60, bad = 0;
for (let t = 0; t < tests; t++) {
  const row = Math.floor(random() * data.decks.length), cards = [];
  model.rows[row].forEach((n, i) => { for (let k = 0; k < n; k++) cards.push(i); });
  for (let i = cards.length - 1; i > 0; i--) { const j = Math.floor(random() * (i + 1)); [cards[i], cards[j]] = [cards[j], cards[i]]; }
  const count = list => list.reduce((m, i) => m.set(i, (m.get(i) || 0) + 1), new Map());
  const gone = count(cards.slice(0, 20)), have = count(cards.slice(20)), { deck } = complete(model, have, { skip: row });
  if ([...deck.values()].reduce((a, b) => a + b, 0) !== 60) bad++;
  for (const [i, n] of gone) found += Math.min(n, (deck.get(i) || 0) - (have.get(i) || 0));
}
console.log(JSON.stringify({ found: found / tests / 20, bad }));
"""


def test_site_data_is_complete():
    data = build()
    assert len(data["decks"]) == 516 and len(data["types"]) >= 10
    assert all(sum(deck["cards"][1::2]) == 60 for deck in data["decks"])
    assert all(sum(kind["list"][1::2]) == 60 for kind in data["types"])


def test_saved_data_is_current():
    assert json.loads((ROOT / "site" / "data.json").read_text(encoding="utf-8")) == build(), "Run: python tools/build_site.py"


def test_browser_deck_completer_finds_hidden_cards():
    try:
        run = subprocess.run(["node", "--input-type=module", "-e", SCRIPT], input=json.dumps(build()), capture_output=True, text=True, cwd=ROOT / "site", timeout=120)
    except FileNotFoundError:
        pytest.skip("Node.js is not installed")
    assert run.returncode == 0, run.stderr
    result = json.loads(run.stdout)
    assert result["bad"] == 0 and result["found"] > 0.78, result
