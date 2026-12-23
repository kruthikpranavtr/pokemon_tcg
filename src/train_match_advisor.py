"""
Trains the match advisor on simulated matches and measures it on matches it has not seen.

    python -m src.train_match_advisor            # about 15 minutes on two CPU cores
    python -m src.train_match_advisor --quick    # small run to check that everything works

1. Play matches on the real match engine with random and simple players.
2. Learn "does the player win from this position?" from how those matches ended.
3. Play again with the learned network choosing the moves, and learn from the better matches too.
4. Test on new matches: accuracy, calibration, and how often each player wins.

New weights are saved only if the new network wins more matches than the saved one.
Needs scikit-learn for training only: pip install scikit-learn
"""
import argparse
import os
os.environ.setdefault("OMP_NUM_THREADS", "1")  # one thread per process: the processes already use every core
import json
import random
import sys
import time
from multiprocessing import Pool, cpu_count

import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from src.card_store import load_card_db  # noqa: E402
from src.engine.tcg_match_engine import TCGMatchEngine  # noqa: E402
from src.models.match_advisor import FEATURE_NAMES, WEIGHTS_FILE, ValueNet, apply_action, features, rank_actions, simple_player, visible_state  # noqa: E402

MAX_STEPS = 700
ENGINE = None


def make_engine() -> TCGMatchEngine:
    global ENGINE
    if ENGINE is None:
        ENGINE = TCGMatchEngine(load_card_db(with_database=False))
    return ENGINE


def play(job):
    """One match. Returns the positions, the result and which player made the moves."""
    seed, policy, layers, epsilon, samples = job
    random.seed(seed)
    rng = random.Random(seed + 1)
    engine = make_engine()
    decks = list(engine.get_meta_decks())
    own = None if rng.random() < 0.25 else engine.generate_rule_based_random_deck()["cards"]
    engine.reset_match(player_deck_id=rng.choice(decks), custom_player_deck=own, auto_place_player=True)
    rows, turn = [], None
    for _ in range(MAX_STEPS):
        if engine.winner:
            break
        if engine.turn_number != turn:  # one position per turn: this is where the network is asked
            turn = engine.turn_number
            rows.append(features(visible_state(engine)))
        actions = engine.get_available_legal_actions()
        if policy == "random" or rng.random() < epsilon:
            action = rng.choice(actions)
        elif policy == "simple":
            action = simple_player(engine, actions, rng)
        else:
            ranked = rank_actions(engine, actions, layers, samples)
            action = ranked[0][0] if ranked else {"action_type": "END_TURN"}
        apply_action(engine, action)
    return np.array(rows, np.float32), engine.winner == "Player", policy, bool(engine.winner)


def run(pool, count, policy, seed, net=None, epsilon=0.0, samples=3):
    jobs = [(seed + i * 7, policy, net, epsilon, samples) for i in range(count)]
    return list(pool.imap_unordered(play, jobs, chunksize=8))


def fit(matches, seed=0):
    from sklearn.neural_network import MLPClassifier
    matches = [m for m in matches if m[3]]  # a match that did not finish says nothing about who wins
    x = np.concatenate([m[0] for m in matches])
    y = np.concatenate([np.full(len(m[0]), m[1]) for m in matches]).astype(int)
    mean, std = x.mean(0), x.std(0) + 1e-3
    model = MLPClassifier((48, 24), alpha=1e-3, batch_size=512, learning_rate_init=1e-3, max_iter=25, random_state=seed)
    model.fit((x - mean) / std, y)
    net = object.__new__(ValueNet)
    net.mean, net.std, net.info = mean.astype(np.float32), std.astype(np.float32), {}
    net.layers = [(w.astype(np.float32), b.astype(np.float32)) for w, b in zip(model.coefs_, model.intercepts_)]
    return net


def score(net, matches):
    """Prediction quality on whole matches that were kept out of training."""
    matches = [m for m in matches if m[3]]
    x = np.concatenate([m[0] for m in matches])
    y = np.concatenate([np.full(len(m[0]), m[1]) for m in matches]).astype(float)
    p = net.predict(x)
    q = np.clip(p, 1e-6, 1 - 1e-6)
    bins = np.minimum((p * 10).astype(int), 9)
    gap = sum(abs(p[bins == b].mean() - y[bins == b].mean()) * (bins == b).mean() for b in range(10) if (bins == b).any())
    return {
        "positions": len(y),
        "accuracy": round(float(((p > 0.5) == (y > 0.5)).mean()), 3),
        "accuracy_always_same_answer": round(float(max(y.mean(), 1 - y.mean())), 3),
        "log_loss": round(float(-(y * np.log(q) + (1 - y) * np.log(1 - q)).mean()), 3),
        "calibration_gap": round(float(gap), 3),
    }


def win_rate(matches):
    """A match that is not finished after MAX_STEPS moves counts as not won."""
    n = len(matches)
    p = sum(m[1] for m in matches) / n
    return {"matches": n, "win_rate": round(p, 3), "plus_minus": round(1.96 * (p * (1 - p) / n) ** 0.5, 3), "unfinished": sum(not m[3] for m in matches)}


def save(net, info):
    data = {
        "features": FEATURE_NAMES, "info": info, "mean": net.mean.round(5).tolist(), "std": net.std.round(5).tolist(),
        "layers": [[w.round(5).tolist(), b.round(5).tolist()] for w, b in net.layers],
    }
    with open(WEIGHTS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--quick", action="store_true")
    parser.add_argument("--force", action="store_true", help="save even if the saved network plays better")
    args = parser.parse_args()
    size = 0.05 if args.quick else 1.0
    n = lambda full: max(40, int(full * size))
    start = time.time()
    with Pool(cpu_count()) as pool:
        train = run(pool, n(12000), "simple", 2_000_000, epsilon=0.15)
        net = fit(train)
        print(f"[{time.time() - start:.0f}s] first network from {len(train)} matches", flush=True)
        for generation in range(1, 3):
            new = run(pool, n(1200), "net", 3_000_000 + generation * 100_000, net, epsilon=0.1)
            train += new
            net = fit(train, generation)
            print(f"[{time.time() - start:.0f}s] generation {generation}: its matches {win_rate(new)}", flush=True)

        test = run(pool, n(600), "simple", 8_200_000, epsilon=0.1) + run(pool, n(400), "net", 8_400_000, net, epsilon=0.1)
        quality = score(net, test)
        games = {
            "random_moves": win_rate(run(pool, n(1000), "random", 9_000_000)),
            "simple_rules": win_rate(run(pool, n(1000), "simple", 9_000_000)),
            "advisor": win_rate(run(pool, n(600), "net", 9_000_000, net, samples=8)),
        }
        old = None
        if os.path.exists(WEIGHTS_FILE) and not args.force:
            try:
                old = win_rate(run(pool, n(600), "net", 9_000_000, ValueNet(), samples=8))
            except (ValueError, KeyError):
                old = None
    info = {"trained_on": time.strftime("%Y-%m-%d"), "training_matches": len(train), "held_out": quality, "win_rate_against_the_game_ai": games}
    print(json.dumps(info, indent=2))
    if old and not args.force and old["win_rate"] >= games["advisor"]["win_rate"]:
        print(f"Saved network plays as well or better ({old}). Nothing was changed.")
        return
    save(net, info)
    print(f"[{time.time() - start:.0f}s] saved {os.path.relpath(WEIGHTS_FILE)}")


if __name__ == "__main__":
    main()
