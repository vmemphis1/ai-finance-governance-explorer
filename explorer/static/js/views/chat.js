import { el, clear, highlightSparql, copy, loading, truncate, toast } from '../dom.js';
import { api } from '../api.js';
import { state, setState } from '../state.js';
import { openInspector } from '../inspector.js';
import { openDocument } from '../viewer.js';
import { parseAnswerBlocks, formatCitationBadge, openPageLabel } from '../chat-format.js';

let requestRevision = 0;
let messageSeq = 0;

/** Open a cited evidence passage at its exact highlighted page in the viewer. */
function openCitation(citation, allCitations = []) {
  if (!citation?.document?.exists) {
    toast('Archived file is not available in corpus/ for this citation.', 4000);
    return;
  }
  openDocument(citation.document, {
    page: citation.pdfPage,
    quote: citation.exactText,
    caption: citation.pageReference || citation.sectionReference,
    citations: allCitations,
    activeIndex: citation.index,
    quoteLabel: citation.cited === false ? 'Retrieved text' : undefined,
  });
}

/** Keep only the passages the answer refers to inline. */
function citedOnly(citations) {
  return (citations || []).filter((citation) => citation.cited !== false);
}

/** Format the compact badge label for the currently selected $0 engine. */
function activeEngineLabel(chatState) {
  if (chatState.engine === 'ollama') {
    const model = chatState.model || 'Ollama';
    return `${model} · $0 local`;
  }
  if (chatState.engine === 'local') {
    const model = chatState.localModel || 'Local LLM';
    return `${model} · $0 local`;
  }
  return 'Built-in Graph QA · $0 offline';
}

/** Render inline formatted tokens with interactive citation pills. */
function renderInlineTokens(tokens, citationMap, allCitations, onHoverCitation) {
  const nodes = [];
  for (const token of tokens) {
    if (token.type === 'text') {
      nodes.push(token.value);
    } else if (token.type === 'strong') {
      nodes.push(el('strong', {}, token.value));
    } else if (token.type === 'em') {
      nodes.push(el('em', {}, token.value));
    } else if (token.type === 'code') {
      nodes.push(el('code', { class: 'curie' }, token.value));
    } else if (token.type === 'unverified') {
      const tip = 'No retrieved passage supports this statement, so its citation was removed.';
      nodes.push(' ', el('span', {
        class: 'chat-unverified-pill',
        title: tip,
        tabindex: '0',
        'aria-label': `Unverified. ${tip}`,
      }, 'Unverified'));
    } else if (token.type === 'citation') {
      const citation = citationMap.get(token.index);
      if (!citation) {
        nodes.push(`[${token.index}]`);
        continue;
      }
      const docName = citation.document?.label || 'Archived source';
      const ref = citation.pageReference || citation.sectionReference || '';
      const tip = `${docName}${ref ? ` · ${ref}` : ''}\n“${truncate(citation.exactText || '', 160)}”\nClick to open highlighted page`;
      const pill = el('button', {
        type: 'button',
        class: 'chat-cite-pill',
        title: tip,
        'aria-label': `Citation ${citation.index}: ${docName} ${ref}. ${openPageLabel(citation)}`,
        dataset: { citationIndex: String(citation.index) },
        onmouseenter: () => onHoverCitation(citation.index),
        onmouseleave: () => onHoverCitation(null),
        onfocus: () => onHoverCitation(citation.index),
        onblur: () => onHoverCitation(null),
        onclick: (event) => {
          event.stopPropagation();
          openCitation(citation, allCitations);
        },
      }, formatCitationBadge(citation));
      nodes.push(' ', pill);
    }
  }
  return nodes;
}

/** Render a parsed markdown answer safely into DOM nodes. */
function renderAnswerBody(markdown, citations, onHoverCitation) {
  const wrap = el('div', { class: 'chat-answer-body' });
  const citationMap = new Map((citations || []).map((c) => [c.index, c]));
  const blocks = parseAnswerBlocks(markdown);

  for (const block of blocks) {
    if (block.type === 'heading') {
      wrap.append(el('h4', { class: 'chat-answer-heading' },
        renderInlineTokens(block.tokens, citationMap, citations, onHoverCitation)));
    } else if (block.type === 'paragraph') {
      wrap.append(el('p', {},
        renderInlineTokens(block.tokens, citationMap, citations, onHoverCitation)));
    } else if (block.type === 'quote') {
      wrap.append(el('blockquote', { class: 'chat-answer-quote' },
        renderInlineTokens(block.tokens, citationMap, citations, onHoverCitation)));
    } else if (block.type === 'list') {
      wrap.append(el('ul', { class: 'chat-answer-list' },
        block.items.map((itemTokens) => el('li', {},
          renderInlineTokens(itemTokens, citationMap, citations, onHoverCitation)))));
    }
  }
  return wrap;
}

