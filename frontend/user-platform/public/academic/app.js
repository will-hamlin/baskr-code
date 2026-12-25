import { papers } from './data.js?v=3';
import { matchingPapers, countOptions } from './filters.js';
import { presentScore, highestRelevance } from './scores.js?v=3';
import { enableLightDismiss } from './dialog-behavior.js';

const app = document.querySelector('#app');
const dialog = document.querySelector('#detail');
enableLightDismiss(dialog);
const escape = value => String(value).replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const read = (key, fallback) => {
  try { return JSON.parse(sessionStorage.getItem(`baskr:journal-index:${key}`)) ?? fallback; }
  catch { return fallback; }
};
const persist = (key, value) => {
  try { sessionStorage.setItem(`baskr:journal-index:${key}`, JSON.stringify(value)); }
  catch { notify('Changes are available until you reload this preview.'); }
};
const initialContext = [
  {id:'c1', kind:'Assumption', text:'Butyrate suppresses microglial activation across age groups.', note:'Review age, dose, and model choice when comparing results.'},
  {id:'c2', kind:'Question', text:'At which concentrations does butyrate alter alpha-synuclein assembly?', note:'Look for explicit concentration ranges and comparable experimental models.'},
  {id:'c3', kind:'Question', text:'Which microglial states mediate the gut–brain response?', note:'Prioritize methods that distinguish cell states.'},
  {id:'c4', kind:'Background', text:'Our lab studies the relationship between microbial metabolites and neuroinflammation.', note:'We use cell models to examine microglial activation and protein aggregation.'},
];
// Fictional screening snapshots. Scores are similarity values, not confidence.
// Keep the scored text stable when context is edited elsewhere in this preview.
const sampleCutoff = 0.35;
const sampleMatches = Object.fromEntries(Object.entries({
  p1: [['c1',0.78],['c4',0.46]], p2: [['c3',0.83],['c4',0.49]],
  p3: [['c2',0.88]], p4: [['c3',0.61],['c4',0.42]],
  p5: [['c4',0.55]], p6: [['c1',0.72]],
}).map(([id, matches]) => [id, matches.map(([contextId, score]) => ({
  ...initialContext.find(c => c.id === contextId), score,
}))]));
const storedSaved = read('saved', ['p2','p3','p4','p6']);
const storedContext = read('context', initialContext);
const state = {
  page: 'new', query:'', filter:'ALL', sort:'recent',
  condensed: read('condensed', false) === true,
  saved: new Set(Array.isArray(storedSaved) ? storedSaved.filter(id => papers.some(p => p.id === id)) : []),
  context: Array.isArray(storedContext) && storedContext.every(c => c && typeof c.id === 'string' && typeof c.text === 'string' && ['Assumption','Question','Background'].includes(c.kind)) ? storedContext : initialContext,
};
const noteDrafts = new Map();
let returnFocus;
let noticeTimer;
const name = label => ({CONTRADICTS:'Proposed contradiction', ANSWERS:'Proposed answer to open question', EXTENDS:'Possible extension of research', Question:'Open question'}[label] || label.charAt(0) + label.slice(1).toLowerCase());
const plural = (n, noun) => `${n} ${noun}${n === 1 ? '' : 's'}`;
const scoreBadge = score => {
  const {value,shade} = presentScore(score);
  return `<span class="relevance-score" style="--score-shade:rgb(${shade},${shade},${shade})" aria-label="Relevance score ${value} out of 100" title="Relevance score: ${value} / 100">${value}</span>`;
};
const savedButton = p => `<button class="text-button" data-save="${p.id}" aria-pressed="${state.saved.has(p.id)}" aria-label="${state.saved.has(p.id) ? 'Unsave' : 'Save'} ${escape(p.title)}">${state.saved.has(p.id) ? 'Saved' : 'Save paper'}</button>`;
const paperLink = () => `<a class="text-link paper-source" href="https://arxiv.org/abs/1706.03762" target="_blank" rel="noopener noreferrer" title="Placeholder: opens an example paper in a new tab">View paper <span aria-hidden="true">↗</span></a>`;
const titleButton = p => `<button class="paper-title" data-paper="${p.id}">${escape(p.title)}</button>`;
const relationBadge = p => `<span class="relation" data-relation="${escape(p.label)}">${name(p.label)}</span>`;
const removeButton = p => `<button class="text-button" data-remove="${p.id}" aria-label="Remove ${escape(p.title)} from saved papers">Remove</button>`;
const metadata = p => `<p class="metadata">${escape(p.authors)}<br>${escape(p.journal)} · ${p.date}${p.language === 'FR' ? ' · French' : ''}</p>`;
const accountPages = {account:'Account settings',instance:'Instance settings',notifications:'Notifications',team:'Team & access'};
const pageTitles = {new:'Flagged publications',saved:'Saved papers',context:'Lab context',...accountPages,logout:'Signed out'};

