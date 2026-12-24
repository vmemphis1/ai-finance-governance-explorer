# Evidence review and blinded comparison

These are local workflows. Neither makes a decision about compliance. Existing graph annotations, expected query results, model outputs and text matches are distinct from independent expert ratings.

## Review an update

1. From the repository root, activate the virtual environment and run `explorer/run.sh`. Open **Review** and choose **Save baseline** before making changes. The bundled baseline takes about 208 MB. A missing file or inconsistent recorded SHA-256 is flagged even at baseline. A clean baseline has no pending changes.
2. Add documents or excerpts through **Corpus**. For a known replacement, select the earlier record in **Supersedes document** or **Supersedes excerpt**. This saves an explicit `dcterms:replaces` link alongside the new data. Keep the old record. Use this only when the source establishes succession. Manually curated `dcterms:isReplacedBy` links also work.
3. Choose **Review → Scan for changes** after each update. The scan compares the local graph and registered archive bytes with the last snapshot. Unchanged scans are idempotent. A newer title, date or similar wording alone never establishes supersession. New IRIs count as additions, disappeared IRIs as removals, and changed records under the same IRI as edits. A supersession can accompany a new record. Removal does not establish that an institution withdrew a policy.
4. Expand an item. Compare publication and retrieval metadata, recorded and observed hashes, excerpt wording, reference, confidence and evidence links. **Preview saved copy** opens that version in the existing viewer. For an excerpt it attempts to highlight the cited passage. Inspect qualifications in context. For byte changes to a report, review the linked excerpts even when their stored text is unchanged. The report diff is at the file and metadata level, without a page-by-page PDF redline.
5. Inspect affected records on both sides. The claim list follows `:supportsAssertion` and inverse `:hasEvidence` links. Document items aggregate those links over `:extractedFrom` excerpts. Related resources come from `dcterms:source` and `:hasGovernanceDisclosure`, while observed records use `:observedInDocument`. These are review leads. No downstream conclusion is automatically invalidated. Buttons open the **live** inspector, which may no longer contain an older record.
6. Record an ID, reason and decision. Use **accepted** to acknowledge the change, **rejected** to flag an unsuitable change, **deferred** for follow-up and **pending** to reopen. To undo a decision, select the prior state and record why. The full event sequence remains visible. Concurrent edits to the same decision require refreshing the tab.
7. Review records do not apply or roll back source edits, modify confidence, promote evidence to verified, filter search, or undo replacement links. Corpus additions remain queryable immediately, including pending and superseded material. Handle any actual correction separately under version control and scan again. Run `python3 scripts/verify_evidence_text.py` against the working corpus and inspect any failures or unreadable pages before relying on a quote.

### Storage and boundaries

The ignored directory `.evidence-review/` contains `history.json` with dated snapshots and decisions, and `files/<sha256>.<extension>` with deduplicated source and Turtle copies. Preserve both together in a private backup. Scanning and recording decisions use the Corpus write lock and atomic replacement of the history file. The history is local, with self-reported identities and no tamper-proof audit service. Keep the server on loopback. A review decision is scoped to a particular transition, so further changes create fresh pending items and leave previous decisions intact.

There is no remote crawling, discovery of unregistered files, or recovery of versions that were never captured. Avoid editing files during a scan. The comparison covers the Explorer's document and evidence fields, not every possible RDF triple. The saved Turtle files preserve other graph changes. Capture a new baseline in a separate working copy if starting an independent study.

## Design the comparison before generating answers

Use the same virtual environment for both arms. Agree on scope, cutoff, questions, expert qualifications, materiality criteria, primary measures, retrieval limit and generation mode before opening outputs. The ten ORSD competency questions are development questions already reflected in Chat's rules. Use independent, held-out questions for claims about generalisation. The harness tests retrieval over curated excerpts. It does not evaluate discovery from complete raw filings or replicate the personalised Chat interface.

### 1. Freeze one source and question set

```bash
python3 scripts/comparison.py freeze .evaluations/frozen
```

For a held-out set, add `--questions path/to/questions.json` with a JSON object mapping unique IDs to nonempty question strings. Use neutral IDs. The default reads ORSD section 8. The new directory contains the exact question text, both Turtle files, glossary and registered source bytes, including pending evidence. The manifest records file hashes. A missing archive or a mismatch with a recorded source digest blocks the freeze. Review the scope and resolve discrepancies before proceeding. Do not edit the frozen directory. Save the manifest and its digest independently. Protect these files and the answer keys from disclosure.

**For material omission scoring**, have a subject expert work from the frozen sources before seeing either arm. Copy `reference-template.json` outside the frozen directory. Preserve `snapshot`, provide the expert identifier in `expert`, and populate each `required` entry with an ordered list of unique, source-referenced material points. Include material qualifications, dates, exceptions and limits on claims of absence. Keep the adjudicated file separately and lock it before generation. Never fill it with the generated answers, ontology confidence, query comments or Chat's automatic checks. Without this file, omissions are explicitly unscored.

### 2. Generate a pair per question