/** Render the Knowledge Graph AI Chat view. */
export async function render(container, params = {}) {
  const chatState = state.chat;
  const shell = el('div', { class: 'chat-shell' });
  container.replaceChildren(shell);

  let engineOpen = false;
  let sending = false;
  let hoveredCitation = null;

  const engineButton = el('button', {
    type: 'button',
    id: 'chat-engine-toggle',
    class: 'ghost-btn chat-engine-btn',
    'aria-expanded': 'false',
    onclick: () => {
      engineOpen = !engineOpen;
      engineButton.setAttribute('aria-expanded', String(engineOpen));
      enginePanel.hidden = !engineOpen;
    },
  }, activeEngineLabel(chatState));

  const resetButton = el('button', {
    type: 'button',
    id: 'chat-reset',
    class: 'ghost-btn',
    hidden: !chatState.messages.length,
    onclick: () => {
      ++requestRevision;
      sending = false;
      chatState.messages = [];
      chatState.selectedMessageId = null;
      redraw();
      input.focus();
    },
  }, 'New chat');

  const header = el('div', { class: 'chat-head' },
    el('div', { class: 'chat-head-title' },
      el('h2', {}, 'Chat'),
      el('p', { class: 'muted' }, 'Ask questions over the knowledge graph and open each cited passage on its highlighted page.')),
    el('div', { class: 'chat-head-actions' }, engineButton, resetButton));

  const enginePanel = el('section', {
    id: 'chat-engine-panel',
    class: 'chat-engine-panel',
    hidden: true,
    'aria-label': 'Free AI engine settings',
  });

  const thread = el('div', {
    id: 'chat-thread',
    class: 'chat-thread',
    role: 'log',
    'aria-live': 'polite',
    'aria-relevant': 'additions',
  });

  const rail = el('aside', {
    id: 'chat-sources-rail',
    class: 'chat-rail',
    'aria-label': 'Cited sources and highlighted pages',
  });

  const input = el('textarea', {
    id: 'chat-input',
    class: 'chat-input',
    rows: '1',
    placeholder: 'Ask about banks, regulators, policies, AI definitions, approval processes, or terminology…',
    'aria-label': 'Ask a question over the knowledge graph',
  });

  const sendButton = el('button', {
    type: 'submit',
    id: 'chat-send',
    class: 'primary-btn',
  }, 'Ask');

  const composer = el('form', {
    id: 'chat-composer',
    class: 'chat-composer',
    onsubmit: (event) => {
      event.preventDefault();
      submitQuestion(input.value);
    },
  },
    input,
    el('div', { class: 'chat-composer-foot' },
      el('span', { class: 'muted chat-composer-hint' },
        'Grounded in archived corpus evidence · $0 local · Enter to send, Shift+Enter for new line'),
      sendButton));

  input.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      submitQuestion(input.value);
    }
  });
  input.addEventListener('input', () => {
    input.style.height = 'auto';
    const next = Math.min(180, Math.max(46, input.scrollHeight));
    input.style.height = `${next}px`;
    input.style.overflowY = input.scrollHeight > 180 ? 'auto' : 'hidden';
  });

  const mainCol = el('div', { class: 'chat-main' }, thread, composer);
  const workbench = el('div', { class: 'chat-workbench' }, mainCol, rail);
  shell.append(header, enginePanel, workbench);

  /** Update highlight styling on source cards when hovering an inline citation pill. */
  function setHoveredCitation(index) {
    hoveredCitation = index;
    rail.querySelectorAll('.chat-source-card').forEach((card) => {
      card.classList.toggle('is-highlighted', index !== null && card.dataset.citationIndex === String(index));
    });
  }

  /** Build the zero-cost AI engine configuration drawer. */
  function renderEnginePanel() {
    const status = chatState.status;
    const ollamaInfo = status?.engines?.find((e) => e.id === 'ollama');
    const ollamaModels = ollamaInfo?.models || [];

    const refreshBtn = el('button', {
      type: 'button',
      class: 'ghost-btn',
      onclick: async () => {
        refreshBtn.disabled = true;
        refreshBtn.textContent = 'Checking…';
        try {
          await loadStatus(chatState.ollamaUrl);
          toast(
            chatState.status?.engines?.find((e) => e.id === 'ollama')?.available
              ? 'Local Ollama models detected.'
              : 'Checked localhost. Built-in Graph QA is ready ($0 offline).',
          );
        } catch (error) {
          toast(`Could not check local engines: ${error.message}`, 4500);
        } finally {
          if (shell.isConnected) renderEnginePanel();
        }
      },
    }, 'Refresh local models');

    const radioOption = (id, title, cost, desc, extra = null) => {
      const checked = (chatState.engine || 'builtin') === id;
      return el('div', { class: `chat-engine-card${checked ? ' is-selected' : ''}` },
        el('label', { class: 'chat-engine-choice' },
          el('input', {
            type: 'radio',
            name: 'chat-engine',
            value: id,
            checked,
            onchange: () => {
              chatState.engine = id;
              if (id === 'ollama' && !chatState.model && ollamaModels.length) {
                chatState.model = ollamaModels[0];
              }
              engineButton.textContent = activeEngineLabel(chatState);
              renderEnginePanel();
            },
          }),
          el('div', { class: 'chat-engine-copy' },
            el('div', { class: 'chat-engine-row' },
              el('strong', {}, title),
              el('span', { class: 'chat-cost-tag' }, cost)),
            el('span', { class: 'muted' }, desc))),
        extra);
    };

    const ollamaExtra = el('div', { class: 'chat-engine-fields' },
      el('label', { class: 'chat-field' },
        el('span', {}, 'Ollama URL (localhost only)'),
        el('input', {
          type: 'url',
          value: chatState.ollamaUrl,
          placeholder: 'http://127.0.0.1:11434',
          onchange: (event) => { chatState.ollamaUrl = event.target.value.trim() || 'http://127.0.0.1:11434'; },
        })),
      ollamaModels.length
        ? el('label', { class: 'chat-field' },
            el('span', {}, 'Installed local model'),
            (() => {
              const select = el('select', {
                onchange: (event) => {
                  chatState.model = event.target.value;
                  engineButton.textContent = activeEngineLabel(chatState);
                },
              }, ollamaModels.map((name) => el('option', { value: name }, name)));
              select.value = ollamaModels.includes(chatState.model) ? chatState.model : ollamaModels[0];
              if (!chatState.model) chatState.model = select.value;
              return select;
            })())
        : el('p', { class: 'muted chat-engine-tip' },
            ollamaInfo?.reachable
              ? 'Ollama is running, but no models are pulled yet. Run `ollama pull llama3.2` and click Refresh.'
              : 'Not detected on localhost. Optional: install Ollama for free, run `ollama pull llama3.2`, then click Refresh.'));

    const localExtra = el('div', { class: 'chat-engine-fields' },
      el('label', { class: 'chat-field' },
        el('span', {}, 'Server base URL (localhost only)'),
        el('input', {
          type: 'url',
          value: chatState.localUrl,
          placeholder: 'http://127.0.0.1:1234/v1',
          onchange: (event) => { chatState.localUrl = event.target.value.trim(); },
        })),
      el('label', { class: 'chat-field' },
        el('span', {}, 'Model name'),
        el('input', {
          type: 'text',
          value: chatState.localModel,
          placeholder: 'e.g. llama-3.2-3b-instruct',
          oninput: (event) => {
            chatState.localModel = event.target.value.trim();
            engineButton.textContent = activeEngineLabel(chatState);
          },
        })));

    clear(enginePanel).append(
      el('div', { class: 'chat-engine-head' },
        el('div', {},
          el('strong', {}, 'Zero-cost AI engines'),
          el('p', { class: 'muted' },
            'Every mode runs locally for $0 with no paid APIs. Knowledge-graph retrieval and page-level citation checks always run locally.')),
        el('div', { class: 'chat-engine-head-actions' },
          refreshBtn,
          el('button', {
            type: 'button',
            class: 'ghost-btn',
            onclick: () => {
              engineOpen = false;
              engineButton.setAttribute('aria-expanded', 'false');
              enginePanel.hidden = true;
            },
          }, 'Done'))),
      el('div', { class: 'chat-engine-grid' },
        radioOption(
          'builtin',
          'Built-in Graph QA',
          '$0 · offline',
          'Instant hybrid SPARQL + knowledge-graph synthesizer. Works out of the box with zero installs and zero hallucinations.',
        ),
        radioOption(
          'ollama',
          'Ollama (Local LLM)',
          '$0 · local',
          'Conversational synthesis using free open-weight models on your machine, strictly grounded in retrieved evidence.',
          ollamaExtra,
        ),
        radioOption(
          'local',
          'Local OpenAI-compatible',
          '$0 · local',
          'Connect LM Studio, llama.cpp server, or another localhost OpenAI-compatible model.',
          localExtra,
        )));
  }

  /** Build the right-hand Cited Sources panel for the active assistant turn. */
  function renderRail() {
    clear(rail);
    const activeMsg = chatState.messages.find((m) => m.id === chatState.selectedMessageId && m.role === 'assistant')
      || [...chatState.messages].reverse().find((m) => m.role === 'assistant' && !m.pending);

    if (!activeMsg) {
      const cov = chatState.status?.coverage;
      rail.append(
        el('div', { class: 'chat-rail-head' },
          el('h3', {}, 'Cited sources'),
          el('span', { class: 'muted' }, 'Exact page highlights')),
        el('div', { class: 'chat-rail-empty' },
          el('p', {}, 'Ask a question to inspect the exact archived passages backing each claim.'),
          el('ul', { class: 'chat-rail-tips' },
            el('li', {}, 'Click any inline citation badge like ', el('span', { class: 'chat-cite-sample' }, '1 · p. 185'), ' to open the archived PDF or HTML directly on that highlighted passage.'),
            el('li', {}, 'Step across every cited page from an answer using the prev/next source controls inside the viewer.'),
            el('li', {}, 'Inspect any linked policy, committee, statement, or terminology usage in the graph inspector.')),
          cov ? el('div', { class: 'chat-coverage-note' },
            `${cov.firms} institutions · ${cov.frameworks} frameworks · ${cov.documents} archived documents · ${cov.snippets} verified passages`) : null));
      return;
    }

    const retrieved = activeMsg.citations || [];
    const cited = citedOnly(retrieved);
    const uncited = retrieved.filter((citation) => citation.cited === false);
    rail.append(
      el('div', { class: 'chat-rail-head' },
        el('h3', {}, cited.length ? `Cited sources (${cited.length})` : 'Cited sources'),
        el('span', { class: 'muted' },
          activeMsg.question ? truncate(activeMsg.question, 42) : 'Selected answer')));

    if (!retrieved.length) {
      const cov = chatState.status?.coverage;
      rail.append(el('div', { class: 'chat-rail-empty' },
        el('p', {}, 'No archived evidence passages matched this turn.'
          + (cov ? ` Try asking about one of the ${cov.firms} covered firms or ${cov.frameworks} regulatory frameworks.` : ''))));
      return;
    }

    if (cited.length) {
      rail.append(el('div', { class: 'chat-source-list' },
        cited.map((citation) => sourceCard(citation, cited))));
    } else {
      rail.append(el('div', { class: 'chat-rail-empty' },
        el('p', {}, 'This answer does not cite any of the retrieved passages.')));
    }

    if (uncited.length) {
      rail.append(
        el('div', { class: 'chat-rail-head chat-rail-subhead' },
          el('h3', {}, `Retrieved but not cited (${uncited.length})`)),
        el('div', { class: 'chat-source-list' },
          uncited.map((citation) => sourceCard(citation, [citation]))));
    }
  }

  /** Build one source card. Prev and next in the viewer step through stepList. */
  function sourceCard(citation, stepList) {
    const doc = citation.document;
    const actorNames = (citation.actors || []).map((a) => a.label).join(', ');
    const primaryTarget = citation.supports?.[0];
    const isCited = citation.cited !== false;
    const statusText = citation.statuses?.[0] || (
      citation.confidenceBand && citation.confidenceBand !== 'high' && citation.confidenceBand !== 'unrated'
        ? citation.confidenceLevel
        : null
    );

    return el('article', {
      class: `chat-source-card${isCited ? '' : ' is-uncited'}${hoveredCitation === citation.index ? ' is-highlighted' : ''}`,
      dataset: { citationIndex: String(citation.index) },
    },
      el('div', { class: 'chat-source-top' },
        isCited ? el('span', { class: 'chat-source-num' }, `[${citation.index}]`) : null,
        actorNames ? el('span', { class: 'chat-source-actor' }, actorNames) : null,
        doc?.format ? el('span', { class: 'document-format' }, doc.format.toUpperCase()) : null),
      el('div', { class: 'chat-source-doc' }, doc?.label || 'Archived source'),
      el('div', { class: 'snippet-meta' },
        el('strong', { class: 'chat-source-page' }, citation.pageReference || 'Page not recorded'),
        citation.sectionReference ? el('span', {}, '·') : null,
        citation.sectionReference ? el('em', {}, citation.sectionReference) : null),
      citation.exactText ? el('blockquote', {}, `“${citation.exactText}”`) : null,
      statusText ? el('div', { class: 'chat-source-status' }, statusText) : null,
      el('div', { class: 'snippet-actions' },
        doc?.exists
          ? el('button', {
              type: 'button',
              class: 'primary-btn chat-open-page-btn',
              onclick: () => openCitation(citation, stepList),
            }, openPageLabel(citation))
          : null,
        primaryTarget
          ? el('button', {
              type: 'button',
              class: 'ghost-btn',
              onclick: () => openInspector(primaryTarget.value, { scrollTo: 'evidence' }),
            }, 'Inspect in graph')
          : null,
        doc?.documentURL
          ? el('a', {
              class: 'ghost-btn',
              href: doc.documentURL,
              target: '_blank',
              rel: 'noopener',
            }, 'Source ↗')
          : null));
  }

  /** Render the full message thread (or empty welcome state with starter prompts). */
  function renderThread() {
    clear(thread);
    resetButton.hidden = !chatState.messages.length;
    engineButton.textContent = activeEngineLabel(chatState);

    if (!chatState.messages.length) {
      const cov = chatState.status?.coverage;
      const suggestions = chatState.status?.suggestions || [];
      thread.append(
        el('div', { class: 'chat-welcome' },
          el('h3', {}, 'Ask the AI Finance Governance knowledge graph'),
          el('p', { class: 'muted' },
            cov
              ? `Grounded across ${cov.firms} financial institutions, ${cov.frameworks} regulatory frameworks, `
                + `${cov.documents} archived documents, and ${cov.snippets} verified evidence passages.`
              : 'Every answer is grounded in verified passages from archived disclosures and regulations.'),
          el('div', { class: 'section-label' }, 'Try a question'),
          el('div', { class: 'chat-starters' }, suggestions.map((prompt) => el('button', {
            type: 'button',
            class: 'qcard chat-starter',
            onclick: () => submitQuestion(prompt),
          },
            el('span', { class: 'qcard-q' }, prompt),
            el('span', { class: 'qcard-desc' }, 'Ask with exact page citations'))))));
      return;
    }

    const lastAssistant = [...chatState.messages].reverse().find((m) => m.role === 'assistant');

    for (const msg of chatState.messages) {
      if (msg.role === 'user') {
        thread.append(el('div', { class: 'chat-turn chat-turn-user' },
          el('div', { class: 'chat-bubble-user' }, msg.content)));
        continue;
      }

      if (msg.pending) {
        thread.append(el('div', { class: 'chat-turn chat-turn-assistant' },
          el('div', { class: 'chat-bubble-assistant' },
            loading(chatState.engine && chatState.engine !== 'builtin'
              ? 'Querying knowledge graph and generating grounded response…'
              : 'Querying knowledge graph and verifying page citations…'))));
        continue;
      }

      if (msg.error) {
        thread.append(el('div', { class: 'chat-turn chat-turn-assistant' },
          el('div', { class: 'banner danger', role: 'alert' }, msg.error)));
        continue;
      }

      const selected = msg.id === chatState.selectedMessageId
        || (!chatState.selectedMessageId && msg.id === lastAssistant?.id);
      const citations = citedOnly(msg.citations);

      const inlineStrip = citations.length
        ? el('div', { class: 'chat-inline-cites', 'aria-label': 'Cited pages' },
            citations.map((citation) => {
              const ref = citation.pageReference && citation.pageReference.toLowerCase() !== 'not paginated'
                ? citation.pageReference
                : (citation.sectionReference ? `§${truncate(citation.sectionReference, 20)}` : 'HTML');
              const pageLabel = citation.pdfPage ? `p. ${citation.pdfPage}` : ref;
              return el('button', {
                type: 'button',
                class: 'chat-inline-cite',
                title: `${openPageLabel(citation)} — ${citation.document?.label || ''}`,
                onmouseenter: () => setHoveredCitation(citation.index),
                onmouseleave: () => setHoveredCitation(null),
                onclick: (event) => {
                  event.stopPropagation();
                  chatState.selectedMessageId = msg.id;
                  renderRail();
                  openCitation(citation, citations);
                },
              },
                el('span', { class: 'chat-inline-cite-num' }, `[${citation.index}]`),
                el('span', { class: 'chat-inline-cite-doc' }, truncate(citation.document?.label || 'Source', 34)),
                el('span', { class: 'chat-inline-cite-page' }, pageLabel));
            }))
        : null;

      const trace = msg.trace;
      const traceDisclosure = trace
        ? el('details', { class: 'disclose chat-trace' },
            el('summary', {},
              `Graph trace · ${trace.matchedSnippets} of ${trace.totalSnippets} snippets`
              + (trace.sparqlRows ? ` · ${trace.sparqlRows} SPARQL rows` : '')),
            el('div', { class: 'chat-trace-body' },
              el('div', { class: 'chat-trace-meta' },
                trace.intentLabel ? el('span', {}, `Scope: ${trace.intentLabel}`) : null,
                trace.actors?.length
                  ? el('span', {}, 'Entities: ', trace.actors.map((a, i) => el('span', {},
                      i ? ', ' : '',
                      el('button', {
                        type: 'button',
                        class: 'iri-link',
                        onclick: (event) => { event.stopPropagation(); openInspector(a.iri); },
                      }, a.label))))
                  : null,
                trace.inheritedContext ? el('span', { class: 'muted' }, 'Carried context from previous turn') : null),
              trace.sparql
                ? el('div', {},
                    el('div', { class: 'snippet-actions', style: 'margin:8px 0' },
                      el('button', {
                        type: 'button',
                        class: 'ghost-btn',
                        onclick: (event) => { event.stopPropagation(); copy(trace.sparql, 'SPARQL copied'); },
                      }, 'Copy SPARQL'),
                      el('button', {
                        type: 'button',
                        class: 'ghost-btn',
                        onclick: (event) => {
                          event.stopPropagation();
                          setState({ builderMode: 'sparql', builderSparql: trace.sparql });
                          window.location.hash = '#/build';
                        },
                      }, 'Open in Build'),
                      trace.questionId
                        ? el('button', {
                            type: 'button',
                            class: 'ghost-btn',
                            onclick: (event) => {
                              event.stopPropagation();
                              window.location.hash = `#/graph?q=${encodeURIComponent(trace.questionId)}`;
                            },
                          }, 'See in graph')
                        : null),
                    el('pre', { class: 'sparql', html: highlightSparql(trace.sparql) }))
                : null))
        : null;

      const followUps = msg.id === lastAssistant?.id && msg.followUps?.length
        ? el('div', { class: 'chat-followups' },
            msg.followUps.map((prompt) => el('button', {
              type: 'button',
              class: 'chip-toggle chat-followup',
              onclick: (event) => {
                event.stopPropagation();
                submitQuestion(prompt);
              },
            }, prompt)))
        : null;

      const engineTag = msg.engine
        ? [msg.engine.model || msg.engine.label, msg.engine.cost, trace?.elapsedMs ? `${trace.elapsedMs} ms` : null]
            .filter(Boolean).join(' · ')
        : '';

      const bubble = el('article', {
        class: `chat-bubble-assistant${selected ? ' is-selected' : ''}`,
        onclick: () => {
          if (chatState.selectedMessageId !== msg.id) {
            chatState.selectedMessageId = msg.id;
            redrawSelection();
          }
        },
      },
        el('div', { class: 'chat-meta-row' },
          el('span', { class: 'chat-engine-meta' }, engineTag),
          citations.length
            ? el('span', { class: 'chat-cite-count' },
                `${citations.length} verified ${citations.length === 1 ? 'source' : 'sources'}`)
            : null),
        msg.engine?.fallbackNotice
          ? el('div', { class: 'banner warn chat-fallback-note' }, msg.engine.fallbackNotice)
          : null,
        msg.citationCheck?.notice
          ? el('div', { class: 'banner warn chat-fallback-note', role: 'status' }, msg.citationCheck.notice)
          : null,
        renderAnswerBody(msg.content, citations, setHoveredCitation),
        inlineStrip,
        traceDisclosure);

      thread.append(el('div', { class: 'chat-turn chat-turn-assistant' }, bubble, followUps));
    }
  }

  function redrawSelection() {
    renderThread();
    renderRail();
  }

  function redraw() {
    renderThread();
    renderRail();
    renderEnginePanel();
  }

  /** Fetch $0 engine status and graph coverage from the server. */
  async function loadStatus(ollamaUrl) {
    const status = await api.chatStatus(ollamaUrl);
    chatState.status = status;
    if (!chatState.engine) {
      chatState.engine = status.defaultEngine || 'builtin';
      if (status.defaultModel) chatState.model = status.defaultModel;
    }
    const localInfo = status.engines?.find((e) => e.id === 'local');
    if (localInfo?.url && !chatState.localUrl) chatState.localUrl = localInfo.url;
    if (localInfo?.defaultModel && !chatState.localModel) chatState.localModel = localInfo.defaultModel;
  }

  /** Submit a user question to POST /api/chat and update conversation state. */
  async function submitQuestion(rawText) {
    const text = String(rawText ?? '').trim();
    if (!text || sending) return;

    const history = chatState.messages
      .filter((m) => !m.pending && !m.error)
      .map((m) => ({ role: m.role, content: m.content }));

    const userMsg = { id: ++messageSeq, role: 'user', content: text };
    const pendingId = ++messageSeq;
    const pendingMsg = { id: pendingId, role: 'assistant', pending: true, question: text };

    chatState.messages.push(userMsg, pendingMsg);
    input.value = '';
    input.style.height = 'auto';
    sending = true;
    sendButton.disabled = true;
    const rev = ++requestRevision;
    redraw();
    thread.scrollTop = thread.scrollHeight;

    const engine = chatState.engine || 'builtin';
    const payload = {
      message: text,
      history,
      engine,
      model: engine === 'local' ? chatState.localModel : chatState.model,
      localUrl: engine === 'local' ? chatState.localUrl : (engine === 'ollama' ? chatState.ollamaUrl : ''),
    };

    try {
      const response = await api.chat(payload);
      if (rev !== requestRevision) return;
      const idx = chatState.messages.findIndex((m) => m.id === pendingId);
      if (idx >= 0) {
        chatState.messages[idx] = {
          id: pendingId,
          role: 'assistant',
          question: text,
          content: response.answer,
          citations: response.citations || [],
          engine: response.engine,
          citationCheck: response.citationCheck || null,
          trace: response.trace,
          followUps: response.followUps || [],
        };
        chatState.selectedMessageId = pendingId;
      }
    } catch (error) {
      if (rev !== requestRevision) return;
      const idx = chatState.messages.findIndex((m) => m.id === pendingId);
      if (idx >= 0) {
        chatState.messages[idx] = {
          id: pendingId,
          role: 'assistant',
          question: text,
          error: error.message || 'Could not answer the question.',
        };
      }
    } finally {
      if (rev === requestRevision) {
        sending = false;
        sendButton.disabled = false;
        if (shell.isConnected) {
          redraw();
          thread.scrollTop = thread.scrollHeight;
          input.focus();
        }
      }
    }
  }

  redraw();

  if (!chatState.status) {
    try {
      await loadStatus();
      if (!shell.isConnected) return;
      redraw();
    } catch (error) {
      if (shell.isConnected) {
        toast(`Could not load chat status: ${error.message}`, 4500);
      }
    }
  }

  if (params.q && !sending) {
    await submitQuestion(params.q);
  }
}