function researchSummary() {
  return `<div class="review-summary">
    <section class="activity" aria-label="Research activity — sample data"><dl><div><dt>Scanned · past 24h</dt><dd>1,284</dd></div><div><dt>Total papers saved by researchers</dt><dd>347</dd></div><div><dt>Last refresh</dt><dd>12 min ago</dd></div></dl></section>
    <p class="edition">Sunday, 6 September 2026<br><span>${plural(state.page === 'new' ? visiblePapers().length : papers.length,'paper')} · Newest first</span></p></div>`;
}

function header() {
  return `<div class="site-masthead"><header class="site-header"><a class="brand" href="#/" aria-label="baskr home"><img src="../shark-logo-white.png" alt=""><span>baskr</span></a>
    <nav aria-label="Main navigation">${[['new','#/','Research review'],['saved','#/saved','Saved papers'],['context','#/lab-context','Lab context']].map(([page,url,label])=>`<a href="${url}" ${state.page === page ? 'aria-current="page"' : ''}>${label}</a>`).join('')}</nav>
    ${researchSummary()}<details class="account-menu"><summary class="account-trigger" aria-label="Account menu for Neurobiology lab" title="Account menu"><svg class="profile-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><circle cx="12" cy="9" r="3"/><path d="M5 19c.8-3.2 3.1-5 7-5s6.2 1.8 7 5"/></svg></summary><div class="account-dropdown"><p>Neurobiology lab<span>Research workspace</span></p>${Object.entries(accountPages).map(([key,label])=>`<a href="#/${key}" ${state.page === key ? 'aria-current="page"' : ''}>${label}</a>`).join('')}<a class="logout-link" href="#/logout">Log out</a></div></details></header></div>`;
}

const settingFields = {
  account: {intro:'Your profile and reading preferences.',fields:[['displayName','Display name','Alex Morgan'],['email','Email address','alex.morgan@example.org','email'],['timezone','Time zone','America/Denver',['America/Denver','America/New_York','Europe/London']]]},
  instance: {intro:'How this workspace discovers and reviews publications.',fields:[['workspace','Workspace name','Neurobiology lab'],['cadence','Refresh schedule','Every 6 hours',['Every 6 hours','Every 12 hours','Daily']],['threshold','Relevance threshold','0.35','number']]},
  notifications: {intro:'Choose when research updates reach you.',fields:[['digest','Research digest','Daily',['Daily','Weekly','Off']],['teamUpdates','Team activity','Weekly',['Daily','Weekly','Off']]]},
};

