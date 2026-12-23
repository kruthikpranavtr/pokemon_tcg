# Pokémon TCG practice arena

Play a 60-card match in the browser against a computer opponent, with advice for every move. Open packs, collect cards,
build decks, and see what tournament players use now. Fan-made, not an official Pokémon product.

**Deck helper without a server:** https://kruthikpranavtr.github.io/pokemon_tcg/ shows the decks that players use now and finishes your deck.
Its files are in `site/`. After the data changes, run `python tools/build_site.py`.

## Start

```bash
pip install -r requirements.txt
python run_server.py
```

Open http://localhost:8000 and choose **Practice match with a ready deck**. No account is needed for that.
API documentation: http://localhost:8000/docs

## What the AI does

**Match advisor.** For every legal move it copies the match, shuffles the cards that you cannot see, plays the rest of the
turn and the opponent's reply on the real rules, and asks a small neural network how good the new position is. It never looks
at hidden cards. The simple move stays first unless another one is clearly better.

The network was trained on 14,400 simulated matches (2026-12-23).

| Player against the built-in opponent | Matches won |
|---|---|
| Random moves | 28% ± 3 |
| Simple fixed rules | 74% ± 3 |
| Match advisor | 81% ± 3 |

In matches that were kept out of training it names the winner in 82% of the positions (always giving the same answer: 76%).

**Deck builder.** `data/tournament_decks.json` has all 516 decks published for the Las Vegas Regional Championship (3 December 2026).
For your cards it finds the most similar decks and adds what they play. Test: hide 20 cards of a real deck and let it
fill the gaps from the other decks. It finds 84% of them. Adding the most popular cards finds 22%.

**Limits.** The chances are measured against this app's opponent and its simplified rules: card effects are only partly simulated,
type advantage is 50% more damage, and each knockout takes one Prize. They do not predict a real tournament match.

## Data

| File | Content | Source |
|---|---|---|
| `data/cards_dataset.json` | 1,682 cards up to Delta Reign, with regulation mark and Standard legality | [pokemon-tcg-data](https://github.com/PokemonTCG/pokemon-tcg-data) |
| `data/tournament_decks.json` | 516 decks | [Limitless TCG](https://limitlesstcg.com/tournaments/587/decklists) |
| `data/tournament_meta.json` | Most played decks, 23 December 2026 | [Limitless TCG](https://limitlesstcg.com/decks) |

After a new set comes out: run `update_cards.py` (see the top of the file), then train again.

```bash
pip install -r requirements-dev.txt
python -m src.train_match_advisor          # about 40 minutes on 2 cores; --quick for a short trial
python -m pytest
```

The training saves the new network only if it plays better than the saved one (`--force` skips that check).

## API

Send the key in the `X-API-Key` header. The demo key is `tcg-live-secret-key-2026`; set your own with `POKEMON_TCG_API_KEY`.

| Request | Answer |
|---|---|
| `POST /api/v1/recommend-move` | Ranked moves for a position that you describe |
| `POST /analyze` | Full report for a position (no key needed) |
| `POST /api/v1/optimize-deck` | 60 cards around your `seed_cards` |
| `GET /api/v1/meta/decks` | Most played decks with a real list each |
| `POST /api/v1/match/start`, `/draw`, `/play`, `/attack`, `/end-turn` | Play a match |

`python demo_api_recommendation.py` shows a complete request. If a card is not in the card list, the answer says so in `warnings`.

## Put it online

The app needs a server, so GitHub Pages cannot run it. The `Dockerfile` works on any container host. Accounts are stored in the
file named by `POKEMON_TCG_DB`; keep it on a disk that survives restarts. It is not part of this repository.

## Code

- `src/engine/tcg_match_engine.py`: match rules and the computer opponent
- `src/models/match_advisor.py`, `src/match_analysis.py`: look-ahead, network and report
- `src/train_match_advisor.py`: self-play training and evaluation
- `src/models/deck_optimizer.py`: deck builder
- `src/api.py`, `src/dashboard_template.py`: server and page
- `src/tcg_ai/`, `src/models/card_vision_gnn.py`, `old_scripts/`: earlier experiments that the app does not use

## Put it online

[Deploy to Render](https://render.com/deploy?repo=https://github.com/kruthikpranavtr/pokemon_tcg) reads `render.yaml` and starts the site with its server. Render asks for nothing.
The free plan sleeps after 15 minutes without visitors, so the first page can take about a minute.
