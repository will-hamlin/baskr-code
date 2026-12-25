// Facet counts use the search and current library, before the selected relation.
export function matchingPapers(papers, { query = '', page = 'new', saved = new Set() }) {
  const q = query.trim().toLocaleLowerCase();
  return papers.filter(p => (page !== 'saved' || saved.has(p.id)) &&
    `${p.title} ${p.authors} ${p.topic}`.toLocaleLowerCase().includes(q));
}

export function countOptions(rows, key, options) {
  return Object.fromEntries(options.map(option => [option,
    option === 'ALL' ? rows.length : rows.filter(row => row[key] === option).length,
  ]));
}