function accountPage() {
  if (state.page === 'logout') return `<main id="main" class="index-page settings-page"><h1>Signed out</h1><p class="intro">This is the sign-out screen for the design preview.</p><a class="primary-button return-preview" href="#/">Return to preview</a></main>`;
  const heading = `<div class="page-heading"><div><h1>${pageTitles[state.page]}</h1><p class="intro">${settingFields[state.page]?.intro || 'The people who share this research workspace.'}</p></div></div>`;
  if (state.page === 'team') return `<main id="main" class="index-page settings-page">${heading}<div class="member-list">${[['Alex Morgan','Workspace owner'],['Jamie Chen','Researcher'],['Sam Patel','Researcher']].map(([person,role])=>`<div><span>${person}</span><span>${role}</span></div>`).join('')}</div><p class="table-foot">Sample team · Membership management will be available here.</p></main>`;
  const saved = read(`settings:${state.page}`, {});
  return `<main id="main" class="index-page settings-page">${heading}<form class="settings-form" data-settings="${state.page}">${settingFields[state.page].fields.map(([key,label,fallback,type])=>{
    const value = saved?.[key] ?? fallback;
    return `<label for="setting-${key}">${label}</label>${Array.isArray(type) ? `<select id="setting-${key}" name="${key}">${type.map(option=>`<option ${value===option?'selected':''}>${option}</option>`).join('')}</select>` : `<input id="setting-${key}" name="${key}" type="${type || 'text'}" value="${escape(value)}" ${type==='number'?'min="0" max="1" step="0.01"':''} required maxlength="150">`}`;
  }).join('')}<p class="table-foot">Design preview · Changes are saved in this tab only.</p><button class="primary-button" type="submit">Save changes</button></form></main>`;
}

function relationFilter(context = false) {
  const options = context ? ['ALL','Question','Assumption','Background'] : ['ALL','CONTRADICTS','EXTENDS','ANSWERS','BACKGROUND'];
  const rows = context ? state.context.filter(c => `${c.text} ${c.note || ''}`.toLocaleLowerCase().includes(state.query.trim().toLocaleLowerCase())) : matchingPapers(papers, state);
  const counts = countOptions(rows, context ? 'kind' : 'label', options);
  return `<label class="select-label"><span>${context ? 'Type' : 'Flag'}</span><select id="filter" aria-label="${context ? 'Type' : 'Flag'}" ${!context && state.filter !== 'ALL' ? `data-relation="${escape(state.filter)}"` : ''}>${options.map(o=>`<option value="${o}" ${state.filter === o ? 'selected' : ''}>${o === 'ALL' ? (context ? 'All types' : 'All flags') : name(o)} (${counts[o]})</option>`).join('')}</select></label>`;
}

function searchField(context = false) {
  return `<label class="search"><span class="sr-only">${context ? 'Search lab context' : 'Search papers'}</span><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="10" cy="10" r="6.5"/><path d="m15 15 5 5"/></svg><input id="search" type="search" placeholder="${context ? 'Search your context' : 'Search titles, authors, or topics'}" value="${escape(state.query)}"></label>`;
}

function savedControls() {
  return `<div class="page-controls">${relationFilter()}<label class="select-label"><span class="sr-only">Sort</span><select id="sort" aria-label="Sort"><option value="recent">Newest published</option><option value="title" ${state.sort === 'title' ? 'selected' : ''}>Title A–Z</option><option value="relevance" ${state.sort === 'relevance' ? 'selected' : ''}>Highest relevance</option></select></label><label class="select-label"><span class="sr-only">Saved paper view</span><select id="view" name="saved-view" aria-label="Saved paper view"><option value="detailed" ${!state.condensed?'selected':''}>Detailed</option><option value="condensed" ${state.condensed?'selected':''}>Condensed</option></select></label></div>`;
}

function visiblePapers() {
  const rows = matchingPapers(papers, state).filter(p => state.filter === 'ALL' || state.filter === p.label);
  if (state.sort === 'relevance') return rows.sort((a,b) =>
    (highestRelevance(sampleMatches[b.id] || [], sampleCutoff)?.score ?? -1) -
    (highestRelevance(sampleMatches[a.id] || [], sampleCutoff)?.score ?? -1));
  return state.sort === 'title' ? rows.sort((a,b)=>a.title.localeCompare(b.title)) : rows;
}

function empty(message) {
  return `<div class="empty"><h2>${message}</h2><p>Try a different search or filter.</p><button class="text-button" data-reset>Clear filters</button></div>`;
}

