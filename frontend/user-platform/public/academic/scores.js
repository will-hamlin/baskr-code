export function presentScore(score) {
  const value = Math.round(Math.max(0, Math.min(1, score)) * 100);
  // Spread the visible screening range (35–100) across the full grey ramp.
  return { value, shade: Math.round(160 * Math.min(1, (100 - value) / 65)) };
}

export function highestRelevance(matches, cutoff = 0) {
  return matches.reduce((best, match) => match.score >= cutoff &&
    (!best || match.score > best.score) ? match : best, null);
}
