// The deck completer of src/models/deck_optimizer.py, in the browser.
export function prepare(data) {
  const width = data.cards.length;
  const rows = data.decks.map(deck => {
    const row = new Float32Array(width);
    for (let i = 0; i < deck.cards.length; i += 2) row[deck.cards[i]] += deck.cards[i + 1];
    return row;
  });
  // A card that few decks play says more about the deck than Ultra Ball does
  const weight = data.cards.map((_, i) => Math.log(rows.length / Math.max(1, rows.filter(r => r[i] > 0).length)) + 0.05);
  return { data, rows, weight };
}

export const limitOf = card => (card.basic ? 60 : card.ace ? 1 : 4);

export function complete({ data, rows, weight }, have, { size = 60, skip = -1, neighbours = 12 } = {}) {
  const overlap = rows.map((row, r) => {
    if (r === skip) return -1;
    let sum = 0;
    for (const [i, count] of have) sum += Math.min(row[i], count) * weight[i];
    return sum;
  });
  const order = rows.map((_, r) => r).sort((a, b) => overlap[b] - overlap[a] || a - b).slice(0, neighbours);
  const share = order.map(r => Math.max(overlap[r], 1e-3));
  const total = share.reduce((a, b) => a + b, 0);
  const expected = data.cards.map((_, i) => order.reduce((sum, r, n) => sum + rows[r][i] * share[n] / total, 0));

  const deck = new Map(have);
  let ace = [...deck.keys()].some(i => data.cards[i].ace);
  let left = size - [...deck.values()].reduce((a, b) => a + b, 0);
  while (left > 0) {
    let best = -1, most = -Infinity;
    data.cards.forEach((card, i) => {
      const now = deck.get(i) || 0;
      if (card.unknown || now >= limitOf(card) || (card.ace && ace)) return;
      if (expected[i] - now > most + 1e-6) { most = expected[i] - now; best = i; }
    });
    deck.set(best, (deck.get(best) || 0) + 1);
    ace = ace || !!data.cards[best].ace;
    left--;
  }
  return { deck, similar: order.filter((_, n) => overlap[order[n]] > 0).map(r => data.decks[r]) };
}