function home() {
  const rows = visiblePapers();
  return `<main id="main" class="journal review-page"><div class="page-heading"><h1>Flagged publications</h1>${searchField()}<div class="page-controls">${relationFilter()}</div></div>
    <div class="review-columns"><div>Publication</div><div class="context-column-heading">Matched context &amp; relevance score</div></div>
    <section class="review-list" aria-label="New research papers">${rows.length ? rows.map(p=>`<article class="journal-paper"><div class="paper-body"><div class="paper-top"><span class="relation" data-relation="${escape(p.label)}">${name(p.label)}</span></div><h2>${titleButton(p)}</h2>${metadata(p)}<p class="reason">${escape(p.reason)}</p><div class="paper-actions">${paperLink()}${savedButton(p)}</div></div><aside class="context-matches" aria-label="Matched context for ${escape(p.title)}"><h3>Matched context &amp; relevance score</h3>${(sampleMatches[p.id] || []).filter(c=>c.score >= sampleCutoff).map(c=>`<div class="context-match"><div class="match-meta"><span>${name(c.kind)}</span>${scoreBadge(c.score)}</div><p>${escape(c.text)}</p></div>`).join('')}</aside></article>`).join('') : empty('No matching papers')}</section></main>`;
}

function saved() {
  const rows = visiblePapers();
  return `<main id="main" class="index-page saved-page"><div class="page-heading"><h1>Saved papers <span class="saved-count">(${state.saved.size})</span></h1>${searchField()}${savedControls()}</div>
    ${rows.length ? savedContent(rows) : state.saved.size ? empty('No matching saved papers') : '<div class="empty"><h2>Your library starts here.</h2><p>Save a paper from your research review to find it here.</p><a class="text-link" href="#/">Browse new papers →</a></div>'}
    <p class="table-foot">${plural(rows.length,'paper')} shown</p></main>`;
}

function savedContent(rows) {
  if (state.condensed) return `<div class="condensed-scroll" role="region" aria-label="Condensed saved papers" tabindex="0"><table class="condensed-table"><caption class="sr-only">Saved papers, condensed view</caption><colgroup><col style="width:35%"><col style="width:22%"><col style="width:30%"><col style="width:13%"></colgroup><thead><tr><th scope="col">Title</th><th scope="col">Flag</th><th scope="col">Most relevant context</th><th scope="col">Relevance score</th></tr></thead><tbody>${rows.map(p=>{
    const match = highestRelevance(sampleMatches[p.id] || [], sampleCutoff);
    return `<tr><td>${titleButton(p)}</td><td>${relationBadge(p)}</td><td>${match ? escape(match.text) : 'No matching context'}</td><td>${match ? scoreBadge(match.score) : '—'}</td></tr>`;
  }).join('')}</tbody></table></div>`;
  return `<section class="saved-list" aria-label="Saved research papers">${rows.map(p=>`<article class="saved-paper"><div class="saved-paper-info"><h2>${titleButton(p)}</h2>${metadata(p)}<div class="paper-actions">${paperLink()}${removeButton(p)}</div></div><div class="saved-reason">${relationBadge(p)}<p>${escape(p.reason)}</p><div class="saved-context">${(sampleMatches[p.id] || []).filter(c=>c.score>=sampleCutoff).map(c=>`<div><span>${name(c.kind)}</span><p>${escape(c.text)}</p></div>`).join('')}</div></div></article>`).join('')}</section>`;
}

function context() {
  const q = state.query.trim().toLocaleLowerCase();
  const rows = state.context.filter(c=>(state.filter === 'ALL' || c.kind === state.filter) && `${c.text} ${c.note || ''}`.toLocaleLowerCase().includes(q));
  return `<main id="main" class="index-page context-page"><div class="page-heading"><h1>Lab context</h1>${searchField(true)}<div class="page-controls context-controls">${relationFilter(true)}<button class="primary-button" data-add>Add context</button></div></div>
    ${rows.length ? `<div class="condensed-scroll" role="region" aria-label="Lab context" tabindex="0"><table class="context-index condensed-table"><caption class="sr-only">Lab research context</caption><colgroup><col style="width:16%"><col style="width:76%"><col style="width:8%"></colgroup><thead><tr><th scope="col">Type</th><th scope="col">Research context</th><th scope="col"><span class="sr-only">Actions</span></th></tr></thead><tbody>${rows.map(c=>`<tr><td><span class="context-kind">${name(c.kind)}</span></td><td><h2>${escape(c.text)}</h2>${c.note ? `<p class="context-note">${escape(c.note)}</p>` : ''}</td><td><button class="text-button" data-edit="${escape(c.id)}" aria-label="Edit ${escape(c.text)}">Edit</button></td></tr>`).join('')}</tbody></table></div>` : empty('No matching context')}
    <p class="table-foot">${plural(rows.length,'context item')}</p></main>`;
}

