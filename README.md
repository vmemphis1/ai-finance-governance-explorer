# AI Finance Governance Explorer

## Thesis Feedback
Overall, this is a great thesis focusing on a challenging and interesting problem that sits at an interesting intersection between technology and regulation (and indeed, rounds off the student's program of study and expertise very well). The project develops a knowledge graph that allows AI compliance to be mapped across different companies from different countries within the financial sector, applying well known methodological approaches to this development. Perhaps the main contribution of this thesis is the demonstration via an explicit prototype that this sort of work is indeed feasible, and can be applied to several use-cases/actors (as showcased via three personas with different requirements). A big positive about this work is the up front nature of the limitations of the work, and the discussion that synthesizes possible future directions and/or changes that would be made in a second iteration of the project. This is something that honours theses usually fall short on, but has been handled exceptionally well here (especially in Chapter 8). In terms of presentation, it is written quite succinctly and that meant that, as a non expert, I did find some aspects a little tricky to follow. However, I did really enjoy the writing and found it to be at a very high level. It would have been nice to see a little more rigour in terms of the experimental analysis/results, but I can understand why this smaller-scale and more qualitative approach was taken (as the landscape is extremely large and there are infinitely many queries possible). Overall, a really nicely executed project, well done Vahid!


**The Thesis Report is marked by both your thesis supervisor and examiner.**

Mark components: 86 (Supervisor), 84 (Examiner)

The notes below are for both of these breakdowns.


 **Supervisor - The following includes the mark breakdown for the assessment item:**

 *Writing and Presentation: 9*

 Excellent logical structure, physical layout and appropriate attention to detail. The work is presented in an accurate, concise and coherent fashion. Scientific and technical style. No spelling mistakes or grammar errors. Appropriate referencing to a correctly formatted bibliography. Appropriately acknowledges the work of others.

 *Thesis definition and scope: 8*

 Very good definition of thesis topic, problem and/or hypothesis (including statement of purpose and relevance) and scope (including context, boundaries and assumptions). The abstract accurately captures the thesis topic, methods and outcomes.

 *Background: 18*

 Extensive, relevant and logically organised review,analysis, discussion of background material, both specific research and general theory, helps the reader understand the rest of the document, and demonstrates clear mastery of the material in the topic area andability to synthesize and abstract knowledge.

 *Approach and execution: 39*

 A clearly set out plan with goals and methods systematically follows from the background research. The approach highlights your creativity and innovation and includes an evaluation of alternative approaches. The execution indicates a substantial work effort, and shows the application of knowledge gained from background research. The project results are complete and comprehensively presented and analysed. 

 *Conclusion: 12*

 The analysis of the work conducted shows comprehension and some insight into the significance of the results. The thesis has a critical review of your performance against the stated plan. The thesis concludes with a clear summary of the outcomes – in context of specified thesis definitions and literature – and brings recommendations for continuation and improvement of the work.


**Examiner - The following includes the mark breakdown for the assessment item:**

 *Writing and Presentation: 8*

 Very good logical structure, physical layout and attention to detail. The work is presented in an accurate and coherent fashion. Scientific and technical style. No spelling mistakes or grammar errors. Appropriate referencing to a correctly formatted bibliography. Appropriately acknowledges the work of others.

 *Thesis definition and scope: 8*

 Very good definition of thesis topic, problem and/or hypothesis (including statement of purpose and relevance) and scope (including context, boundaries and assumptions). The abstract accurately captures the thesis topic, methods and outcomes.

 *Background: 17*

 Relevant and logically organised review, analysis, discussion of background material, both specific research and general theory, helps the reader understand the rest of the document, and demonstrates mastery of the material in the topic area and ability to synthesize and abstract knowledge.

 *Approach and execution: 39*

 A clearly set out plan with goals and methods systematically follows from the background research. The approach highlights your creativity and innovation and includes an evaluation of alternative approaches. The execution indicates a substantial work effort, and shows the application of knowledge gained from background research. The project results are complete and comprehensively presented and analysed. 

 *Conclusion: 12*

 The analysis of the work conducted shows comprehension and some insight into the significance of the results. The thesis has a critical review of your performance against the stated plan. The thesis concludes with a clear summary of the outcomes – in context of specified thesis definitions and literature – and brings recommendations for continuation and improvement of the work.

## Purpose

Banks and regulators can use different terms for similar practices, or use the same term with different meanings. That makes it hard to compare disclosures across institutions and jurisdictions. The project's **ontology** defines a shared vocabulary for institutions, frameworks and governance practices. Its **knowledge graph** applies that vocabulary to the collected documents and preserves the original wording, page or section reference, and links back to the source.

The prototype covers **7 financial institutions**, **32 archived source documents** and **94 evidence excerpts**. It includes CBA, NAB, Westpac, ANZ, JPMorgan Chase, Goldman Sachs and HSBC, alongside sources such as the EU AI Act, NIST AI Risk Management Framework and Australia's AI Ethics Principles.

## Source tracing

1. In **Explore**, run **CQ5**, which asks which firms describe a review or approval process before deploying an AI system.
2. In the results, open the 2025 **JPMorgan model review before use** record. The inspector shows the linked quotation and its citation.
3. Select **Open at page 185** to see the highlighted passage in the archived annual report.

![Explore results for CQ5 beside the JPMorgan record and its cited evidence](docs/screenshots/query-evidence.png)

![Archived JPMorgan annual report on PDF page 185, with the cited passage highlighted](docs/screenshots/source-preview.png)

## Explorer

- **Explore** runs the ten competency questions and supporting queries for tasks such as comparing terminology or finding gaps in the corpus. It also lists saved queries from Build.
- **Chat** answers natural-language questions over the live knowledge graph for $0 using a built-in offline Graph-RAG engine (or an optional free local LLM via Ollama / LM Studio on localhost). Every inline citation opens the archived PDF or HTML directly on the exact highlighted passage, with prev/next stepping across all cited pages and an inspectable SPARQL trace.
- **Build** lets you assemble a question from record types, relationships and values present in the graph. It previews how many records match as you go. You can run, copy or bookmark the resulting SPARQL query, or write one in the advanced editor.
- **Graph** visualises the populated records, the class hierarchy or the immediate neighbours of a selected record. Select a node to inspect it, or open **See in graph** from a predefined query to highlight its returned resources.
- **Schema** shows the ontology's classes and properties, including their definitions and relationships.
- **Corpus** shows the archived sources and what was extracted from each. You can add a PDF or UTF-8 HTML file up to 25 MB, record quotations with source references, and link them to existing or new graph records. New evidence starts pending review.

Query Builder: start with **Financial firms**, follow **has approval process**, and select **AI Deployment Approval Process** as the linked record type. The builder generates SPARQL, a query language for linked data, from those selections.

![Guided query builder following the approval-process relationship from financial firms](docs/screenshots/guided-builder.png)

The focused graph view shows how the JPMorgan approval record connects to the institution and the evidence excerpt.

![Focused graph view of the JPMorgan model review record and its linked resources](docs/screenshots/graph-neighbourhood.png)

## Run locally

Use Python 3.10 or later, a modern browser and a Bash-compatible shell.

```bash
git clone https://github.com/vmemphis1/ai-finance-governance-explorer.git
cd ai-finance-governance-explorer
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r scripts/requirements.txt
explorer/run.sh
```

Open <http://127.0.0.1:8042/> if the browser doesn't open automatically. To use a different port, run `explorer/run.sh --port 8043`.

## Repository

| Component | Contents |
| --- | --- |
| [Ontology requirements](ontology/ORSD.md) | The research scope, modelling decisions and ten competency questions |
| [OWL/Turtle ontology](ontology/ai-finance-governance.ttl) | The vocabulary and populated graph, with [AIRO](ontology/airo.ttl) included locally for AI risk concepts and a mapping to FIBO's Financial Institution class |
| [Glossary](glossary/terms_v1.csv) | Selected terms, definitions, source references and ontology mappings |
| [Source corpus](corpus/) | Archived firm disclosures and regulatory or standards documents |
| [SPARQL query pack](queries/) | The ten competency queries and eleven supporting queries |
| [Explorer](explorer/) | A local Python server using RDFLib, with a JavaScript interface, Cytoscape graph visualisation and a PDF.js viewer |

### Reproduce the checks

The test suite uses Node.js 22.7 or later for browser-module tests. With the Python environment active, run:

```bash
python3 -m unittest discover -s explorer/tests -v
python3 scripts/audit_ontology.py
python3 scripts/run_queries.py
python3 scripts/verify_evidence_text.py
```

The scripts audit the graph structure and provenance, run the query pack against the bundled data, and verify each evidence quotation against its cited source.

## Review changes and run a blinded comparison

In the local Explorer, open **Review → Save baseline** before changing the corpus. After an upload or edit, choose **Scan for changes**. Inspect the saved copies, affected records and differences before recording a decision. Review history is local and separate from graph curation.

For an offline, unscored comparison of Chat's graph retrieval with text-only BM25, use the active Python environment from **Run locally**.

```bash
python3 scripts/comparison.py freeze .evaluations/frozen
python3 scripts/comparison.py run .evaluations/frozen .evaluations/pilot
```

The [review and evaluation guide](docs/review-and-evaluation.md) covers the blind reviewer form, expert checklists, optional local generation, reproducibility and scoring. These tools do not add research findings to the thesis.
