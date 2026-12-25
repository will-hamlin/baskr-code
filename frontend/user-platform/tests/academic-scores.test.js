import { expect, it } from 'vitest';
import { presentScore, highestRelevance } from '../public/academic/scores.js';

it('uses a 100-point display and gets darker as relevance increases', () => {
  expect(presentScore(.78).value).toBe(78);
  expect(presentScore(.46).shade).toBeGreaterThan(presentScore(.78).shade);
  expect(presentScore(1)).toEqual({value:100,shade:0});
});
it('selects the highest-scoring context regardless of input order', () => {
  const matches = [{text:'Lower',score:.46},{text:'Highest',score:.88},{text:'Middle',score:.78}];
  expect(highestRelevance(matches,.35)).toBe(matches[1]);
  expect(highestRelevance([], .35)).toBeNull();
  expect(highestRelevance([{score:.2}], .35)).toBeNull();
});
it('uses the full grey range between 35 and 100 without a weight rule', () => {
  expect(presentScore(.35)).toEqual({value:35,shade:160});
  expect(presentScore(.80)).toEqual({value:80,shade:49});
  expect(presentScore(0).shade).toBe(160);
});