function render() {
  const active = document.activeElement;
  const focusId = active?.id;
  const start = active?.selectionStart;
  const end = active?.selectionEnd;
  app.innerHTML = `${header()}${({new:home,saved,context}[state.page] || accountPage)()}<footer class="site-footer"><span>baskr</span><span>Design preview · Fictional research</span></footer>`;
  app.querySelector('main').tabIndex = -1;
  document.title = `baskr — ${pageTitles[state.page]}`;
  if (['search','filter','sort','view'].includes(focusId)) {
    const field = document.getElementById(focusId);
    field?.focus();
    if (focusId === 'search' && start != null) field?.setSelectionRange(start,end);
  }
}

function notify(message) {
  const el = document.querySelector('#notice');
  el.textContent = message;
  el.classList.add('visible');
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(()=>el.classList.remove('visible'),3000);
}

function showDialog(html) {
  returnFocus = document.activeElement;
  dialog.innerHTML = `<div class="dialog-bar"><button class="text-button" data-close aria-label="Close dialog">Close ×</button></div>${html}`;
  dialog.showModal();
}

function openPaper(id) {
  const p = papers.find(p=>p.id === id);
  if (!p) return;
  const note = noteDrafts.get(id) ?? read(`note:${id}`, '');
  showDialog(`<article class="paper-detail"><div class="eyebrow">${relationBadge(p)}</div><h1 id="dialog-title">${escape(p.title)}</h1>${metadata(p)}<div class="paper-actions">${paperLink()}</div><section class="assessment"><h2>Why it matters to your lab</h2><p>${escape(p.reason)}</p></section><section><h2>Abstract</h2><p>${escape(p.abstract)}</p></section><section><h2>Your research context</h2><blockquote>${escape(p.context)}</blockquote></section><div class="detail-save">${savedButton(p)}</div><form data-note-form="${id}" class="note-form"><label for="reading-note">Reading note</label><textarea id="reading-note" rows="3" data-note-draft="${id}" placeholder="What would you like to revisit?">${escape(note)}</textarea><button class="secondary-button" type="submit">Save note</button></form></article>`);
}

function editContext(id) {
  const c = state.context.find(c=>c.id === id);
  showDialog(`<form class="context-form" data-context-form="${c ? escape(c.id) : ''}"><h1 id="dialog-title">${c ? 'Edit' : 'Add'} context</h1><label for="context-kind">Type</label><select id="context-kind" name="kind">${['Question','Assumption','Background'].map(k=>`<option value="${k}" ${c?.kind === k ? 'selected' : ''}>${name(k)}</option>`).join('')}</select><label for="context-text">Research context</label><textarea id="context-text" name="text" rows="4" maxlength="1200" required placeholder="Write one question, assumption, or background statement.">${escape(c?.text || '')}</textarea><label for="context-note">Additional detail <span class="muted">(optional)</span></label><textarea id="context-note" name="note" rows="3" maxlength="1600">${escape(c?.note || '')}</textarea><div class="form-actions"><button class="primary-button" type="submit">Save context</button><button class="text-button" type="button" data-close>Cancel</button></div></form>`);
}

