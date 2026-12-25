import { describe, expect, it } from 'vitest';
import { matchingPapers, countOptions } from '../public/academic/filters.js';

const papers = [
  { id:'a', title:'Gut atlas', authors:'Lee', topic:'Immune cells', label:'EXTENDS' },
  { id:'b', title:'Gut response', authors:'Chen', topic:'Metabolites', label:'ANSWERS' },
  { id:'c', title:'Neural tissue', authors:'Lee', topic:'Ageing', label:'BACKGROUND' },
];
const options = ['ALL','EXTENDS','ANSWERS','BACKGROUND','CONTRADICTS'];
describe('academic relation counts', () => {
  it('counts the search results without applying the selected relation', () => {
    const rows = matchingPapers(papers, { query:' GUT ', filter:'ANSWERS' });
    expect(countOptions(rows, 'label', options)).toEqual({ALL:2,EXTENDS:1,ANSWERS:1,BACKGROUND:0,CONTRADICTS:0});
  });
  it('scopes counts to the saved library and reflects removals', () => {
    const saved = new Set(['a','c']);
    expect(countOptions(matchingPapers(papers,{saved,page:'saved',query:'Lee'}),'label',options).ALL).toBe(2);
    saved.delete('a');
    expect(countOptions(matchingPapers(papers,{saved,page:'saved'}),'label',options)).toEqual({ALL:1,EXTENDS:0,ANSWERS:0,BACKGROUND:1,CONTRADICTS:0});
  });
  it('keeps zero counts and supports context types', () => {
    expect(countOptions([], 'label', options).ALL).toBe(0);
    expect(countOptions([{kind:'Question'},{kind:'Background'},{kind:'Question'}], 'kind', ['ALL','Question','Background'])).toEqual({ALL:3,Question:2,Background:1});
  });
});
