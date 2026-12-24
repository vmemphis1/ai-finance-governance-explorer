import { el, loading, toast } from '../dom.js';
import { api } from '../api.js';
import { openDocument } from '../viewer.js';
import { openInspector } from '../inspector.js';

const button = (text, onclick) => el('button', { class: 'ghost-btn', type: 'button', onclick }, text);
const time = (iso) => new Date(iso).toLocaleString();
const states = ['pending', 'deferred', 'accepted', 'rejected'];
const choice = (value) => el('option', { value }, value);
const link = (iri, label) => button(label || iri.split('#').pop(), () => openInspector(iri));

function side(row, title, fields, replacements) {
  const pane = el('section', { class: 'review-side' }, el('h4', {}, title));
  if (!row) {
    pane.append('No record in this snapshot.');
    return pane;
  }
  const doc = row.document || (row.localPath ? row : null);
  if (row.exactText) pane.append(el('blockquote', { class: fields.includes('exactText') ? 'delta' : '' }, row.exactText));
  if (doc?.actualSha256) {
    const snapshotFile = doc.actualSha256 + '.' + doc.localPath.split('.').pop().toLowerCase();
    pane.append(button('Preview saved copy', () => openDocument({ ...doc, snapshotFile }, {
      page: row.pdfPage, quote: row.exactText, caption: row.pageReference,
    })));
  }
  const details = el('dl');
  for (const [key, value] of Object.entries({ ...row, replacedBy: replacements })) {
    if (['document', 'exactText', 'claims', 'excerpts', 'confidenceBand', 'curie', 'pdfPage'].includes(key)
        || value == null || (Array.isArray(value) && !value.length)) continue;
    const label = key.replace(/([A-Z])/g, ' $1').toLowerCase();
    details.append(el('dt', {}, label), el('dd', { class: fields.includes(key) ? 'delta' : '' },
      Array.isArray(value) ? value.map((iri) => link(iri)) : String(value)));
  }
  pane.append(details);
  if (row.document) pane.append(el('div', {}, row.document.label, ' · ', row.document.archiveStatus),
    el('code', {}, row.document.actualSha256));
  if (row.excerpts?.length) pane.append(el('h4', {}, 'Linked excerpts'), el('div', { class: 'review-actions' },
    row.excerpts.map((iri) => link(iri))));
  const claims = Object.entries(row.claims);
  pane.append(el('h4', {}, 'Directly supported records'),
    claims.length ? el('div', { class: 'review-actions' }, claims.map(([iri, label]) => link(iri, label)))
      : 'No direct evidence links.');
  return pane;
}

function card(item, scans, save) {
  const { before, after, history } = item;
  const state = el('select', { class: 'corpus-control', 'aria-label': 'Decision', required: true },
    el('option', { value: '' }, 'Choose decision'), states.filter((s) => s !== item.state).map(choice));
  const reviewer = el('input', { class: 'corpus-control', 'aria-label': 'Reviewer', placeholder: 'Reviewer', maxlength: 100, required: true });
  const note = el('input', { class: 'corpus-control', 'aria-label': 'Reason', placeholder: 'Reason', maxlength: 2000, required: true });
  const submit = el('button', { class: 'primary-btn' }, 'Record decision');
  const form = el('form', { class: 'review-form', onsubmit: (event) => {
    event.preventDefault();
    save(submit, { action: 'decide', id: item.id, revision: history.length,
      reviewer: reviewer.value, note: note.value, state: state.value });
  } }, state, reviewer, note, submit);
  return el('details', { class: 'review-card' },
    el('summary', {}, el('strong', {}, `#${item.scan} · ${item.change} ${item.kind}`),
      ' · ', (after || before).label, el('span', {}, item.state)),
    el('p', {}, 'Changed fields · ', item.fields.join(', ')),
    !after && item.replacedBy.length ? el('div', {}, 'Replaced by ', item.replacedBy.map((iri) => link(iri))) : null,
    el('div', { class: 'review-pair' },
      side(before, item.scan > 1 ? 'Before · ' + time(scans[item.scan - 2].at) : 'Before baseline', item.fields, item.priorReplacements),
      side(after, 'After · ' + time(scans[item.scan - 1].at), item.fields, item.replacedBy)),
    ...history.map((h) => el('p', {}, el('strong', {}, h.state), ` · ${time(h.at)} · ${h.reviewer} — ${h.note}`)),
    form);
}

export async function render(container) {
  const page = el('div', { class: 'page review-page' }, loading('Reading review history…'));
  container.replaceChildren(page);
  let data = await api.review();
  let filter = 'all';
  async function save(button, payload) {
    button.disabled = true;
    try {
      const count = data.scans.length;
      data = await api.review(payload);
      if (!page.isConnected) return;
      if (payload.action === 'scan') {
        filter = 'all';
        toast(count === data.scans.length ? 'No changes since last snapshot.' : 'Snapshot saved.');
      } else toast('Decision recorded. Choose pending to reopen.');
      draw();
    } catch (error) {
      toast(error.message, 6000);
    } finally { button.disabled = false; }
  }
  function draw() {
    const { scans, items } = data;
    const scan = el('button', { class: 'primary-btn', onclick: () => save(scan, { action: 'scan' }) },
      scans.length ? 'Scan for changes' : 'Save baseline');
    const list = el('div');
    const select = el('select', { class: 'ghost-btn', 'aria-label': 'Filter decisions',
      onchange: () => { filter = select.value; show(); } }, ['all', ...states].map(choice));
    select.value = filter;
    function show() {
      const rows = items.filter((i) => filter === 'all' || i.state === filter);
      list.replaceChildren(...rows.map((item) => card(item, scans, save)));
      if (!rows.length) list.append(el('p', { class: 'muted' }, 'No changes in this view.'));
    }
    page.replaceChildren(el('div', { class: 'page-head' }, el('h2', {}, 'Evidence review'),
      el('p', {}, 'Save a baseline before editing the corpus. Scan after each update to retain changed files and compare graph records. The initial copy uses about 208 MB for the bundled corpus.'),
      el('p', {}, 'Decisions apply only to the displayed snapshot pair. They leave the graph, confidence and retrieval unchanged. Record links open the live graph.')),
    el('div', { class: 'review-actions' }, scan, scans.length ? select : null,
      scans.length ? `${items.filter((i) => i.state === 'pending').length} pending · ${items.length} total` : null),
    scans.length ? el('details', { class: 'disclose' }, el('summary', {}, `Snapshots (${scans.length}) · latest ${time(scans.at(-1).at)}`),
      scans.map((s, i) => el('p', {}, `#${i + 1} · ${time(s.at)} · ${s.documents} documents · ${s.excerpts} excerpts`,
        el('br'), el('code', {}, s.ontology['ai-finance-governance.ttl'])))) : '', list);
    if (scans.length) show();
  }
  draw();
}