function toggleSave(id, remove = false) {
  if (!papers.some(p=>p.id === id)) return;
  if (remove || state.saved.has(id)) state.saved.delete(id); else state.saved.add(id);
  persist('saved', [...state.saved]);
  if (dialog.open) {
    const button = dialog.querySelector('[data-save]');
    if (button) {
      button.textContent = state.saved.has(id) ? 'Saved' : 'Save paper';
      button.setAttribute('aria-pressed',String(state.saved.has(id)));
      button.setAttribute('aria-label',`${state.saved.has(id) ? 'Unsave' : 'Save'} ${papers.find(p=>p.id === id).title}`);
    }
  }
  render();
  notify(state.saved.has(id) ? 'Paper saved in this preview.' : 'Paper removed from saved papers.');
}

document.addEventListener('click', event => {
  const account = document.querySelector('.account-menu');
  if (account?.open && !account.contains(event.target)) account.open = false;
  if (event.target.closest('.skip-link')) {
    event.preventDefault();
    document.querySelector('main').focus();
    return;
  }
  const button = event.target.closest('button');
  if (!button) return;
  if (button.hasAttribute('data-close')) dialog.close();
  else if (button.dataset.paper) openPaper(button.dataset.paper);
  else if (button.dataset.save) toggleSave(button.dataset.save);
  else if (button.dataset.remove) toggleSave(button.dataset.remove,true);
  else if (button.dataset.edit) editContext(button.dataset.edit);
  else if (button.hasAttribute('data-add')) editContext();
  else if (button.hasAttribute('data-reset')) { state.query=''; state.filter='ALL'; render(); document.querySelector('#search')?.focus(); }
});
document.addEventListener('input', event => {
  if (event.target.id === 'search') { state.query=event.target.value; render(); }
  if (event.target.dataset.noteDraft) noteDrafts.set(event.target.dataset.noteDraft,event.target.value);
});
document.addEventListener('change', event => {
  if (event.target.name === 'saved-view') { state.condensed=event.target.value === 'condensed'; persist('condensed',state.condensed); render(); }
  if (event.target.id === 'filter') { state.filter=event.target.value; render(); }
  if (event.target.id === 'sort') { state.sort=event.target.value; render(); }
});
document.addEventListener('submit', event => {
  const form = event.target;
  if (form.hasAttribute('data-settings')) {
    event.preventDefault();
    persist(`settings:${form.dataset.settings}`, Object.fromEntries(new FormData(form)));
    notify('Settings saved in this preview.');
  } else if (form.hasAttribute('data-note-form')) {
    event.preventDefault();
    persist(`note:${form.dataset.noteForm}`,form.querySelector('textarea').value);
    notify('Reading note saved in this preview.');
  } else if (form.hasAttribute('data-context-form')) {
    event.preventDefault();
    const values = new FormData(form);
    const text = String(values.get('text')).trim();
    if (!text) { form.querySelector('[name=text]').focus(); return; }
    const id = form.dataset.contextForm || `c-${crypto.randomUUID()}`;
    const item = {id,kind:String(values.get('kind')),text,note:String(values.get('note')).trim()};
    const index = state.context.findIndex(c=>c.id === id);
    if (index >= 0) state.context[index]=item; else state.context.push(item);
    persist('context',state.context);
    dialog.close(); render(); notify('Context saved in this preview.');
  }
});
dialog.addEventListener('close',()=>{
  if (returnFocus?.isConnected) returnFocus.focus();
  else if (returnFocus?.dataset.paper) document.querySelector(`[data-paper="${returnFocus.dataset.paper}"]`)?.focus();
  else document.querySelector('nav [aria-current=page]')?.focus();
});

function route() {
  if (dialog.open) dialog.close();
  const path = location.hash.slice(2);
  state.page = path === 'lab-context' ? 'context' : Object.hasOwn(pageTitles,path) ? path : 'new';
  state.query=''; state.filter='ALL'; state.sort='recent';
  render(); window.scrollTo(0,0);
}
window.addEventListener('hashchange',route);
document.addEventListener('keydown', event => {
  const account = document.querySelector('.account-menu');
  if (event.key === 'Escape' && account?.open) {
    account.open = false;
    account.querySelector('summary').focus();
  }
});
route();