```bash
python3 scripts/comparison.py run .evaluations/frozen .evaluations/pilot
# For a predeclared study with a completed independent checklist
python3 scripts/comparison.py run .evaluations/frozen .evaluations/study \
  --reference .evaluations/approved-reference.json --limit 5
```

Each invocation requires a new output directory. A failed run can leave an incomplete directory. Preserve failures and rerun both arms in a fresh directory. There are no paid APIs. The default offline generator presents each retrieved passage verbatim with its document title and one numbered citation. Treat this as an extractive pilot. It cannot establish the quality of free-form model reasoning.

- **Graph** uses Chat's first-turn analysis and hybrid retrieval, including intent rules, structured graph features, actor diversity and lexical scores.
- **BM25** uses only title, section and excerpt text with the same tokenizer, k1 of 1.4 and b of 0.65. No actor links, ontology classes, assertion text, glossary expansion or SPARQL results enter its ranking. Positive scores are sorted by score then IRI.
- Both draw from the same frozen excerpts, use the same maximum passage count (default 5, range 1–10), and may return fewer or abstain. Neither sees the expert checklist. The common generator avoids giving the baseline a graph-aware synthesis step.

For local generative evaluation, add `--model <installed-ollama-tag>` to **run**. This explicitly opts into two local calls per question at `http://127.0.0.1:11434/api/chat`. Both receive the same prompt, schema, temperature 0, seed 42 and no history. Use a pinned local model, disable remote inference, and record the model digest, runtime version, context window and hardware separately. A tag can change. Inspect any truncation or model self-identification before distributing forms. Malformed output fails the run without an extractive fallback. Invalid citation indices remain visible for scoring.

The coordinator keeps `private.json` with assignments, private seed, source IRIs, automatic quote checks, configuration, expert reference if provided, software versions and code hashes. Preserve the Git commit and installed dependencies. To replay, use the same frozen inputs, configuration, reference and environment with `--seed` set to the recorded private value and a fresh output directory. Each answer ID is derived from the secret seed, snapshot, question ID and arm. Sorting opaque IDs mixes answer order. Use a fresh unpredictable seed for each real study. Exact deterministic replay is expected for offline generation. Local model outputs can vary.

### 3. Blind and label

Give each rater only the contents of `blind/` and access to the frozen `corpus/` using the same relative source paths. Keep the assignment key, logs, seeds, code, model outputs outside that packet and automatic checks private. The packet includes only the common answer format, source passages, question identifiers, optional checklist and snapshot fingerprint. Different styles or source selection may still suggest the method.

Open the generated `blind/review.html` in a browser. If file access is restricted, serve only the blind directory locally and visit <http://127.0.0.1:8044/review.html>.

```bash
python3 -m http.server 8044 --bind 127.0.0.1 --directory .evaluations/pilot/blind
```

Enter a reviewer ID. Check each claim against the cited sources, including page or section, jurisdiction, entity, scope and qualifications. Mark every citation supporting the claim and leave unrelated or insufficient citations unchecked. A compound claim must be supported in full. Rate each direct quote against its source in context. Record unverifiable quotations as unsuccessful with a reason. Mark the required points omitted or materially misstated. For an abstention, mark all applicable missing points. Explain judgements in the notes. Save drafts before closing the browser, resume using the file picker, then finish and download.

The equivalent blank JSON template is `blind/labels.json`. Preserve the packet fingerprint, answer IDs and claim order. For each claim, `supportedBy` is an array of valid one-based cited indices, empty for unsupported. `faithful` is a boolean for a quote and null otherwise. For each answer, `omitted` is an array of one-based checklist indices or null without a checklist. A rationale is mandatory. Keep raters independent, archive each original file, resolve disagreements blind in a separate file and lock the ratings before unblinding. The software cannot authenticate expertise or enforce independence.

### 4. Score only after locking labels

```bash
python3 scripts/comparison.py score .evaluations/study .evaluations/ratings.json
```

The coordinator gets JSON with packet, source and label fingerprints, counts, results paired by question and pooled rates per arm. The scorer rejects blank or mismatched ratings. Pooled rates sum counts before division. Zero denominators are null. Always inspect abstention and coverage counts alongside rates.

| Measure | Definition |
| --- | --- |
| Citation support | Expert-supported claim–citation pairs divided by all distinct citation indices within each claim, including invalid references |
| Unsupported claim rate | Claims with no supporting citation divided by all claims, including uncited claims |
| Quote fidelity | Direct quotations judged faithful in context divided by all direct quotations |
| Automated quote match | Quotes found in both a cited excerpt and its cited PDF page or visible HTML divided by checkable quotes. Uses the existing normalisation and ordered ellipsis matcher. Unreadable pages are counted separately. |
| Material omission rate | Missing required points divided by all predeclared points, available only with an expert checklist |

The automated check tests text presence. It cannot establish entailment or faithful use of context. Report per-question differences, sampling limitations, rater disagreements and any failed runs. The package contains no expert scores or new thesis results. Tests use synthetic fixtures and mocked generation.
