"""Zero-cost knowledge-graph AI chat with verified page-level citations.

Every answer is grounded in the loaded RDF knowledge graph (and any corpus
additions persisted to it). Citations resolve directly to `:EvidenceSnippet`
individuals so the explorer can open the exact archived PDF page or HTML
section with the verbatim passage highlighted.

Two free ($0) synthesis modes are supported without external paid APIs:
  - `builtin`: local offline Graph-RAG + SPARQL synthesizer (always available).
  - `ollama` / `local`: optional local LLM running on loopback (e.g. Ollama or
    LM Studio), fed only the retrieved grounded evidence and post-checked so
    every inline `[n]` citation points to a retrieved snippet that supports the
    sentence it is attached to (see "Citation support check").
"""

from __future__ import annotations

from collections import Counter
import csv
from dataclasses import dataclass, field
from ipaddress import ip_address
import json
import math
import os
from pathlib import Path
import re
import socket
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from rdflib import Literal, URIRef
from rdflib.namespace import DCTERMS, OWL, RDF, RDFS, SKOS

from .graph_service import AFG, GraphService, curie
from .questions import load_pack
from . import views

A = lambda name: URIRef(AFG + name)

MAX_MESSAGE_CHARS = 4000
MAX_HISTORY_TURNS = 10
MAX_CITATIONS = 10
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
OLLAMA_PROBE_TIMEOUT = 0.45
LLM_REQUEST_TIMEOUT = 90.0

_STOPWORDS = frozenset({
    "a", "about", "across", "after", "all", "also", "am", "an", "and", "any",
    "are", "as", "at", "be", "been", "being", "between", "both", "but", "by",
    "can", "could", "did", "do", "does", "doing", "each", "for", "from", "get",
    "give", "had", "has", "have", "having", "her", "here", "hers", "him", "his",
    "how", "i", "if", "in", "into", "is", "it", "its", "just", "list", "me",
    "more", "most", "my", "no", "nor", "not", "now", "of", "on", "one", "only",
    "or", "other", "our", "out", "over", "own", "please", "same", "say", "says",
    "see", "she", "should", "show", "so", "some", "such", "tell", "than", "that",
    "the", "their", "them", "then", "there", "these", "they", "this", "those",
    "through", "to", "too", "under", "up", "use", "used", "using", "very", "was",
    "we", "were", "what", "when", "where", "which", "while", "who", "whom",
    "why", "will", "with", "would", "you", "your",
})

_ACTOR_EXTRA_ALIASES: dict[str, tuple[str, ...]] = {
    "ANZ": ("anz", "anz bank", "anz banking", "anz banking group"),
    "CommonwealthBank": ("cba", "commbank", "commonwealth bank", "commonwealth bank of australia"),
    "GoldmanSachs": ("goldman", "goldman sachs", "gs", "goldman sachs group"),
    "HSBC": ("hsbc", "hsbc holdings"),
    "JPMorganChase": ("jpmorgan", "jp morgan", "jpmorgan chase", "jpmc", "jpm", "chase"),
    "NAB": ("nab", "national australia bank"),
    "Westpac": ("westpac", "wbc", "westpac banking", "westpac banking corporation"),
    "APRA_CPG234": ("apra", "cpg 234", "cpg234", "apra cpg 234"),
    "ASIC_RG271": ("rg 271", "rg271", "asic rg 271", "asic rg271", "idr"),
    "ASIC_REP798": ("rep 798", "rep798", "asic rep 798", "asic rep798"),
    "AustralianAIEthicsPrinciples": (
        "australia's ai ethics principles", "australian ai ethics principles",
        "ai ethics principles", "australian ethics principles",
    ),
    "AU_AI_Adoption": (
        "australian ai adoption guidance", "ai adoption guidance",
        "guidance for ai adoption", "au ai adoption",
    ),
    "EU_AI_Act": ("eu ai act", "european ai act", "regulation (eu) 2024/1689", "2024/1689", "eu act"),
    "FSB_AI_2024": ("fsb 2024", "fsb ai 2024", "financial stability board 2024"),
    "FSB_AI_2025": ("fsb 2025", "fsb ai 2025", "financial stability board 2025"),
    "ISO_23894": ("iso 23894", "iso/iec 23894", "23894"),
    "ISO_42001": ("iso 42001", "iso/iec 42001", "42001"),
    "MAS_AIRM": ("mas", "mas airm", "airm", "monetary authority of singapore", "mindforge"),
    "NIST_AI_RMF": ("nist", "nist ai rmf", "nist rmf", "ai rmf", "rmf 1.0"),
    "NIST_GenAI_Profile": ("nist genai", "genai profile", "nist ai 600-1", "600-1"),
    "OAIC_AI_Privacy": ("oaic", "oaic privacy", "oaic ai privacy", "privacy commissioner"),
}

# Common shared regulator prefixes that refer to a small family of frameworks.
_ACTOR_GROUP_ALIASES: dict[str, tuple[str, ...]] = {
    "asic": ("ASIC_RG271", "ASIC_REP798"),
    "fsb": ("FSB_AI_2024", "FSB_AI_2025"),
    "financial stability board": ("FSB_AI_2024", "FSB_AI_2025"),
    "iso": ("ISO_23894", "ISO_42001"),
}

_JURISDICTION_ALIASES: dict[str, tuple[str, ...]] = {
    "Australia": ("australia", "australian", "aussie", "au "),
    "United States": ("united states", "us ", "u.s.", "american", "usa"),
    "European Union": ("european union", "european", "europe", "eu "),
    "United Kingdom": ("united kingdom", "uk ", "u.k.", "british"),
    "Singapore": ("singapore", "singaporean"),
    "International": ("international regulator", "international bodies", "international standards", "global standards"),
}

# Governance intents mapped to competency queries, RDF types, and statement topics.
@dataclass(frozen=True)
class IntentSpec:
    id: str
    label: str
    question_id: str | None
    keywords: tuple[str, ...]
    phrases: tuple[str, ...] = ()
    classes: tuple[str, ...] = ()
    topics: tuple[str, ...] = ()
    actors_only_kind: str | None = None  # "firm" | "regulator" | None


INTENT_SPECS: tuple[IntentSpec, ...] = (
    IntentSpec(
        id="cq01_policy",
        label="Formal AI governance policies",
        question_id="cq01-formal-ai-governance-policy",
        keywords=("policy", "policies", "formal", "published", "principles"),
        phrases=(
            "formal ai governance policy", "ai governance policy", "published ai policy",
            "ai policy", "group artificial intelligence policy", "responsible ai principles",
        ),
        classes=("AIGovernancePolicy",),
    ),
    IntentSpec(
        id="cq02_model_risk",
        label="Model risk and AI risk terminology",
        question_id="cq02-model-risk-terminology",
        keywords=("algorithmic", "unexpectedly", "unexpected"),
        phrases=(
            "model risk", "algorithmic risk", "ai risk", "model governance risk",
            "behaves unexpectedly", "describe the risk", "risk terminology",
            "generative ai risk", "operational risk", "strategic risk",
        ),
        classes=("ModelRisk", "GenerativeAIRisk", "ModelRiskPolicy"),
        topics=("Risk terminology",),
    ),
    IntentSpec(
        id="cq03_explainability",
        label="Explainability and transparency obligations",
        question_id="cq03-explainability-obligations",
        keywords=("explainability", "explainable", "explain", "interpretability", "interpretable", "transparency", "transparent", "understandable"),
        phrases=(
            "explainability obligation", "right to explanation", "transparency requirement",
            "article 13", "transparency and explainability", "require explainability",
        ),
        classes=("ExplainabilityObligation", "Explainability"),
        topics=("Transparency",),
    ),
    IntentSpec(
        id="cq04_definition",
        label="AI system definitions and alignment",
        question_id="cq04-ai-definition-alignment",
        keywords=("define", "defines", "definition", "definitions", "meaning"),
        phrases=(
            "definition of ai", "define ai", "ai system definition", "definition alignment",
            "how do firms define", "article 3(1)", "machine-based system", "define an ai",
        ),
        classes=("DefinitionStatement",),
        topics=("Definitions",),
    ),
    IntentSpec(
        id="cq05_approval",
        label="Pre-deployment review and approval processes",
        question_id="cq05-approval-process",
        keywords=("approval", "approve", "approved", "pre-deployment", "deployment", "validation", "validate", "re-validation", "revalidation", "exception", "exceptions"),
        phrases=(
            "approval process", "review process", "before deploying", "prior to use",
            "prior to their use", "model validation", "model review", "pre-use review",
            "deployment approval", "exceptions may be granted",
        ),
        classes=("AIDeploymentApproval", "ModelValidation"),
        topics=("Approval",),
    ),
    IntentSpec(
        id="cq06_governance_body",
        label="AI governance bodies and oversight committees",
        question_id="cq06-governance-body",
        keywords=("committee", "committees", "board", "body", "bodies", "mrgr", "mrgc"),
        phrases=(
            "governance body", "governance bodies", "risk committee", "board committee",
            "ai oversight", "responsible for ai oversight", "ai risk committee",
            "model risk committee", "technology risk committee", "oversee ai",
        ),
        classes=("AIGovernanceBody",),
    ),
    IntentSpec(
        id="cq07_framework_refs",
        label="International frameworks referenced by policies and disclosures",
        question_id="cq07-frameworks-referenced-by-policy",
        keywords=("referenced", "references", "reference"),
        phrases=(
            "frameworks are explicitly referenced", "referenced in each firm",
            "reference international frameworks", "references framework",
            "external framework", "explicitly referenced", "aligned with the australian",
        ),
        topics=("Framework references",),
    ),
    IntentSpec(
        id="cq08_high_risk",
        label="High-risk AI vocabulary and model tiering",
        question_id="cq08-high-risk-vocabulary",
        keywords=("high-risk", "tier", "tiering", "tiered", "tiers", "classification", "classify", "creditworthiness", "credit"),
        phrases=(
            "high-risk ai", "high risk ai", "risk tier", "risk tiering",
            "model tiering", "common vocabulary", "article 6", "annex iii",
            "high-risk classification", "high risk classification",
        ),
        classes=("HighRiskTier", "RiskTier"),
        topics=("Risk tiering",),
    ),
    IntentSpec(
        id="cq09_third_party",
        label="Third-party and vendor AI governance",
        question_id="cq09-third-party-ai-governance",
        keywords=("third-party", "third", "vendor", "vendors", "supplier", "suppliers", "outsourcing", "external", "externally", "procurement", "supply", "concentration"),
        phrases=(
            "third-party ai", "third party ai", "vendor governance", "supply chain",
            "commercial ai", "due diligence", "service provider concentration",
            "third-party governance", "externally enabled",
        ),
        classes=("ThirdPartyAIGovernance",),
        topics=("Third-party governance",),
    ),
    IntentSpec(
        id="cq10_terminology",
        label="Cross-firm and cross-jurisdiction terminology divergence",
        question_id="cq10-terminology-divergence-all",
        keywords=("terminology", "divergence", "vocabulary", "terms", "phrasing", "wording", "synonyms"),
        phrases=(
            "terminology divergence", "different terms", "terms used by",
            "compare terms", "how do the terms", "terminology comparison",
        ),
        classes=("TerminologyUsage",),
    ),
    IntentSpec(
        id="topic_contestability",
        label="Contestability, complaints, and challenging AI decisions",
        question_id="persona-contestability",
        keywords=("contestability", "contest", "challenge", "challenging", "complaint", "complaints", "dispute", "idr", "redress", "appeal", "reject", "timeframe"),
        phrases=(
            "challenge ai", "challenging ai", "internal dispute resolution",
            "article 86", "rg 271", "30 calendar days", "reasons for the decision",
            "customer complaint", "forums for challenge",
        ),
        topics=("Contestability",),
    ),
    IntentSpec(
        id="topic_privacy",
        label="Privacy, personal data, and AI data protection",
        question_id="persona-citizen",
        keywords=("privacy", "personal", "data", "minimisation", "minimization", "oaic", "confidential", "notifications"),
        phrases=(
            "personal data", "personal information", "privacy policy", "privacy policies",
            "data protection", "data minimisation", "privacy act", "right to privacy",
        ),
        topics=("Privacy",),
    ),
    IntentSpec(
        id="topic_fairness",
        label="Fairness, algorithmic bias, and human rights",
        question_id="persona-citizen",
        keywords=("fairness", "fair", "fairly", "bias", "discrimination", "discriminate", "inclusive", "accessibility", "indigenous", "sovereignty"),
        phrases=(
            "unfair bias", "algorithmic bias", "unfair discrimination", "human rights",
            "indigenous data sovereignty", "bias testing",
        ),
        classes=("AlgorithmicBias",),
        topics=("Fairness",),
    ),
    IntentSpec(
        id="topic_human_oversight",
        label="Human oversight and escalation",
        question_id="regulatory-process-requirements",
        keywords=("human", "oversight", "supervision", "intervene", "override", "escalate", "escalation"),
        phrases=(
            "human oversight", "human-in-the-loop", "human in the loop",
            "natural persons", "article 14", "executive escalation",
        ),
        classes=("HumanOversight",),
        topics=("Human oversight",),
    ),
    IntentSpec(
        id="topic_testing",
        label="Testing, monitoring, and reliability",
        question_id="persona-organisation",
        keywords=("testing", "test", "monitoring", "monitor", "reliability", "reliable", "toolkit", "toolkits", "unintended", "piloting", "pilot"),
        phrases=(
            "testing and monitoring", "ongoing monitoring", "unintended consequences",
            "responsible ai toolkit", "model performance", "reliable and safe",
        ),
        topics=("Testing and monitoring",),
    ),
    IntentSpec(
        id="topic_documentation",
        label="Documentation, inventories, and internal standards",
        question_id="persona-regulator",
        keywords=("documentation", "inventory", "inventories", "playbook", "airms", "enumerate", "technical", "monitoring"),
        phrases=(
            "technical documentation", "article 11", "ai inventory", "system inventory",
            "responsible ai playbook", "incomplete model documentation",
        ),
        topics=("Documentation",),
    ),
    IntentSpec(
        id="topic_data_governance",
        label="Data governance requirements",
        question_id="regulatory-process-requirements",
        keywords=("dataset", "datasets", "training", "quality", "stewardship"),
        phrases=("data governance", "article 10", "training, validation and testing data"),
        classes=("DataGovernance",),
    ),
    IntentSpec(
        id="topic_conformity",
        label="Conformity assessment requirements",
        question_id="regulatory-process-requirements",
        keywords=("conformity", "audit", "annex"),
        phrases=("conformity assessment", "article 43", "internal control"),
        classes=("ConformityAssessment",),
    ),
    IntentSpec(
        id="topic_accountability",
        label="Accountability, training, and governance gaps",
        question_id="persona-organisation",
        keywords=("accountability", "accountable", "training", "train", "lifecycle", "ethics", "gap", "gaps"),
        phrases=(
            "clear accountability", "lifecycle accountability", "governance gap",
            "data ethics", "home loan", "train our people",
        ),
        topics=("Accountability",),
    ),
    IntentSpec(
        id="coverage_gaps",
        label="Corpus coverage and evidence gaps across firms",
        question_id="coverage-gaps",
        keywords=("coverage", "missing", "verified", "unverified", "lack", "lacking", "summary", "overview"),
        phrases=(
            "coverage gap", "coverage gaps", "which firms have", "evidence gap",
            "not verified", "overview of all firms", "summary of firms",
        ),
    ),
    IntentSpec(
        id="jurisdiction_scope",
        label="Jurisdiction, territorial scope, and regulatory status",
        question_id="persona-jurisdictions",
        keywords=("jurisdiction", "jurisdictions", "territorial", "nexus", "consultation", "proposed", "enacted", "applicable", "applicability", "status"),
        phrases=(
            "territorial scope", "article 2", "mas consultation", "consultation responses",
            "guardrails", "which jurisdictions", "jurisdictional scope",
        ),
        topics=("Jurisdiction",),
    ),
)

STARTER_SUGGESTIONS: tuple[str, ...] = (
    "Which firms describe a review or approval process before deploying an AI system?",
    "How do banks and regulators define an AI system?",
    "Which firms address third-party AI vendor governance, and what do regulators say?",
    "What do banks and regulators say about contestability and challenging AI decisions?",
    "Which governance bodies oversee AI risk at each firm?",
    "How does JPMorgan's model tiering compare with the EU AI Act's high-risk classification?",
)


def _tokenize(text: str) -> list[str]:
    """Normalize text into lowercase searchable tokens with light stemming."""
    if not text:
        return []
    cleaned = (
        text.lower()
        .replace("\u2018", "'").replace("\u2019", "'")
        .replace("\u201c", '"').replace("\u201d", '"')
        .replace("\u2013", "-").replace("\u2014", "-")
    )
    raw = re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*", cleaned)
    tokens: list[str] = []
    for tok in raw:
        parts = tok.split("-") if "-" in tok else [tok]
        if "-" in tok:
            tokens.append(tok)
        for part in parts:
            if len(part) < 2 and not part.isdigit():
                continue
            if part in _STOPWORDS:
                continue
            tokens.append(part)
            stem = _stem(part)
            if stem != part:
                tokens.append(stem)
    return tokens


def _stem(word: str) -> str:
    """Lightweight English suffix stripper for domain search recall."""
    if len(word) <= 4 or word.isdigit():
        return word
    for suffix, repl in (
        ("ies", "y"),
        ("ing", ""),
        ("tion", "t"),
        ("ments", "ment"),
        ("ment", ""),
        ("ness", ""),
        ("ed", ""),
        ("es", ""),
        ("s", ""),
    ):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)] + repl
    return word


def _contains_phrase(haystack_lower: str, phrase: str) -> bool:
    """Word-boundary phrase check (handles punctuation cleanly)."""
    p = phrase.strip().lower()
    if not p:
        return False
    pattern = r"(?<![a-z0-9])" + re.escape(p) + r"(?![a-z0-9])"
    return bool(re.search(pattern, haystack_lower))


@dataclass
class ActorRecord:
    iri: str
    local: str
    label: str
    kind: str  # "firm" | "regulator"
    jurisdiction: str | None
    description: str | None
    comment: str | None
    aliases: tuple[str, ...]
    documents: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class EvidenceRecord:
    iri: str
    snippet: dict[str, Any]
    actors: list[ActorRecord]
    jurisdictions: set[str]
    years: set[str]
    topics: set[str]
    assertion_classes: set[str]
    assertions: list[dict[str, Any]]
    statuses: list[str]
    comments: list[str]
    token_counts: Counter[str]
    doc_len: int
    raw_text_lower: str


class _KnowledgeIndex:
    """In-memory hybrid search and graph-structure index over a GraphService."""

    def __init__(self, service: GraphService) -> None:
        self.service = service
        self.graph = service.graph
        self.actors: dict[str, ActorRecord] = {}
        self.actors_by_local: dict[str, ActorRecord] = {}
        self.records: list[EvidenceRecord] = []
        self.records_by_iri: dict[str, EvidenceRecord] = {}
        self.idf: dict[str, float] = {}
        self.avg_doc_len: float = 1.0
        self.glossary: list[dict[str, str]] = []
        self.pack_by_id: dict[str, dict[str, Any]] = {q["id"]: q for q in load_pack()}
        self.support_profiles: dict[str, _SupportProfile] = {}
        self.support_weights: dict[str, float] = {}
        self.unseen_term_weight: float = 1.0
        self._build()

    def _build(self) -> None:
        self._load_glossary()
        self._build_actors()
        self._build_evidence()
        self._build_bm25()
        self._build_support_profiles()

    def _load_glossary(self) -> None:
        path = self.service.root / "glossary" / "terms_v1.csv"
        if not path.is_file():
            return
        try:
            with path.open("r", encoding="utf-8-sig", newline="") as handle:
                for row in csv.DictReader(handle):
                    if row.get("Term"):
                        self.glossary.append({k: (v or "").strip() for k, v in row.items()})
        except OSError:
            return

    def _build_actors(self) -> None:
        g = self.graph
        for kind, cls in (("firm", A("FinancialInstitution")), ("regulator", A("RegulatoryFramework"))):
            for node in sorted(set(g.subjects(RDF.type, cls)), key=lambda u: str(u)):
                if not isinstance(node, URIRef):
                    continue
                iri = str(node)
                local = iri.rsplit("#", 1)[-1].rsplit("/", 1)[-1]
                label = self.service.labels.get(iri, curie(iri))
                jurisdiction = views._one(self.service, node, A("jurisdiction"))
                description = views._one(self.service, node, DCTERMS.description)
                comment = views._one(self.service, node, RDFS.comment)
                aliases: set[str] = {label.lower(), local.lower().replace("_", " ")}
                for alt in g.objects(node, SKOS.altLabel):
                    aliases.add(str(alt).lower())
                for extra in _ACTOR_EXTRA_ALIASES.get(local, ()):
                    aliases.add(extra.lower())
                docs = []
                seen_docs: set[str] = set()
                for pred in (A("hasGovernanceDisclosure"), DCTERMS.source):
                    for doc_node in g.objects(node, pred):
                        doc_iri = str(doc_node)
                        if doc_iri not in seen_docs:
                            seen_docs.add(doc_iri)
                            rec = views.document_record(self.service, doc_iri)
                            if rec:
                                docs.append(rec)
                actor = ActorRecord(
                    iri=iri,
                    local=local,
                    label=label,
                    kind=kind,
                    jurisdiction=jurisdiction,
                    description=description,
                    comment=comment,
                    aliases=tuple(sorted(aliases, key=len, reverse=True)),
                    documents=docs,
                )
                self.actors[iri] = actor
                self.actors_by_local[local] = actor

    def _resolve_actors_for_snippet(self, snippet_node: URIRef) -> list[ActorRecord]:
        """Resolve linked firms/regulatory frameworks within 2 hops or via source document."""
        g = self.graph
        actor_nodes = {URIRef(iri) for iri in self.actors}
        found: set[str] = set()
        claims = set(g.objects(snippet_node, A("supportsAssertion"))) | set(
            g.subjects(A("hasEvidence"), snippet_node)
        )
        frontier = set(claims)
        visited = set(claims) | {snippet_node}
        skip_preds = {A("extractedFrom"), A("hasEvidence"), A("supportsAssertion")}
        for _ in range(2):
            nxt: set[URIRef] = set()
            for node in frontier:
                if node in actor_nodes:
                    found.add(str(node))
                for pred, obj in g.predicate_objects(node):
                    if not isinstance(obj, URIRef):
                        continue
                    if obj in actor_nodes:
                        found.add(str(obj))
                    elif obj not in visited and str(pred).startswith(AFG) and pred not in skip_preds:
                        nxt.add(obj)
                for subj, pred in g.subject_predicates(node):
                    if not isinstance(subj, URIRef):
                        continue
                    if subj in actor_nodes:
                        found.add(str(subj))
                    elif subj not in visited and str(pred).startswith(AFG) and pred not in skip_preds:
                        nxt.add(subj)
            visited |= nxt
            frontier = nxt
        if not found:
            for doc in g.objects(snippet_node, A("extractedFrom")):
                for pred in (A("hasGovernanceDisclosure"), DCTERMS.source):
                    for subj in g.subjects(pred, doc):
                        if subj in actor_nodes:
                            found.add(str(subj))
        return sorted((self.actors[iri] for iri in found), key=lambda a: a.label)

    def _all_superclasses(self, node: URIRef) -> set[str]:
        g = self.graph
        classes: set[str] = set()
        for t in g.objects(node, RDF.type):
            if isinstance(t, URIRef) and t != OWL.NamedIndividual:
                for sup in g.transitive_objects(t, RDFS.subClassOf):
                    if isinstance(sup, URIRef) and str(sup).startswith(AFG):
                        classes.add(str(sup).removeprefix(AFG))
        return classes

    def _build_evidence(self) -> None:
        g = self.graph
        for snippet in views.all_evidence(self.service):
            sn_iri = snippet["iri"]
            sn_node = URIRef(sn_iri)
            actors = self._resolve_actors_for_snippet(sn_node)
            jurisdictions = {a.jurisdiction for a in actors if a.jurisdiction}

            claim_nodes = sorted(
                set(g.objects(sn_node, A("supportsAssertion")))
                | set(g.subjects(A("hasEvidence"), sn_node)),
                key=lambda u: str(u),
            )

            assertions: list[dict[str, Any]] = []
            topics: set[str] = set()
            assertion_classes: set[str] = set()
            statuses: list[str] = []
            comments: list[str] = []
            extra_text_parts: list[str] = []

            for claim in claim_nodes:
                if not isinstance(claim, URIRef):
                    continue
                c_iri = str(claim)
                c_types = views._most_specific_types(self.service, claim)
                type_labels = [self.service.labels.get(t, curie(t)) for t in c_types]
                superclasses = self._all_superclasses(claim)
                for denoted in g.objects(claim, A("denotesConcept")):
                    if isinstance(denoted, URIRef):
                        superclasses |= self._all_superclasses(denoted)
                assertion_classes |= superclasses

                topic = views._one(self.service, claim, A("statementTopic"))
                status = views._one(self.service, claim, A("statementStatus"))
                stmt_text = views._one(self.service, claim, A("statementText"))
                def_text = views._one(self.service, claim, A("definitionText"))
                term_text = views._one(self.service, claim, A("usesTerminology"))
                comment = views._one(self.service, claim, RDFS.comment)
                label = self.service.labels.get(c_iri, curie(c_iri))
                framework_labels = sorted({
                    self.service.labels.get(str(fw), curie(str(fw)))
                    for fw in g.objects(claim, A("referencesFramework"))
                    if isinstance(fw, URIRef) and (fw, RDF.type, A("RegulatoryFramework")) in g
                })

                if topic:
                    topics.add(topic)
                if status and status not in statuses:
                    statuses.append(status)
                if comment and comment not in comments:
                    comments.append(comment)

                # Gather skos:altLabel from the claim and its RDF types for synonym recall.
                alt_labels = [str(v) for v in g.objects(claim, SKOS.altLabel)]
                for t in c_types:
                    alt_labels.extend(str(v) for v in g.objects(URIRef(t), SKOS.altLabel))

                assertions.append({
                    "value": c_iri,
                    "curie": curie(c_iri),
                    "label": label,
                    "typeLabels": type_labels,
                    "classes": sorted(superclasses),
                    "statementTopic": topic,
                    "statementStatus": status,
                    "statementText": stmt_text,
                    "definitionText": def_text,
                    "usesTerminology": term_text,
                    "comment": comment,
                    "referencesFrameworks": framework_labels,
                })
                extra_text_parts.extend(
                    p for p in (
                        label, topic, status, stmt_text, def_text, term_text, comment,
                        *type_labels, *alt_labels, *framework_labels,
                    ) if p
                )

            doc = snippet.get("document") or {}
            doc_label = doc.get("label") or ""
            doc_date = doc.get("documentDate") or ""
            years = set(re.findall(r"\b(20\d{2})\b", f"{doc_date} {doc_label} {snippet.get('label', '')}"))

            # Weighted token bag: exact quote & statement summaries carry higher weight.
            weighted_chunks = [
                (snippet.get("exactText") or "", 3),
                (snippet.get("sectionReference") or "", 2),
                (" ".join(extra_text_parts), 2),
                (" ".join(f"{a.label} {' '.join(a.aliases)} {a.jurisdiction or ''}" for a in actors), 2),
                (f"{doc_label} {doc.get('documentType') or ''} {doc_date} {snippet.get('pageReference') or ''}", 1),
            ]
            counts: Counter[str] = Counter()
            for chunk, weight in weighted_chunks:
                for tok in _tokenize(chunk):
                    counts[tok] += weight

            raw_lower = " ".join([
                snippet.get("exactText") or "",
                snippet.get("sectionReference") or "",
                snippet.get("pageReference") or "",
                doc_label,
                *extra_text_parts,
                *(a.label for a in actors),
            ]).lower()

            rec = EvidenceRecord(
                iri=sn_iri,
                snippet=snippet,
                actors=actors,
                jurisdictions=jurisdictions,
                years=years,
                topics=topics,
                assertion_classes=assertion_classes,
                assertions=assertions,
                statuses=statuses,
                comments=comments,
                token_counts=counts,
                doc_len=max(1, sum(counts.values())),
                raw_text_lower=raw_lower,
            )
            self.records.append(rec)
            self.records_by_iri[sn_iri] = rec

    def _build_bm25(self) -> None:
        n = len(self.records)
        if not n:
            self.avg_doc_len = 1.0
            self.idf = {}
            return
        self.avg_doc_len = sum(r.doc_len for r in self.records) / n
        df: Counter[str] = Counter()
        for rec in self.records:
            for tok in rec.token_counts:
                df[tok] += 1
        self.idf = {
            tok: math.log(1.0 + (n - freq + 0.5) / (freq + 0.5))
            for tok, freq in df.items()
        }

    def _build_support_profiles(self) -> None:
        """Precompute what each passage can support, for checking local LLM citations."""
        self.support_profiles = {rec.iri: _support_profile(rec) for rec in self.records}
        n = len(self.support_profiles)
        df: Counter[str] = Counter()
        for profile in self.support_profiles.values():
            df.update(profile.terms)
        # Rare words carry the specific content of a claim, so they count for more.
        self.support_weights = {term: math.log(1.0 + n / freq) for term, freq in df.items()}
        self.unseen_term_weight = math.log(1.0 + max(n, 1))

    def bm25(self, query_tokens: list[str], rec: EvidenceRecord, k1: float = 1.4, b: float = 0.65) -> float:
        if not query_tokens:
            return 0.0
        score = 0.0
        dl = rec.doc_len
        avgdl = self.avg_doc_len
        for tok in sorted(set(query_tokens)):
            tf = rec.token_counts.get(tok, 0)
            if not tf:
                continue
            idf = self.idf.get(tok, 0.0)
            denom = tf + k1 * (1.0 - b + b * dl / avgdl)
            score += idf * (tf * (k1 + 1.0)) / denom
        return score


_INDEX_CACHE: dict[tuple[str, float], _KnowledgeIndex] = {}


def _get_index(service: GraphService) -> _KnowledgeIndex:
    key = (str(service.ontology), service.loaded_at)
    idx = _INDEX_CACHE.get(key)
    if idx is None:
        # Keep cache bounded to recent loads.
        if len(_INDEX_CACHE) > 8:
            _INDEX_CACHE.clear()
        idx = _KnowledgeIndex(service)
        _INDEX_CACHE[key] = idx
    return idx


# ---------------------------------------------------------------------------
# Query understanding & multi-turn context resolution
# ---------------------------------------------------------------------------

def _detect_actors(text: str, index: _KnowledgeIndex) -> list[ActorRecord]:
    lower = text.lower()
    matched: dict[str, ActorRecord] = {}
    for actor in index.actors.values():
        for alias in actor.aliases:
            if len(alias) <= 1:
                continue
            if _contains_phrase(lower, alias):
                matched[actor.iri] = actor
                break
    for group_alias, locals_list in _ACTOR_GROUP_ALIASES.items():
        if _contains_phrase(lower, group_alias):
            # Only expand a group prefix if no specific member of that group was already named.
            already = any(
                index.actors_by_local.get(loc) and index.actors_by_local[loc].iri in matched
                for loc in locals_list
            )
            if not already:
                for loc in locals_list:
                    act = index.actors_by_local.get(loc)
                    if act:
                        matched[act.iri] = act
    # Disambiguate "NIST" -> include NIST GenAI Profile when "genai"/"generative" is also present,
    # otherwise NIST AI RMF 1.0 (or both if asking generally about NIST).
    if _contains_phrase(lower, "nist") and not _contains_phrase(lower, "600-1") and not _contains_phrase(lower, "genai") and not _contains_phrase(lower, "generative"):
        pass  # NIST_AI_RMF already matched via alias "nist"
    if _contains_phrase(lower, "nist") and (_contains_phrase(lower, "generative") or _contains_phrase(lower, "genai") or _contains_phrase(lower, "inventory") or _contains_phrase(lower, "supply chain")):
        genai = index.actors_by_local.get("NIST_GenAI_Profile")
        if genai:
            matched[genai.iri] = genai
    return sorted(matched.values(), key=lambda a: a.label)


def _detect_jurisdictions(text: str) -> list[str]:
    padded = f" {text.lower()} "
    found: list[str] = []
    for jurisdiction, aliases in _JURISDICTION_ALIASES.items():
        for alias in aliases:
            if alias.endswith(" "):
                if _contains_phrase(padded, alias.strip()):
                    found.append(jurisdiction)
                    break
            elif _contains_phrase(padded, alias):
                found.append(jurisdiction)
                break
    return found


def _detect_intents(text: str) -> list[tuple[IntentSpec, float]]:
    lower = text.lower()
    tokens = set(_tokenize(text))
    scored: list[tuple[IntentSpec, float]] = []
    for spec in INTENT_SPECS:
        score = 0.0
        for phrase in spec.phrases:
            if _contains_phrase(lower, phrase):
                score += 4.5
        matched_stems: set[str] = set()
        for kw in spec.keywords:
            st = _stem(kw)
            if st in matched_stems:
                continue
            if kw in tokens or st in tokens:
                matched_stems.add(st)
                score += 1.4
        if score >= 1.4:
            scored.append((spec, score))
    scored.sort(key=lambda item: (-item[1], item[0].id))
    return scored


def _is_followup(text: str) -> bool:
    lower = text.strip().lower()
    starters = (
        "what about", "how about", "and ", "compare that", "compare it",
        "compare with", "what does it", "does it", "do they", "what about them",
        "what else", "any caveats", "what caveats", "which page", "where is that",
        "in australia", "in the eu", "in the us", "same for", "how does that",
        "what did they", "tell me more",
    )
    if any(lower.startswith(prefix) for prefix in starters):
        return True
    if re.search(r"\b(that|those|it|they|them|the same)\b", lower) and len(lower.split()) <= 12:
        return True
    return False


def _detect_unknown_entity_cue(text: str, index: _KnowledgeIndex, actors: list[ActorRecord]) -> str | None:
    """Detect when the user explicitly names an institution/regulator absent from the graph."""
    if actors:
        return None
    # Common major financial institutions / regulators not in this 7-firm / 14-framework corpus.
    known_outsiders = (
        "macquarie", "barclays", "citigroup", "citibank", "citi", "bank of america",
        "wells fargo", "morgan stanley", "ubs", "deutsche bank", "bnp paribas",
        "santander", "ing bank", "rbc", "td bank", "dbs", "ocbc", "uob",
        "bendigo", "suncorp", "bank of queensland", "boq", "sec ", "fca ", "occ ",
        "federal reserve", "fed ", "eba ", "rba ", "reserve bank", "gdpr",
    )
    padded = f" {text.lower()} "
    for name in known_outsiders:
        if _contains_phrase(padded, name.strip()):
            return name.strip().title() if len(name.strip()) > 3 else name.strip().upper()
    return None


@dataclass
class Analysis:
    question: str
    effective_question: str
    actors: list[ActorRecord]
    jurisdictions: list[str]
    years: set[str]
    intents: list[tuple[IntentSpec, float]]
    is_comparison: bool
    is_overview: bool
    glossary_matches: list[dict[str, str]]
    inherited_from_history: bool
    unknown_entity: str | None


def _analyze_query(question: str, history: list[dict[str, str]], index: _KnowledgeIndex) -> Analysis:
    actors = _detect_actors(question, index)
    jurisdictions = _detect_jurisdictions(question)
    years = set(re.findall(r"\b(20\d{2})\b", question))
    intents = _detect_intents(question)
    lower = question.lower()
    inherited = False
    effective = question

    # Resolve conversational follow-ups from the most recent user turns.
    prior_user_msgs = [
        m.get("content", "") for m in history[-6:] if m.get("role") == "user" and m.get("content")
    ]
    if prior_user_msgs and (_is_followup(question) or (actors and not intents) or (jurisdictions and not intents and not actors)):
        prev_text = " ".join(prior_user_msgs[-2:])
        if not intents:
            prev_intents = _detect_intents(prev_text)
            if prev_intents:
                intents = prev_intents
                inherited = True
                effective = f"{question} (context: {prior_user_msgs[-1]})"
        if not actors and _is_followup(question):
            prev_actors = _detect_actors(prev_text, index)
            if prev_actors and not jurisdictions:
                actors = prev_actors
                inherited = True
                effective = f"{question} (context: {prior_user_msgs[-1]})"

    is_comparison = bool(
        len(actors) >= 2
        or any(w in lower for w in ("compare", "comparison", "versus", " vs ", "differ", "difference", "divergence", "contrast", "across"))
    )
    is_overview = bool(
        not actors
        and not intents
        and any(
            p in lower
            for p in (
                "what is in", "what's in", "what does this", "which firms are",
                "what firms", "what banks", "which banks", "what regulators",
                "which regulators", "what documents", "corpus", "knowledge graph",
                "what can you answer", "help", "overview",
            )
        )
    )

    glossary_matches: list[dict[str, str]] = []
    asks_meaning = any(
        p in lower
        for p in ("what is ", "what does ", "meaning of", "glossary", "explain the term", "define ")
    )
    if asks_meaning or not intents:
        for entry in index.glossary:
            term = entry.get("Term", "")
            syns = [s.strip() for s in entry.get("Synonyms", "").split(",") if s.strip()]
            if any(_contains_phrase(lower, cand) for cand in (term, *syns) if len(cand) > 2):
                glossary_matches.append(entry)

    unknown_entity = _detect_unknown_entity_cue(question, index, actors)
    return Analysis(
        question=question,
        effective_question=effective,
        actors=actors,
        jurisdictions=jurisdictions,
        years=years,
        intents=intents,
        is_comparison=is_comparison,
        is_overview=is_overview,
        glossary_matches=glossary_matches,
        inherited_from_history=inherited,
        unknown_entity=unknown_entity,
    )


# ---------------------------------------------------------------------------
# Retrieval + live SPARQL provenance
# ---------------------------------------------------------------------------

def _sparql_for_analysis(analysis: Analysis, index: _KnowledgeIndex, top_records: list[EvidenceRecord]) -> tuple[str | None, str | None, int]:
    """Run the matching pack SPARQL query or a targeted evidence-trace SPARQL query."""
    primary_intent = analysis.intents[0][0] if analysis.intents else None
    if primary_intent and primary_intent.question_id and primary_intent.question_id in index.pack_by_id:
        # Use the canonical competency/supporting query when it matches the scope.
        q = index.pack_by_id[primary_intent.question_id]
        res = index.service.run_local(q["sparql"])
        return q["id"], q["sparql"], res.count if res.ok else 0

    if analysis.actors:
        values = " ".join(f"<{a.iri}>" for a in analysis.actors[:6])
        sparql = (
            "PREFIX : <https://w3id.org/ai-finance-governance#>\n"
            "PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>\n"
            "PREFIX dcterms: <http://purl.org/dc/terms/>\n\n"
            "SELECT DISTINCT ?actorLabel ?claimLabel ?documentLabel ?page ?quote\n"
            "WHERE {\n"
            f"  VALUES ?actor {{ {values} }}\n"
            "  ?actor rdfs:label ?actorLabel .\n"
            "  {\n"
            "    ?actor (:hasStatement|:hasGovernancePolicy|:hasGovernanceBody|"
            ":hasApprovalProcess|:hasGovernanceFramework|:hasGovernanceRequirement|"
            ":classifiesSystemAs|:requiresDataGovernance|:requiresHumanOversight|"
            ":requiresConformityAssessment) ?claim .\n"
            "  } UNION {\n"
            "    ?claim (:statedBy|:usedByActor) ?actor .\n"
            "  } UNION {\n"
            "    ?actor (:hasGovernanceDisclosure|dcterms:source) ?document .\n"
            "    ?evidence :extractedFrom ?document ; :supportsAssertion ?claim .\n"
            "  }\n"
            "  ?evidence :supportsAssertion ?claim ; :extractedFrom ?document ; :exactText ?quote .\n"
            "  ?claim rdfs:label ?claimLabel .\n"
            "  ?document rdfs:label ?documentLabel .\n"
            "  OPTIONAL { ?evidence :pageReference ?page }\n"
            "}\n"
            "ORDER BY ?actorLabel ?documentLabel ?page\n"
        )
        res = index.service.run_local(sparql)
        return None, sparql, res.count if res.ok else 0

    if top_records:
        values = " ".join(f"<{rec.iri}>" for rec in top_records[:8])
        sparql = (
            "PREFIX : <https://w3id.org/ai-finance-governance#>\n"
            "PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>\n\n"
            "SELECT ?claimLabel ?documentLabel ?page ?section ?exactText\n"
            "WHERE {\n"
            f"  VALUES ?evidence {{ {values} }}\n"
            "  ?evidence :extractedFrom ?document ; :exactText ?exactText .\n"
            "  OPTIONAL { ?evidence :supportsAssertion ?claim . ?claim rdfs:label ?claimLabel }\n"
            "  ?document rdfs:label ?documentLabel .\n"
            "  OPTIONAL { ?evidence :pageReference ?page }\n"
            "  OPTIONAL { ?evidence :sectionReference ?section }\n"
            "}\n"
        )
        res = index.service.run_local(sparql)
        return None, sparql, res.count if res.ok else 0

    return None, None, 0


def _retrieve_evidence(analysis: Analysis, index: _KnowledgeIndex, limit: int = MAX_CITATIONS) -> list[EvidenceRecord]:
    """Combine structured KG matching with BM25 text scoring and entity diversity."""
    if analysis.unknown_entity:
        return []

    query_tokens = _tokenize(analysis.effective_question)
    # Expand tokens with glossary synonyms when relevant.
    for entry in analysis.glossary_matches:
        query_tokens.extend(_tokenize(entry.get("Term", "")))
        query_tokens.extend(_tokenize(entry.get("Synonyms", "")))

    primary_intent = analysis.intents[0][0] if analysis.intents else None
    top_intent_score = analysis.intents[0][1] if analysis.intents else 0.0
    secondary_intents = [
        spec for spec, sc in analysis.intents[1:3]
        if sc >= max(1.4, top_intent_score * 0.75)
    ]
    active_intents = ([primary_intent] if primary_intent else []) + secondary_intents

    target_actor_iris = {a.iri for a in analysis.actors}
    target_jurisdictions = set(analysis.jurisdictions)
    lower_q = analysis.question.lower()

    # Special filter for "firm" vs "regulator" scope clues in the question.
    asks_firms_only = bool(
        not target_actor_iris
        and any(w in lower_q for w in ("which firms", "which banks", "each firm", "firm's", "firms "))
        and not any(w in lower_q for w in ("regulator", "regulators", "regulatory", "frameworks"))
    )
    asks_regulators_only = bool(
        not target_actor_iris
        and any(w in lower_q for w in ("which regulatory", "which regulators", "regulatory frameworks"))
        and not any(w in lower_q for w in ("firm", "firms", "bank", "banks"))
    )

    scored: list[tuple[float, float, EvidenceRecord]] = []
    for rec in index.records:
        rec_actor_iris = {a.iri for a in rec.actors}
        rec_actor_kinds = {a.kind for a in rec.actors}

        # Hard filter if specific actors were named.
        if target_actor_iris and not (rec_actor_iris & target_actor_iris):
            continue

        # Jurisdiction filter when explicitly requested and no specific actors named.
        if target_jurisdictions and not target_actor_iris and not (rec.jurisdictions & target_jurisdictions):
            if not (primary_intent and primary_intent.id in ("cq03_explainability", "cq04_definition", "cq07_framework_refs", "cq10_terminology", "jurisdiction_scope")):
                continue

        if asks_firms_only and "firm" not in rec_actor_kinds:
            continue
        if asks_regulators_only and "regulator" not in rec_actor_kinds:
            continue

        bm25_score = index.bm25(query_tokens, rec)
        struct_score = 0.0

        # Intent-to-graph-structure matching.
        for rank_idx, spec in enumerate(active_intents):
            weight = 1.0 if (rank_idx == 0 or len(active_intents) <= 2) else 0.6
            if spec.classes and (rec.assertion_classes & set(spec.classes)):
                struct_score += 9.0 * weight
            if spec.topics and (rec.topics & set(spec.topics)):
                struct_score += 8.0 * weight
            # Special intent boosts that mirror the exact CQ SPARQL patterns.
            if spec.id == "cq01_policy" and ("AIGovernancePolicy" in rec.assertion_classes):
                struct_score += 6.0 * weight
            elif spec.id == "cq02_model_risk" and ("ModelRisk" in rec.assertion_classes or "GenerativeAIRisk" in rec.assertion_classes or "Risk terminology" in rec.topics):
                struct_score += 6.0 * weight
            elif spec.id == "cq03_explainability" and ("ExplainabilityObligation" in rec.assertion_classes or "Explainability" in rec.assertion_classes):
                struct_score += 7.0 * weight
            elif spec.id == "cq04_definition" and ("DefinitionStatement" in rec.assertion_classes):
                struct_score += 10.0 * weight
            elif spec.id == "cq05_approval" and ("AIDeploymentApproval" in rec.assertion_classes or "Approval" in rec.topics):
                struct_score += 9.0 * weight
            elif spec.id == "cq06_governance_body" and (
                "AIGovernanceBody" in rec.assertion_classes
                or any("committee" in a["label"].lower() for a in rec.assertions)
            ):
                struct_score += 10.0 * weight
            elif spec.id == "cq07_framework_refs" and (
                "Framework references" in rec.topics
                or any(a.get("referencesFrameworks") for a in rec.assertions)
            ):
                struct_score += 10.0 * weight
            elif spec.id == "cq08_high_risk" and (
                "HighRiskTier" in rec.assertion_classes
                or "Risk tiering" in rec.topics
                or "creditworthiness" in rec.raw_text_lower
            ):
                struct_score += 9.0 * weight
            elif spec.id == "cq09_third_party" and (
                "ThirdPartyAIGovernance" in rec.assertion_classes
                or "Third-party governance" in rec.topics
            ):
                struct_score += 9.0 * weight
            elif spec.id == "cq10_terminology" and ("TerminologyUsage" in rec.assertion_classes):
                struct_score += 9.0 * weight
            elif spec.id == "coverage_gaps" and (
                rec.assertion_classes & {"AIGovernancePolicy", "AIGovernanceBody", "AIDeploymentApproval"}
            ):
                struct_score += 7.0 * weight

        # Year boost when user asks about 2024 / 2025 / 2026 specifically.
        bonus = 0.0
        if analysis.years:
            bonus += 4.5 if (rec.years & analysis.years) else -1.5

        # Jurisdiction boost if jurisdiction explicitly named alongside a broader CQ.
        if target_jurisdictions and (rec.jurisdictions & target_jurisdictions):
            bonus += 3.0

        # Actor match boost when user explicitly named actor(s).
        if target_actor_iris and (rec_actor_iris & target_actor_iris):
            bonus += 3.5

        total = struct_score + bonus + bm25_score

        # Reject weak noise hits when neither structural intent nor strong lexical match fired.
        if not target_actor_iris and not active_intents and bm25_score < 2.2:
            continue
        if active_intents and struct_score == 0.0 and bm25_score < 3.5:
            continue
        if total <= 0.1:
            continue
        scored.append((total, struct_score, rec))

    # When strong structural KG hits exist for an intent, drop pure BM25 spillover noise.
    if active_intents and any(st >= 7.0 for _, st, _ in scored):
        scored = [item for item in scored if item[1] >= 4.0]

    # If actor-only query with no intent (e.g. "Tell me about HSBC"), include its top diverse snippets.
    if not scored and target_actor_iris:
        for rec in index.records:
            if {a.iri for a in rec.actors} & target_actor_iris:
                scored.append((1.0, 0.0, rec))

    scored.sort(key=lambda item: (-item[0], item[2].snippet.get("label", ""), item[2].iri))

    # Balance across actors so comparisons / multi-firm queries represent each matching institution.
    if len(scored) <= limit:
        return [rec for _, _, rec in scored]

    selected: list[EvidenceRecord] = []
    seen_iris: set[str] = set()
    per_actor_cap = 2 if (analysis.is_comparison or len(target_actor_iris) != 1) else limit
    if len(target_actor_iris) == 2:
        per_actor_cap = max(3, limit // 2)
    elif len(target_actor_iris) >= 3:
        per_actor_cap = max(2, limit // len(target_actor_iris))

    # First pass: guarantee best hit per distinct actor (so no matching firm/regulator is starved).
    actor_counts: Counter[str] = Counter()
    for _, _, rec in scored:
        if len(selected) >= limit:
            break
        key = rec.actors[0].iri if rec.actors else rec.iri
        if actor_counts[key] == 0:
            selected.append(rec)
            seen_iris.add(rec.iri)
            actor_counts[key] += 1

    # Second pass: fill remaining slots respecting per-actor cap.
    for _, _, rec in scored:
        if len(selected) >= limit:
            break
        if rec.iri in seen_iris:
            continue
        key = rec.actors[0].iri if rec.actors else rec.iri
        if actor_counts[key] < per_actor_cap:
            selected.append(rec)
            seen_iris.add(rec.iri)
            actor_counts[key] += 1

    # Final pass: if slots remain, fill by pure score.
    for _, _, rec in scored:
        if len(selected) >= limit:
            break
        if rec.iri not in seen_iris:
            selected.append(rec)
            seen_iris.add(rec.iri)

    return selected


# ---------------------------------------------------------------------------
# Citation serialization
# ---------------------------------------------------------------------------

def _citation_payload(index_num: int, rec: EvidenceRecord, cited: bool = True) -> dict[str, Any]:
    sn = rec.snippet
    return {
        "index": index_num,
        "cited": cited,
        "iri": sn["iri"],
        "curie": sn["curie"],
        "label": sn["label"],
        "exactText": sn["exactText"],
        "pageReference": sn["pageReference"],
        "pdfPage": sn["pdfPage"],
        "sectionReference": sn["sectionReference"],
        "confidenceLevel": sn["confidenceLevel"],
        "confidenceBand": sn["confidenceBand"],
        "extractionDate": sn["extractionDate"],
        "document": sn["document"],
        "supports": rec.assertions,
        "statuses": rec.statuses,
        "comments": rec.comments,
        "actors": [
            {
                "iri": a.iri,
                "label": a.label,
                "kind": a.kind,
                "jurisdiction": a.jurisdiction,
            }
            for a in rec.actors
        ],
    }


def _short_quote(text: str | None, limit: int = 160) -> str:
    if not text:
        return ""
    cleaned = re.sub(r"\s+", " ", text).strip()
    if len(cleaned) <= limit:
        return cleaned
    cut = cleaned[:limit]
    space = cut.rfind(" ")
    return (cut[:space] if space > limit * 0.6 else cut) + "…"


def _page_tag(rec: EvidenceRecord) -> str:
    sn = rec.snippet
    if sn.get("pdfPage"):
        return f"PDF p. {sn['pdfPage']}"
    if sn.get("pageReference") and sn["pageReference"].lower() != "not paginated":
        return sn["pageReference"]
    if sn.get("sectionReference"):
        return f"§ {sn['sectionReference']}"
    return "archived HTML"


# ---------------------------------------------------------------------------
# Built-in Local Grounded Synthesizer ($0, offline, deterministic)
# ---------------------------------------------------------------------------

def _claim_summary(rec: EvidenceRecord) -> tuple[str, str | None]:
    """Choose the sharpest graph-backed summary and epistemic caveat for a record."""
    # Prefer GovernanceStatement text, then DefinitionStatement text, then TerminologyUsage, then label.
    for a in rec.assertions:
        if a.get("statementText"):
            return a["statementText"], a.get("statementStatus")
    for a in rec.assertions:
        if a.get("definitionText"):
            return f"Defines AI system as: “{a['definitionText']}”", a.get("comment")
    for a in rec.assertions:
        if a.get("usesTerminology"):
            return f"Uses the term **“{a['usesTerminology']}”** ({a['label']}).", a.get("comment")
    primary = rec.assertions[0] if rec.assertions else None
    if primary:
        summary = primary["label"]
        caveat = primary.get("comment") or (
            rec.snippet.get("confidenceLevel")
            if rec.snippet.get("confidenceBand") in ("medium", "low", "review pending")
            else None
        )
        return summary, caveat
    return f"“{_short_quote(rec.snippet.get('exactText'), 150)}”", None


def _corpus_gap_line(records: list[EvidenceRecord], index: _KnowledgeIndex, subject_phrase: str, jurisdictions: list[str]) -> str | None:
    """Explicitly state which covered firms have no recorded evidence, without overclaiming."""
    evidenced_firms = {a.iri for r in records for a in r.actors if a.kind == "firm"}
    candidate_firms = [
        a for a in index.actors.values()
        if a.kind == "firm" and (not jurisdictions or a.jurisdiction in jurisdictions)
    ]
    missing = sorted(a.label for a in candidate_firms if a.iri not in evidenced_firms)
    if not missing or not evidenced_firms:
        return None
    return (
        f"**Corpus note:** No {subject_phrase} is currently recorded in the collected corpus for "
        f"{', '.join(missing)}. Absence from the knowledge graph reflects an evidence gap in the "
        f"collected public sources, not proof that a practice is absent."
    )


def _synthesize_builtin(analysis: Analysis, records: list[EvidenceRecord], index: _KnowledgeIndex) -> tuple[str, list[str]]:
    """Build a clear, grounded, inline-cited natural-language answer from KG evidence."""
    primary_intent = analysis.intents[0][0] if analysis.intents else None

    # 1. Explicit out-of-scope institution / regulator.
    if analysis.unknown_entity:
        firms = sorted(a.label for a in index.actors.values() if a.kind == "firm")
        frameworks = sorted(a.label for a in index.actors.values() if a.kind == "regulator")
        return (
            f"**{analysis.unknown_entity}** is not represented in the collected knowledge graph.\n\n"
            f"The current corpus covers **{_count(len(firms), 'financial institution')}** ({_join_names(firms)}) and "
            f"**{_count(len(frameworks), 'regulatory and standards framework')}** ({_join_names(frameworks)}).\n\n"
            "You can also upload additional public documents and evidence snippets on the **Corpus** tab.",
            list(STARTER_SUGGESTIONS[:3]),
        )

    # 2. Corpus overview / help question.
    if analysis.is_overview:
        firms = sorted(a for a in index.actors.values() if a.kind == "firm")
        regs = sorted(a for a in index.actors.values() if a.kind == "regulator")
        docs = views.documents(index.service)
        lines = [
            f"This knowledge graph covers **{len(firms)} financial institutions**, **{len(regs)} regulatory and standards frameworks**, "
            f"**{len(docs)} archived source documents**, and **{len(index.records)} verified evidence passages**.",
            "",
            "**Financial institutions:** " + ", ".join(f"{f.label} ({f.jurisdiction})" for f in firms),
            "",
            "**Regulatory & standards frameworks:** " + ", ".join(r.label for r in regs),
            "",
            "Ask any question about policies, pre-deployment approval processes, governance committees, AI definitions, "
            "model risk terminology, high-risk tiering, third-party vendor governance, contestability, privacy, fairness, or human oversight. "
            "Every cited passage opens straight to the highlighted page in the archived source.",
        ]
        return "\n".join(lines), list(STARTER_SUGGESTIONS[:3])

    # 3. Named firms or frameworks with no evidence that matches (e.g. APRA CPG 234, ISO 42001, ISO 23894).
    if analysis.actors and not records:
        parts = []
        evidenced = 0
        for actor in analysis.actors:
            desc = actor.description or f"Recorded as a {actor.kind} in {actor.jurisdiction or 'an unspecified jurisdiction'}."
            passages = sum(1 for r in index.records if any(a.iri == actor.iri for a in r.actors))
            if passages:
                evidenced += 1
                extra = (
                    f" {_count(passages, 'evidence passage')} {'is' if passages == 1 else 'are'} recorded for it, "
                    "but none matched this question."
                )
            elif actor.documents:
                doc_names = ", ".join(d["label"] for d in actor.documents)
                extra = f" An archived source document is linked in the corpus ({doc_names}), though no extracted evidence snippets are recorded for it yet."
            else:
                extra = " No source document or extracted evidence snippets are currently archived for it in the corpus."
            parts.append(f"- **{actor.label}** ({actor.jurisdiction or 'scope recorded in graph'}): {desc}{extra}")
        kinds = {a.kind for a in analysis.actors}
        noun = {frozenset({"firm"}): "firm", frozenset({"regulator"}): "framework"}.get(frozenset(kinds), "firm and framework")
        n = len(analysis.actors)
        record_phrase = f"a {noun} record" if n == 1 else f"{n} {noun} records"
        ending = "but no evidence passage matched it" if evidenced else "with no extracted evidence passages yet"
        return (
            f"The knowledge graph includes {record_phrase} for your question, {ending}:\n\n"
            + "\n".join(parts),
            [
                "Which regulatory frameworks explicitly address explainability?",
                "What do ASIC RG 271 and ASIC REP 798 say about AI governance?",
            ],
        )

    # 4. CQ7: frameworks referenced by formal policies, stated from the live graph.
    if primary_intent and primary_intent.id == "cq07_framework_refs" and not analysis.actors:
        lines = _framework_reference_answer(primary_intent, records, index)
        if lines is not None:
            return "\n".join(lines), [
                "Which financial firms operating in Australia have published a formal AI governance policy?",
                "How do banks and regulators define an AI system?",
            ]

    # 5. Pure glossary/concept definition question with no retrieved evidence.
    if not records and analysis.glossary_matches:
        lines = ["Here is how the ontology glossary defines the matching concept(s):"]
        for entry in analysis.glossary_matches[:3]:
            syns = f" *Synonyms:* {entry['Synonyms']}." if entry.get("Synonyms") else ""
            notes = f" *Note:* {entry['Notes']}" if entry.get("Notes") else ""
            lines.append(f"- **{entry['Term']}:** {entry['Definition']} *(Source: {entry.get('Source', 'ontology')})*.{syns}{notes}")
        return "\n".join(lines), list(STARTER_SUGGESTIONS[:3])

    # 6. Nothing grounded found in the knowledge graph.
    if not records:
        firms = sorted(a.label for a in index.actors.values() if a.kind == "firm")
        evidenced_frameworks = sorted({
            a.label for r in index.records for a in r.actors if a.kind == "regulator"
        })
        frameworks_hint = (
            f"one of the **{_count(len(evidenced_frameworks), 'regulatory framework')} with evidence passages** "
            f"({_join_names(evidenced_frameworks)}), "
            if evidenced_frameworks else ""
        )
        return (
            "I could not find verified evidence matching that question in the collected knowledge graph.\n\n"
            f"Try asking about one of the **{_count(len(firms), 'covered financial institution')}** ({_join_names(firms)}), "
            f"{frameworks_hint}"
            "or a governance topic such as **approval processes**, **governance committees**, **AI definitions**, **model risk terminology**, "
            "**third-party vendor governance**, **contestability**, **explainability**, **privacy** or **fairness**.",
            list(STARTER_SUGGESTIONS[:3]),
        )

    # 7. Grounded multi-record synthesis with inline [n] citations!
    lines: list[str] = []

    # Optional glossary preamble when user explicitly asked for a concept's definition alongside evidence.
    if analysis.glossary_matches and any(p in analysis.question.lower() for p in ("what is ", "meaning of", "glossary")):
        g = analysis.glossary_matches[0]
        lines.append(f"In the ontology glossary, **{g['Term']}** is defined as: *{g['Definition']}* (Source: {g.get('Source', 'ontology')}).")
        lines.append("")

    # Opening framing sentence tailored to the question intent & entities.
    actor_names = [a.label for a in analysis.actors]
    if primary_intent:
        lead = _intent_lead(primary_intent, analysis, records, index)
        lines.append(_tidy_stops(lead))
    elif len(actor_names) == 1:
        lines.append(f"Here is what the collected knowledge graph records for **{actor_names[0]}** across its archived sources:")
    elif len(actor_names) >= 2:
        lines.append(f"Comparing **{', '.join(actor_names[:-1])} and {actor_names[-1]}** in the collected knowledge graph:")
    else:
        lines.append("Here are the most relevant evidence-backed findings in the knowledge graph:")
    lines.append("")

    # Group findings cleanly by actor when multiple records exist across institutions/frameworks.
    grouped: list[tuple[str, list[tuple[int, EvidenceRecord]]]] = []
    group_map: dict[str, list[tuple[int, EvidenceRecord]]] = {}
    for idx_num, rec in enumerate(records, 1):
        actor_label = rec.actors[0].label if rec.actors else (rec.snippet.get("document") or {}).get("label", "Source")
        if actor_label not in group_map:
            group_map[actor_label] = []
            grouped.append((actor_label, group_map[actor_label]))
        group_map[actor_label].append((idx_num, rec))

    for actor_label, items in grouped:
        actor_obj = items[0][1].actors[0] if items[0][1].actors else None
        jur_tag = f" ({actor_obj.jurisdiction})" if actor_obj and actor_obj.jurisdiction else ""
        if len(items) == 1:
            idx_num, rec = items[0]
            lines.append(_format_bullet(f"**{actor_label}**{jur_tag}", idx_num, rec, primary_intent))
        else:
            lines.append(f"**{actor_label}**{jur_tag}")
            for idx_num, rec in items:
                doc_date = (rec.snippet.get("document") or {}).get("documentDate") or ""
                prefix = f"{rec.assertions[0]['statementTopic']}" if rec.assertions and rec.assertions[0].get("statementTopic") else (
                    rec.assertions[0]["typeLabels"][0] if rec.assertions and rec.assertions[0].get("typeLabels") else doc_date
                )
                lines.append(_format_bullet(f"**{prefix}**" if prefix else "", idx_num, rec, primary_intent))

    # Add epistemic / corpus-gap caveats where relevant.
    caveat_block = _intent_caveat(primary_intent, analysis, records, index)
    if caveat_block:
        lines.append("")
        lines.append(_tidy_stops(caveat_block))

    follow_ups = _suggest_followups(analysis, records, index)
    return "\n".join(lines), follow_ups


def _count(n: int, singular: str, plural: str | None = None) -> str:
    return f"{n} {singular if n == 1 else (plural or singular + 's')}"


def _join_names(names: list[str], conjunction: str = "and") -> str:
    if len(names) <= 1:
        return "".join(names)
    return f"{', '.join(names[:-1])} {conjunction} {names[-1]}"


def _tidy_stops(text: str) -> str:
    """Drop the extra full stop when a sentence ends with a name like "JPMorgan Chase & Co."."""
    return re.sub(r"(?<!\.)\.\.(?!\.)", ".", text)


def _record_actors(records: list[EvidenceRecord], kind: str | None = None) -> list[ActorRecord]:
    """The firms or frameworks behind these records, sorted by name."""
    found = {a.iri: a for r in records for a in r.actors if kind is None or a.kind == kind}
    return sorted(found.values(), key=lambda a: a.label)


def _scope_phrase(records: list[EvidenceRecord]) -> str:
    """Describe the sources as "**3 firms** (A, B and C) and **2 frameworks** (X and Y)"."""
    actors = _record_actors(records)
    parts = []
    for kind, noun in (("firm", "firm"), ("regulator", "framework")):
        names = [a.label for a in actors if a.kind == kind]
        if names:
            parts.append(f"**{_count(len(names), noun)}** ({_join_names(names)})")
    return " and ".join(parts)


def _users_noun(users: list[ActorRecord], n: int) -> str:
    return _count(n, "firm") if all(a.kind == "firm" for a in users) else _count(n, "organisation")


def _term_users(records: list[EvidenceRecord]) -> list[tuple[str, list[ActorRecord]]]:
    """Group the recorded terms by wording, most widely used first, with the actors that use each."""
    groups: dict[str, tuple[str, list[ActorRecord]]] = {}
    for rec in records:
        if not rec.actors:
            continue
        for assertion in rec.assertions:
            term = (assertion.get("usesTerminology") or "").strip()
            if not term:
                continue
            _, users = groups.setdefault(term.lower(), (term, []))
            if rec.actors[0] not in users:
                users.append(rec.actors[0])
    for _, users in groups.values():
        users.sort(key=lambda a: a.label)
    return sorted(groups.values(), key=lambda g: (-len(g[1]), g[0].lower()))


def _term_listing(terms: list[tuple[str, list[ActorRecord]]]) -> str:
    return _join_names([f"**“{term}”** ({_join_names([a.label for a in users])})" for term, users in terms])


def _risk_term_lead(records: list[EvidenceRecord]) -> str | None:
    """Opening for the model risk question, built from the terms recorded for each firm."""
    terms = _term_users(records)
    if not terms:
        return None
    sentences = []
    top_term, top_users = terms[0]
    rest = terms
    if len(top_users) >= 2:
        sentences.append(
            f"Across the collected disclosures, the most common risk term is **“{top_term}”**. "
            f"It is used by **{_users_noun(top_users, len(top_users))}** ({_join_names([a.label for a in top_users])})."
        )
        rest = terms[1:]
        if rest:
            sentences.append(
                f"{'The other recorded term is' if len(rest) == 1 else 'Other recorded terms are'} {_term_listing(rest)}."
            )
    else:
        sentences.append(
            "Across the collected disclosures, no two firms share a recorded risk term. "
            f"The recorded terms are {_term_listing(rest)}."
        )
    with_term = {a.iri for _, users in terms for a in users}
    without_term = [a.label for a in _record_actors(records, "firm") if a.iri not in with_term]
    if without_term:
        sentences.append(
            f"For {_join_names(without_term)} the graph records a description of the risk rather than a term."
        )
    return " ".join(sentences)


def _terminology_lead(records: list[EvidenceRecord]) -> str | None:
    """Opening for the terminology question, showing which recorded terms are shared and which are not."""
    terms = _term_users(records)
    if not terms:
        return None
    shared = [(t, u) for t, u in terms if len(u) >= 2]
    single = [(t, u) for t, u in terms if len(u) == 1]
    all_firms = all(a.kind == "firm" for _, users in terms for a in users)
    across, one = ("firms", "one firm") if all_firms else ("sources", "one source")
    sentences = []
    if len(shared) == 1:
        term, users = shared[0]
        sentences.append(
            f"**“{term}”** is the only recorded term shared across {across}. "
            f"It is used by **{_users_noun(users, len(users))}** ({_join_names([a.label for a in users])})."
        )
    elif shared:
        sentences.append(f"**{len(shared)} recorded terms** are shared across {across}. They are {_term_listing(shared)}.")
    else:
        sentences.append(f"No recorded term is shared across {across}.")
    if single:
        if shared:
            verb = "is" if len(single) == 1 else "are each"
            sentences.append(f"The other {_count(len(single), 'recorded term')} {verb} used by only {one}:")
        else:
            sentences.append(f"Each of the {_count(len(single), 'recorded term')} is used by only {one}:")
    return " ".join(sentences)


# Status words found in a framework's own description, its evidence statuses or its curator notes.
_FRAMEWORK_STATUS_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("voluntary", re.compile(r"\bvoluntar(?:y|ily)\b", re.I)),
    ("non-binding", re.compile(r"\bnot binding\b|\bnon-binding\b", re.I)),
    ("enacted regulation", re.compile(r"\benacted\b", re.I)),
    ("a proposal", re.compile(r"\bproposed\b|\bproposal\b|\bconsultation\b", re.I)),
)


def _framework_status(actor: ActorRecord, index: _KnowledgeIndex) -> str | None:
    """Read whether a framework is recorded as voluntary, non-binding, enacted or proposed.

    The ontology deliberately keeps this in free text, so the most specific text is read first:
    the framework's own description and evidence statuses, then the curator notes.
    """
    own = [r for r in index.records if r.actors and all(a.iri == actor.iri for a in r.actors)]
    tiers = (
        [actor.description, *(s for r in own for s in r.statuses)],
        [actor.comment, *(c for r in own for c in r.comments)],
    )
    for texts in tiers:
        blob = " ".join(t for t in texts if t)
        for status, pattern in _FRAMEWORK_STATUS_PATTERNS:
            if pattern.search(blob):
                return status
    return None


def _framework_statuses(records: list[EvidenceRecord], index: _KnowledgeIndex) -> dict[str | None, list[str]]:
    grouped: dict[str | None, list[str]] = {}
    for actor in _record_actors(records, "regulator"):
        grouped.setdefault(_framework_status(actor, index), []).append(actor.label)
    return grouped


def _explainability_lead(records: list[EvidenceRecord], index: _KnowledgeIndex) -> str:
    sentences = [f"The knowledge graph records explainability and transparency provisions from {_scope_phrase(records)}."]
    statuses = _framework_statuses(records, index)
    for status in ("enacted regulation", "a proposal", "non-binding", "voluntary"):
        names = statuses.get(status)
        if names:
            sentences.append(f"{_join_names(names)} {'is' if len(names) == 1 else 'are'} recorded as {status}.")
    if statuses.get(None):
        names = statuses[None]
        sentences.append(f"No binding status is recorded for {_join_names(names)}.")
    return " ".join(sentences)


def _explainability_scope_note(records: list[EvidenceRecord], index: _KnowledgeIndex) -> str:
    statuses = _framework_statuses(records, index)
    sentences = []
    if statuses.get("voluntary") or statuses.get("non-binding"):
        sentences.append("Voluntary and non-binding frameworks recommend practices rather than require them.")
    if statuses.get("enacted regulation"):
        sentences.append("Enacted regulation applies only within its stated scope.")
    sentences.append("Whether any of these applies to a specific institution needs a separate legal assessment.")
    return "**Scope note:** " + " ".join(sentences)


def _definition_text(rec: EvidenceRecord) -> str:
    for assertion in rec.assertions:
        if assertion.get("definitionText"):
            return assertion["definitionText"]
    return rec.snippet.get("exactText") or ""


def _word_pairs(text: str) -> set[tuple[str, str]]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return set(zip(words, words[1:]))


_CLOSE_WORDING_SHARE = 0.6  # share of a firm definition's word pairs that also appear in the framework's


def _definition_lead(records: list[EvidenceRecord], index: _KnowledgeIndex) -> str:
    definitions = [r for r in records if "DefinitionStatement" in r.assertion_classes and r.actors] or records
    sentences = [
        f"The knowledge graph records **{_count(len(definitions), 'explicit AI system definition')}** "
        f"from {_join_names([a.label for a in _record_actors(definitions)])}."
    ]
    firm_defs = [r for r in definitions if r.actors[0].kind == "firm"]
    framework_defs = [r for r in definitions if r.actors[0].kind == "regulator"]
    followers: dict[str, list[ActorRecord]] = {}
    for firm_rec in firm_defs:
        pairs = _word_pairs(_definition_text(firm_rec))
        if not pairs:
            continue
        best: tuple[float, str] | None = None
        for fw_rec in framework_defs:
            fw_text = f"{_definition_text(fw_rec)} {fw_rec.snippet.get('exactText') or ''}"
            share = len(pairs & _word_pairs(fw_text)) / len(pairs)
            if share >= _CLOSE_WORDING_SHARE and (best is None or share > best[0]):
                best = (share, fw_rec.actors[0].label)
        if best and firm_rec.actors[0] not in followers.setdefault(best[1], []):
            followers[best[1]].append(firm_rec.actors[0])

    policy_refs: dict[str, set[str]] = {}
    for policy in _formal_policy_links(index) or []:
        policy_refs.setdefault(policy["firmLabel"], set()).update(policy["frameworks"])
    for rec in firm_defs:
        for assertion in rec.assertions:
            policy_refs.setdefault(rec.actors[0].label, set()).update(assertion.get("referencesFrameworks") or [])

    for framework, firms in followers.items():
        firms.sort(key=lambda a: a.label)
        names = [a.label for a in firms]
        citing = [n for n in names if framework in policy_refs.get(n, set())]
        if len(names) == 1:
            sentence = f"The definition of {names[0]} closely follows the wording of the **{framework}** definition"
        else:
            sentence = f"The definitions of {_join_names(names)} closely follow the wording of the **{framework}** definition"
        if not citing:
            who = "the firm" if len(names) == 1 else ("either firm" if len(names) == 2 else "any of these firms")
            sentence += f", but the graph records no citation of the {framework} by {who}."
        elif len(citing) == len(names):
            sentence += f", and the graph records that {'it cites' if len(names) == 1 else 'each of them cites'} the {framework}."
        else:
            sentence += f". The graph records a citation of the {framework} by {_join_names(citing)} only."
        sentences.append(sentence)
    return " ".join(sentences)


# Links that would state that two governance concepts are the same or nearly the same.
_EQUIVALENCE_PREDICATES = (OWL.sameAs, OWL.equivalentClass, SKOS.exactMatch, SKOS.closeMatch)


def _records_linked_as_equivalent(left: list[EvidenceRecord], right: list[EvidenceRecord], index: _KnowledgeIndex) -> bool:
    left_nodes = {URIRef(a["value"]) for r in left for a in r.assertions}
    right_nodes = {URIRef(a["value"]) for r in right for a in r.assertions}
    g = index.graph
    for node in left_nodes:
        for pred in _EQUIVALENCE_PREDICATES:
            if any(obj in right_nodes for obj in g.objects(node, pred)):
                return True
            if any(subj in right_nodes for subj in g.subjects(pred, node)):
                return True
    return False


def _high_risk_lead(records: list[EvidenceRecord], index: _KnowledgeIndex) -> str:
    framework_recs = [r for r in records if r.actors and r.actors[0].kind == "regulator"]
    firm_recs = [r for r in records if r.actors and r.actors[0].kind == "firm"]
    frameworks = [a.label for a in _record_actors(framework_recs, "regulator")]
    firms = [a.label for a in _record_actors(firm_recs, "firm")]
    parts = []
    if frameworks:
        parts.append(f"**regulatory high-risk classification** from {_join_names(frameworks)}")
    if firms:
        parts.append(f"**internal model tiering** from {_join_names(firms)}")
    if not parts:
        return "Evidence-backed findings in the knowledge graph for **high-risk AI vocabulary and model tiering**:"
    lead = f"The knowledge graph records {' and '.join(parts)}."
    if frameworks and firms:
        if _records_linked_as_equivalent(framework_recs, firm_recs, index):
            lead += " It links them as equivalent concepts:"
        else:
            lead += " It records them separately, without asserting legal equivalence between them:"
    return lead


def _status_kinds(records: list[EvidenceRecord]) -> list[str]:
    """The kind of each recorded statement, taken from the first part of its status."""
    kinds: list[str] = []
    for rec in records:
        for status in rec.statuses[:1]:
            kind = status.split(";", 1)[0].strip()
            if kind and kind[:2] != kind[:2].upper():
                kind = kind[0].lower() + kind[1:]
            if kind and kind not in kinds:
                kinds.append(kind)
    return kinds


def _published_policy_note(records: list[EvidenceRecord], index: _KnowledgeIndex) -> str | None:
    """Separate formal policies with a published page from those only named in a disclosure."""
    firms = {a.label for a in _record_actors(records, "firm")}
    policies = [p for p in (_formal_policy_links(index) or []) if p["firmLabel"] in firms]
    published = [f"*{p['policyLabel']}*" for p in policies if p.get("url")]
    unpublished = [f"*{p['policyLabel']}*" for p in policies if not p.get("url")]
    if not unpublished:
        return None
    sentences = []
    if published:
        sentences.append(f"A published policy page is recorded for {_join_names(published)}.")
    if len(unpublished) == 1:
        sentences.append(
            f"No published page is recorded for {unpublished[0]}, so it should not be treated as a public policy."
        )
    else:
        sentences.append(
            f"No published page is recorded for {_join_names(unpublished)}, so they should not be treated as public policies."
        )
    return "**Epistemic note:** " + " ".join(sentences)


_AI_NAMED = re.compile(r"\bAI\b|artificial intelligence", re.I)


def _governance_body_note(records: list[EvidenceRecord]) -> str | None:
    """Point out which recorded bodies are not named as AI bodies, so no AI remit is assumed."""
    bodies: list[str] = []
    for rec in records:
        for assertion in rec.assertions:
            if "AIGovernanceBody" in assertion.get("classes", ()) and assertion["label"] not in bodies:
                bodies.append(assertion["label"])
    if not bodies:
        return None
    ai_named = [b for b in bodies if _AI_NAMED.search(b)]
    others = [b for b in bodies if not _AI_NAMED.search(b)]
    if not others:
        return None
    caution = "so an AI oversight remit should not be assumed unless the disclosure states one."
    total = _count(len(bodies), "recorded body", "recorded bodies")
    if not ai_named:
        return f"**Epistemic note:** None of the {total} has AI in its name, {caution}"
    one_ai, one_other = len(ai_named) == 1, len(others) == 1
    return (
        f"**Epistemic note:** Of the {total}, {len(ai_named)} {'has AI in its' if one_ai else 'have AI in their'} name. "
        f"{'It is' if one_ai else 'They are'} {_join_names(ai_named)}. "
        f"The other {len(others)} {'is' if one_other else 'are'} {_join_names(others)}. "
        f"{'Its name does' if one_other else 'Their names do'} not mention AI, {caution}"
    )


def _hidden_scope_notes(records: list[EvidenceRecord]) -> list[str]:
    """Curator notes too long to show beside a firm's finding, cut to the sentences about that firm."""
    notes: list[str] = []
    for rec in records:
        if not rec.actors or rec.actors[0].kind != "firm":
            continue
        _, caveat = _claim_summary(rec)
        if not caveat or len(caveat) <= 140:
            continue
        aliases = [a for a in rec.actors[0].aliases if len(a) >= 3]
        for sentence in re.split(r"(?<=[.!?])\s+", caveat):
            lowered = sentence.lower()
            if any(_contains_phrase(lowered, alias) for alias in aliases) and sentence not in notes:
                notes.append(sentence)
    return notes


# Every formal AI governance policy held by a firm, with any framework it explicitly references.
# Uses the same graph patterns as the CQ7 competency query, without requiring a reference.
_POLICY_FRAMEWORK_SPARQL = """PREFIX : <https://w3id.org/ai-finance-governance#>
PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>

SELECT DISTINCT ?firm ?policy ?framework ?url
WHERE {
  ?firm a :FinancialInstitution ;
        :hasGovernancePolicy ?policy .
  ?policy rdf:type/rdfs:subClassOf* :AIGovernancePolicy .
  OPTIONAL {
    ?policy :referencesFramework ?framework .
    ?framework a :RegulatoryFramework .
  }
  OPTIONAL { ?policy :policyURL ?url }
}
"""


def _formal_policy_links(index: _KnowledgeIndex) -> list[dict[str, Any]] | None:
    """Return each firm's formal AI policies, their published page and the frameworks they reference.

    Returns None if the query fails.
    """
    res = index.service.run_local(_POLICY_FRAMEWORK_SPARQL)
    if not res.ok:
        return None
    labels = index.service.labels
    policies: dict[str, dict[str, Any]] = {}
    for firm, policy, framework, url in res.rows:
        if not firm or not policy:
            continue
        entry = policies.setdefault(policy["value"], {
            "policy": policy["value"],
            "policyLabel": labels.get(policy["value"], curie(policy["value"])),
            "firmLabel": labels.get(firm["value"], curie(firm["value"])),
            "frameworks": [],
            "url": None,
        })
        if url and not entry["url"]:
            entry["url"] = url["value"]
        if framework:
            fw_label = labels.get(framework["value"], curie(framework["value"]))
            if fw_label not in entry["frameworks"]:
                entry["frameworks"].append(fw_label)
    for entry in policies.values():
        entry["frameworks"].sort()
    return sorted(policies.values(), key=lambda p: (p["firmLabel"], p["policyLabel"]))


def _framework_reference_answer(
    intent: IntentSpec, records: list[EvidenceRecord], index: _KnowledgeIndex,
) -> list[str] | None:
    """Answer CQ7 from the graph as it stands, so corpus additions change the answer."""
    policies = _formal_policy_links(index)
    if policies is None:
        return None
    referencing = [p for p in policies if p["frameworks"]]
    citation_no = {rec.iri: n for n, rec in enumerate(records, 1)}
    policy_citations: dict[str, list[int]] = {}
    for rec in records:
        for assertion in rec.assertions:
            if assertion["value"] in {p["policy"] for p in referencing}:
                policy_citations.setdefault(assertion["value"], []).append(citation_no[rec.iri])
    cited_for_policies = {n for nums in policy_citations.values() for n in nums}

    lines: list[str] = []
    if not policies:
        lines.append(
            "The knowledge graph records no formal AI governance policy for any firm, "
            "so there are no policy-level framework references to report."
        )
    elif not referencing:
        firms = sorted({p["firmLabel"] for p in policies})
        lines.append(
            "No firm's **formal AI governance policy** in the knowledge graph explicitly references "
            "an international AI governance framework. This covers the "
            f"**{_count(len(policies), 'formal policy', 'formal policies')}** recorded for "
            f"**{_count(len(firms), 'firm')}** ({_join_names(firms)})."
        )
    else:
        lines.append(
            f"**{len(referencing)} of the {_count(len(policies), 'formal AI governance policy', 'formal AI governance policies')}** "
            "in the knowledge graph explicitly "
            f"{'references' if len(referencing) == 1 else 'reference'} an international AI governance framework:"
        )
        for p in referencing:
            frameworks = _join_names([f"**{fw}**" for fw in p["frameworks"]])
            cites = "".join(f" [{n}]" for n in sorted(set(policy_citations.get(p["policy"], []))))
            lines.append(f"- **{p['firmLabel']}:** *{p['policyLabel']}* references {frameworks}.{cites}")
        others = [p for p in policies if not p["frameworks"]]
        if others:
            lines.append("")
            lines.append(
                f"The other {_count(len(others), 'formal policy', 'formal policies')} "
                f"({_join_names([p['policyLabel'] for p in others])}) "
                f"{'does' if len(others) == 1 else 'do'} not reference a framework."
            )

    # Framework references found in other disclosures, such as annual reports or submissions.
    other_records = [
        rec for rec in records
        if citation_no[rec.iri] not in cited_for_policies and rec.topics & set(intent.topics)
    ]
    if other_records:
        names = list(dict.fromkeys(rec.actors[0].label for rec in other_records if rec.actors))
        kinds = {rec.actors[0].kind for rec in other_records if rec.actors}
        noun = _count(len(names), "firm") if kinds == {"firm"} else _count(len(names), "source")
        lines.append("")
        lines.append(
            f"{'However, ' if not referencing else ''}**{noun}** ({_join_names(names)})"
            f"{' also' if referencing else ''} {'references' if len(names) == 1 else 'reference'} "
            "external frameworks in other public disclosures that are not formal AI policies:"
        )
        for rec in other_records:
            actor_name = rec.actors[0].label if rec.actors else "Source"
            summary, status = _claim_summary(rec)
            quote = _short_quote(rec.snippet.get("exactText"), 140)
            note = f" *({status})*" if status else ""
            lines.append(f"- **{actor_name}:** {summary} “{quote}” [{citation_no[rec.iri]}]{note}")
    return lines


def _intent_lead(intent: IntentSpec, analysis: Analysis, records: list[EvidenceRecord], index: _KnowledgeIndex) -> str:
    actors_in_res = [a.label for a in _record_actors(records)]
    firms_in_res = [a.label for a in _record_actors(records, "firm")]

    if intent.id == "cq01_policy":
        scope = f" in {_join_names(analysis.jurisdictions)}" if analysis.jurisdictions else ""
        names = firms_in_res or actors_in_res
        return (
            f"The knowledge graph records formal or public AI governance policies{scope} for "
            f"**{_count(len(names), 'institution')}** ({_join_names(names)}):"
        )
    if intent.id == "cq02_model_risk":
        lead = _risk_term_lead(records)
        if lead:
            return lead
    if intent.id == "cq03_explainability":
        return _explainability_lead(records, index)
    if intent.id == "cq04_definition":
        return _definition_lead(records, index)
    if intent.id == "cq05_approval":
        return (
            "The collected corpus records pre-deployment review, validation or approval processes for "
            f"**{_count(len(firms_in_res), 'firm')}** ({_join_names(firms_in_res)}):"
        )
    if intent.id == "cq06_governance_body":
        return (
            "The knowledge graph records internal AI or model risk governance bodies for "
            f"**{_count(len(firms_in_res), 'firm')}** ({_join_names(firms_in_res)}):"
        )
    if intent.id == "cq08_high_risk":
        return _high_risk_lead(records, index)
    if intent.id == "cq09_third_party":
        return (
            "The knowledge graph records third-party and vendor AI governance evidence from "
            f"{_scope_phrase(records)}:"
        )
    if intent.id == "cq10_terminology":
        lead = _terminology_lead(records)
        if lead:
            return lead
    if intent.id == "topic_contestability":
        lead = (
            "The knowledge graph records statements on **contestability, complaints and challenging AI decisions** "
            f"from {_scope_phrase(records)}."
        )
        kinds = _status_kinds(records)
        examples = [k for k in kinds if k in sorted(kinds, key=len)[:3]]
        if examples:
            lead += f" Where a status is recorded, such as {_join_names(examples, 'or')}, it is shown after the finding:"
        return lead
    if intent.id == "coverage_gaps":
        return "Summary of evidenced policies, governance bodies, and approval processes recorded in the collected corpus:"
    top_score = analysis.intents[0][1] if analysis.intents else 0.0
    co_intents = [spec for spec, sc in analysis.intents[:2] if sc >= max(1.4, top_score * 0.75)]
    if len(co_intents) == 2:
        topic_desc = f"**{co_intents[0].label.lower()}** and **{co_intents[1].label.lower()}**"
    else:
        topic_desc = f"**{intent.label.lower()}**"
    if len(analysis.actors) >= 2:
        names = [a.label for a in analysis.actors]
        return f"Comparing **{', '.join(names[:-1])} and {names[-1]}** on {topic_desc}:"
    return f"Evidence-backed findings in the knowledge graph for {topic_desc}:"


def _format_bullet(prefix: str, idx_num: int, rec: EvidenceRecord, intent: IntentSpec | None) -> str:
    summary, caveat = _claim_summary(rec)
    quote = _short_quote(rec.snippet.get("exactText"), 155)
    page_tag = _page_tag(rec)
    doc_label = (rec.snippet.get("document") or {}).get("label", "")

    # Avoid duplicating quote if summary already embeds the exact definition text.
    if quote and quote.lower()[:40] not in summary.lower():
        body = f"{summary} — *“{quote}”* ({doc_label}, {page_tag}) [{idx_num}]"
    else:
        body = f"{summary} ({doc_label}, {page_tag}) [{idx_num}]"

    # Surface concise epistemic status or caveat where it adds essential precision.
    if caveat and len(caveat) <= 140 and caveat.lower() not in body.lower():
        body += f" — _{caveat}_"
    elif rec.statuses and rec.statuses[0].lower() not in body.lower():
        body += f" — _{rec.statuses[0]}_"

    return f"- {prefix}: {body}" if prefix else f"- {body}"


def _intent_caveat(intent: IntentSpec | None, analysis: Analysis, records: list[EvidenceRecord], index: _KnowledgeIndex) -> str | None:
    if not intent:
        return None

    def with_gap(note: str | None, subject: str) -> str | None:
        gap = _corpus_gap_line(records, index, subject, analysis.jurisdictions)
        return " ".join(part for part in (note, gap) if part) or None

    if intent.id == "cq01_policy" and not analysis.actors:
        return with_gap(_published_policy_note(records, index), "formal AI governance policy")
    if intent.id == "cq05_approval" and not analysis.actors:
        return with_gap(None, "AI deployment approval or pre-use review process")
    if intent.id == "cq06_governance_body" and not analysis.actors:
        return with_gap(_governance_body_note(records), "AI governance body")
    if intent.id == "cq03_explainability":
        return _explainability_scope_note(records, index)
    if intent.id == "cq09_third_party" and not analysis.actors:
        notes = _hidden_scope_notes(records)
        return with_gap("**Scope note:** " + " ".join(notes) if notes else None, "firm third-party AI governance practice")
    if intent.id == "coverage_gaps":
        # Run live coverage-gaps SPARQL to report exact yes / not verified matrix.
        q = index.pack_by_id.get("coverage-gaps")
        if q:
            res = index.service.run_local(q["sparql"])
            if res.ok and res.rows:
                rows_md = [
                    f"- **{row[0]['value']}**: formal policy = `{row[1]['value']}`, governance body = `{row[2]['value']}`, approval process = `{row[3]['value']}`"
                    for row in res.rows
                ]
                return (
                    f"**Coverage across all {_count(len(res.rows), 'institution')}** "
                    "(`not verified` means not evidenced in collected sources, not absent):\n" + "\n".join(rows_md)
                )
    return None


def _suggest_followups(analysis: Analysis, records: list[EvidenceRecord], index: _KnowledgeIndex) -> list[str]:
    suggestions: list[str] = []
    primary_intent = analysis.intents[0][0] if analysis.intents else None
    seen_actors = {a.local for a in analysis.actors} | {a.local for r in records for a in r.actors}

    if len(analysis.actors) == 1:
        actor = analysis.actors[0]
        if actor.kind == "firm":
            other = "HSBC" if actor.local != "HSBC" else "Westpac"
            suggestions.append(f"Compare {actor.label} with {other}")
            suggestions.append(f"What does {actor.label} say about privacy and fairness?")
        else:
            suggestions.append(f"Which firms mention concepts related to {actor.label}?")
    elif primary_intent:
        if primary_intent.id == "cq05_approval":
            suggestions.append("What exceptions does JPMorgan allow for pre-use model review?")
            suggestions.append("Which governance bodies oversee AI risk at each firm?")
        elif primary_intent.id == "cq04_definition":
            suggestions.append("How do Australian firms' terms compare with US and UK counterparts?")
            suggestions.append("Which firms have published a formal AI governance policy?")
        elif primary_intent.id == "cq09_third_party":
            suggestions.append("What did ASIC REP 798 find about AI governance gaps and documentation?")
            suggestions.append("What due diligence does OAIC advise for commercial AI products?")
        elif primary_intent.id == "topic_contestability":
            suggestions.append("What explainability obligations exist across regulatory frameworks?")
            suggestions.append("What do banks say about human oversight of AI systems?")
        elif primary_intent.id == "cq08_high_risk":
            suggestions.append("How does the EU AI Act define territorial scope for third-country firms?")
            suggestions.append("What term does each firm use for model risk?")
        elif primary_intent.id == "cq06_governance_body":
            suggestions.append("Which firms describe a pre-deployment approval process?")
            firm_count = sum(1 for a in index.actors.values() if a.kind == "firm")
            suggestions.append(f"Show coverage gaps across all {firm_count} financial institutions.")

    # Fill up to 3 distinct helpful follow-ups.
    for fallback in STARTER_SUGGESTIONS:
        if len(suggestions) >= 3:
            break
        if fallback.lower() != analysis.question.lower() and fallback not in suggestions:
            suggestions.append(fallback)
    return suggestions[:3]


# ---------------------------------------------------------------------------
# Free Local LLM integration (Ollama & loopback OpenAI-compatible servers)
# ---------------------------------------------------------------------------

def _validate_local_url(url: str, *, allow_remote_env: bool = False) -> str:
    """Validate an LLM endpoint URL and restrict client-supplied URLs to loopback."""
    cleaned = (url or "").strip().rstrip("/")
    if not cleaned:
        raise ValueError("Enter a local server URL (for example http://127.0.0.1:11434).")
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("The local LLM URL must start with http:// or https://.")
    if not allow_remote_env:
        host = parsed.hostname.lower()
        if host != "localhost":
            try:
                is_loop = ip_address(host).is_loopback
            except ValueError:
                is_loop = False
            if not is_loop:
                raise ValueError(
                    "For security and zero-cost operation, custom LLM URLs must point to localhost / 127.0.0.1."
                )
    return cleaned


def probe_ollama(base_url: str | None = None) -> dict[str, Any]:
    """Check whether a free local Ollama server is running and list its models."""
    raw = base_url or os.environ.get("AFG_OLLAMA_URL") or DEFAULT_OLLAMA_URL
    try:
        url = _validate_local_url(raw, allow_remote_env=bool(os.environ.get("AFG_ALLOW_REMOTE_LLM")))
    except ValueError as exc:
        return {"available": False, "url": raw, "models": [], "error": str(exc)}
    req = urllib.request.Request(f"{url}/api/tags", method="GET")
    try:
        with urllib.request.urlopen(req, timeout=OLLAMA_PROBE_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        models = [
            m["name"] for m in data.get("models", [])
            if isinstance(m, dict) and isinstance(m.get("name"), str)
        ]
        return {"available": True, "url": url, "models": models, "error": None}
    except (urllib.error.URLError, TimeoutError, socket.timeout, OSError, ValueError):
        return {"available": False, "url": url, "models": [], "error": None}


def _build_llm_messages(
    analysis: Analysis,
    records: list[EvidenceRecord],
    history: list[dict[str, str]],
    index: _KnowledgeIndex,
) -> list[dict[str, str]]:
    """Construct a tightly grounded Graph-RAG prompt for a free local LLM."""
    evidence_blocks: list[str] = []
    for i, rec in enumerate(records, 1):
        sn = rec.snippet
        doc = sn.get("document") or {}
        actors_str = ", ".join(f"{a.label} ({a.jurisdiction or a.kind})" for a in rec.actors) or "Unknown"
        assertions_str = "; ".join(
            f"{a['label']}"
            + (f" [status: {a['statementStatus']}]" if a.get("statementStatus") else "")
            + (f" [references: {', '.join(a['referencesFrameworks'])}]" if a.get("referencesFrameworks") else "")
            for a in rec.assertions
        )
        caveats_str = " | ".join(rec.comments) if rec.comments else ""
        block = (
            f"[{i}] Actor: {actors_str}\n"
            f"    Document: {doc.get('label', 'Unknown')} ({doc.get('documentDate', '')})\n"
            f"    Location: {sn.get('pageReference') or 'Not paginated'}"
            + (f" · Section: {sn['sectionReference']}" if sn.get("sectionReference") else "") + "\n"
            f"    Graph assertion: {assertions_str}\n"
            f"    Exact verbatim quote: \"{sn.get('exactText') or ''}\""
            + (f"\n    Caveat: {caveats_str}" if caveats_str else "")
        )
        evidence_blocks.append(block)

    system_prompt = (
        "You are an AI Finance Governance research assistant answering questions strictly over a local RDF knowledge graph.\n"
        "RULES:\n"
        "1. Base every claim ONLY on the numbered KNOWLEDGE GRAPH EVIDENCE below. Never invent facts, documents, pages, or institutions.\n"
        "2. Cite every factual claim inline using exact square-bracket numbers like [1] or [2] that correspond to the numbered evidence below. Do not invent citation numbers.\n"
        "3. Preserve epistemic qualifiers and caveats faithfully (e.g. voluntary vs binding, self-report vs verified implementation, exceptions explicitly allowed, consultation status dates).\n"
        "4. Never claim that a firm lacks a practice merely because it is absent from the evidence; state that it is not verified in the collected corpus.\n"
        "5. Keep your answer concise, well-structured with bullet points where comparing institutions, and directly answer the user's question."
    )

    context_header = (
        f"KNOWLEDGE GRAPH COVERAGE: {sum(1 for a in index.actors.values() if a.kind == 'firm')} financial institutions, "
        f"{sum(1 for a in index.actors.values() if a.kind == 'regulator')} regulatory frameworks, "
        f"{len(index.records)} verified evidence passages.\n\n"
    )
    if evidence_blocks:
        context_text = context_header + "KNOWLEDGE GRAPH EVIDENCE:\n" + "\n\n".join(evidence_blocks)
    else:
        context_text = (
            context_header
            + "KNOWLEDGE GRAPH EVIDENCE: None matched this query. State clearly that no verified evidence was found in the collected corpus."
        )

    messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
    for turn in history[-4:]:
        role = turn.get("role")
        content = (turn.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content[:1200]})
    messages.append({
        "role": "user",
        "content": f"{context_text}\n\nUSER QUESTION:\n{analysis.question}",
    })
    return messages


def _call_ollama(base_url: str, model: str, messages: list[dict[str, str]]) -> str:
    payload = json.dumps({
        "model": model,
        "messages": messages,
        "stream": False,
        "options": {"temperature": 0.1},
    }).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}/api/chat",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=LLM_REQUEST_TIMEOUT) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    content = ((data.get("message") or {}).get("content") or "").strip()
    if not content:
        raise RuntimeError("Ollama returned an empty response.")
    return content


def _call_local_openai(base_url: str, model: str, messages: list[dict[str, str]]) -> str:
    endpoint = base_url if base_url.endswith("/chat/completions") else (
        f"{base_url}/chat/completions" if base_url.endswith("/v1") else f"{base_url}/v1/chat/completions"
    )
    payload = json.dumps({
        "model": model,
        "messages": messages,
        "temperature": 0.1,
        "stream": False,
    }).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    api_key = os.environ.get("AFG_LLM_API_KEY", "").strip()
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(endpoint, data=payload, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=LLM_REQUEST_TIMEOUT) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    choices = data.get("choices") or []
    content = ((choices[0].get("message") or {}).get("content") if choices else "") or ""
    content = content.strip()
    if not content:
        raise RuntimeError("The local LLM returned an empty response.")
    return content


# ---------------------------------------------------------------------------
# Citation support check for local LLM answers
# ---------------------------------------------------------------------------
#
# A citation number being in range only proves the passage exists. Each `[n]` is
# also checked against the sentence it is attached to:
#   1. Actors: if the sentence names a firm or framework, the passage must belong
#      to it or mention it.
#   2. Specifics: every number in the sentence (years, days, articles, pages) must
#      appear in the passage or its document details.
#   3. Wording: enough of the sentence's distinctive words must appear in the
#      passage, its graph assertions or caveats. Rare words count for more.
# A citation that fails is moved to a retrieved passage that does support the
# sentence, or removed. A cited sentence left with no support is marked `[?]`.

UNVERIFIED_MARK = "[?]"
_SUPPORT_THRESHOLD = 0.5        # share of a sentence's weighted wording a single cited passage must back
_SUPPORT_THRESHOLD_SHARED = 0.3  # each passage in a group like [1, 2] only needs to back part of it

# Words that frame or hedge a claim ("HSBC states that…", "though possibly…") rather than
# carry its content. They are left out of the wording comparison.
_CLAIM_FRAMING_WORDS = frozenset({
    "according", "additionally", "address", "addresses", "also", "although", "among", "annual",
    "appear", "appears", "around", "because", "both", "certain", "cite", "cited", "citation",
    "clearly", "collected", "corpus", "cover", "covers", "currently", "describe", "described",
    "describes", "discuss", "discusses", "document", "documents", "emphasise", "emphasises",
    "emphasize", "emphasizes", "especially", "even", "evidence", "example", "explain", "explains",
    "explicitly", "furthermore", "generally", "give", "gives", "graph", "hence", "highlight",
    "highlights", "however", "include", "included", "includes", "including", "indicate",
    "indicates", "instead", "keep", "keeps", "knowledge", "like", "likely", "made", "make",
    "makes", "many", "may", "mention", "mentioned", "mentions", "might", "must", "need", "needs",
    "notably", "note", "noted", "notes", "often", "outline", "outlines", "overall", "page",
    "pages", "particular", "particularly", "passage", "passages", "pdf", "html", "per", "possible", "possibly",
    "rather", "regarding", "report", "reported", "reports", "run", "runs", "said", "section",
    "seem", "seems", "set", "sets", "several", "shall", "since", "source", "sources",
    "specifically", "state", "stated", "statement", "states", "still", "take", "takes", "therefore",
    "though", "thus", "toward", "towards", "typically", "upon", "uses", "usually", "various", "via",
    "well", "whereas", "whether", "yet",
})
_ABBREVIATIONS = frozenset({
    "approx", "art", "cf", "co", "corp", "dr", "e.g", "etc", "fig", "i.e", "inc", "ltd", "mr",
    "ms", "no", "p", "para", "plc", "pp", "sec", "st", "u.k", "u.s", "vs",
})
_CITATION_RUN = re.compile(r"\[\d+(?:\s*,\s*\d+)*\](?:[ \t]*,?[ \t]*\[\d+(?:\s*,\s*\d+)*\])*")
_SENTENCE_END = re.compile(r"[.!?][\"”’')]*(?=\s|$)")
_NUMBER = re.compile(r"\d+(?:\.\d+)?")


def _normalise(text: str) -> str:
    return (
        (text or "").lower()
        .replace("‘", "'").replace("’", "'")
        .replace("“", '"').replace("”", '"')
        .replace("–", "-").replace("—", "-")
    )


def _canonical_stem(word: str) -> str:
    """Stem until stable so "exceptions", "exception" and "excepted" share one form."""
    for _ in range(3):
        stemmed = _stem(word)
        if stemmed == word:
            break
        word = stemmed
    return word


_FRAMING_STEMS = frozenset(_canonical_stem(w) for w in _CLAIM_FRAMING_WORDS)


def _content_terms(text: str) -> frozenset[str]:
    terms: set[str] = set()
    for word in re.findall(r"[a-z0-9]+", _normalise(text)):
        if len(word) < 2 or word.isdigit() or word in _STOPWORDS or word in _CLAIM_FRAMING_WORDS:
            continue
        stem = _canonical_stem(word)
        if stem not in _FRAMING_STEMS:
            terms.add(stem)
    return frozenset(terms)


@dataclass(frozen=True)
class _SupportProfile:
    """What one evidence passage can back: its wording, actors and specifics."""
    actor_iris: frozenset[str]
    terms: frozenset[str]
    quote_terms: frozenset[str]  # words of the verbatim passage alone
    haystack: str  # normalised passage text plus document details, for numbers
    quote: str     # normalised verbatim passage, for organisations it mentions


def _support_profile(rec: EvidenceRecord) -> _SupportProfile:
    """Mirror the evidence block the local LLM receives for this passage."""
    sn = rec.snippet
    doc = sn.get("document") or {}
    parts: list[str] = [
        sn.get("exactText") or "",
        sn.get("sectionReference") or "",
        doc.get("label") or "",
        doc.get("documentType") or "",
        *rec.statuses,
        *rec.comments,
        *(f"{a.label} {a.jurisdiction or ''}" for a in rec.actors),
    ]
    for a in rec.assertions:
        parts.extend(
            p for p in (
                a.get("label"), a.get("statementText"), a.get("definitionText"),
                a.get("usesTerminology"), a.get("comment"), a.get("statementTopic"),
                *(a.get("typeLabels") or []), *(a.get("referencesFrameworks") or []),
            ) if p
        )
    text = " ".join(parts)
    location = " ".join(str(v) for v in (
        doc.get("documentDate"), sn.get("pageReference"), sn.get("pdfPage"),
    ) if v)
    return _SupportProfile(
        actor_iris=frozenset(a.iri for a in rec.actors),
        terms=_content_terms(f"{text} {location}"),
        quote_terms=_content_terms(sn.get("exactText") or ""),
        haystack=_normalise(f"{text} {location}"),
        quote=_normalise(sn.get("exactText") or ""),
    )


@dataclass(frozen=True)
class _Claim:
    actor_iris: frozenset[str]
    terms: frozenset[str]
    numbers: tuple[str, ...]

    @property
    def checkable(self) -> bool:
        return bool(self.actor_iris or self.terms or self.numbers)


def _plain_claim(text: str) -> str:
    cleaned = _CITATION_RUN.sub(" ", text or "")
    cleaned = re.sub(r"^\s*(?:[-*•]|\d+\.)\s+", "", cleaned)
    cleaned = re.sub(r"[*_`]+", "", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _claim_from_text(text: str, index: _KnowledgeIndex) -> _Claim:
    """Split a sentence into the actors it names, its content words and its numbers."""
    plain = _plain_claim(text)
    actors = _detect_actors(plain, index)
    remainder = _normalise(plain)
    # Names are checked separately, so their words and numbers ("NIST AI RMF 1.0") are set aside.
    names = {alias for actor in actors for alias in actor.aliases}
    names |= {g for g in _ACTOR_GROUP_ALIASES if _contains_phrase(remainder, g)}
    for name in sorted(names, key=len, reverse=True):
        if len(name) > 1:  # keep "RG 271.54" whole rather than leaving ".54" behind
            remainder = re.sub(r"(?<![a-z0-9])" + re.escape(name) + r"(?![a-z0-9]|\.\d)", " ", remainder)
    return _Claim(
        actor_iris=frozenset(a.iri for a in actors),
        terms=_content_terms(remainder),
        numbers=tuple(dict.fromkeys(_NUMBER.findall(remainder))),
    )


def _names_actor(claim: _Claim, profile: _SupportProfile, index: _KnowledgeIndex) -> bool:
    """A passage fits the actors a sentence names if it belongs to one of them or quotes one."""
    if not claim.actor_iris or claim.actor_iris & profile.actor_iris:
        return True
    for iri in claim.actor_iris:
        actor = index.actors.get(iri)
        if actor and any(len(alias) > 2 and _contains_phrase(profile.quote, alias) for alias in actor.aliases):
            return True
    return False


def _term_found(term: str, passage_terms: frozenset[str]) -> bool:
    """Exact stem match, or a shared word root such as "contest" and "contestability"."""
    if term in passage_terms:
        return True
    if len(term) < 5:
        return False
    for other in passage_terms:
        if len(other) < 5:
            continue
        shorter, longer = (term, other) if len(term) <= len(other) else (other, term)
        if longer.startswith(shorter) or (len(shorter) >= 7 and longer[:7] == shorter[:7]):
            return True
    return False


def _has_numbers(claim: _Claim, profiles: list[_SupportProfile]) -> bool:
    for number in claim.numbers:
        pattern = r"(?<![\d.])" + re.escape(number) + r"(?!\d|\.\d)"
        if not any(re.search(pattern, p.haystack) for p in profiles):
            return False
    return True


def _wording_support(
    claim: _Claim, profile: _SupportProfile, index: _KnowledgeIndex, *, quote_only: bool = False,
) -> tuple[float, int]:
    """Return the weighted share of the claim's words found in the passage, and the raw count."""
    if not claim.terms:
        return 1.0, 0
    passage_terms = profile.quote_terms if quote_only else profile.terms
    weight = lambda term: index.support_weights.get(term, index.unseen_term_weight)
    total = sum(weight(t) for t in claim.terms)
    found = [t for t in claim.terms if _term_found(t, passage_terms)]
    return sum(weight(t) for t in found) / total, len(found)


def _supports(claim: _Claim, profile: _SupportProfile, index: _KnowledgeIndex, threshold: float) -> tuple[bool, float]:
    if not _names_actor(claim, profile, index):
        return False, 0.0
    share, found = _wording_support(claim, profile, index)
    return share >= threshold and found >= min(2, len(claim.terms)), share


def _best_support(
    claim: _Claim, profiles: dict[int, _SupportProfile], index: _KnowledgeIndex,
) -> int | None:
    """Find the single retrieved passage that best supports a claim on its own.

    A passage that belongs to an organisation the claim names beats one that only quotes it.
    Ties go to the passage whose verbatim wording matches the claim best.
    """
    best: tuple[bool, float, float, int] | None = None
    for num, profile in profiles.items():
        ok, share = _supports(claim, profile, index, _SUPPORT_THRESHOLD)
        if not ok or not _has_numbers(claim, [profile]):
            continue
        quote_share = _wording_support(claim, profile, index, quote_only=True)[0]
        rank = (bool(claim.actor_iris & profile.actor_iris), round(share, 2), quote_share, -num)
        if best is None or rank > best:
            best = rank
    return -best[3] if best else None


@dataclass
class CitationCheck:
    """Outcome of checking a local LLM answer's citations against their sentences."""
    checked: int = 0
    supported: int = 0
    moved: int = 0
    removed: int = 0      # every citation number dropped, for any reason
    trimmed: int = 0      # dropped from a statement that still has support (or nothing to check)
    unverified: int = 0   # statements left with no supporting passage, marked [?]
    uncited_answer: bool = False
    sources_added: int = 0

    def notice(self) -> str | None:
        if self.uncited_answer:
            if self.sources_added:
                return (
                    "The local model did not cite any passages. The sources listed at the end are the "
                    "retrieved passages that support its statements."
                )
            return (
                "The local model did not cite any passages, and none of its statements could be "
                "matched to a retrieved passage."
            )
        one = lambda n, singular, plural: singular if n == 1 else plural
        parts: list[str] = []
        if self.moved:
            parts.append(
                f"{_count(self.moved, 'citation')} pointed to a passage that does not support "
                f"{one(self.moved, 'its', 'their')} statement, so "
                f"{one(self.moved, 'it now points', 'they now point')} to one that does."
            )
        if self.trimmed:
            parts.append(
                f"{_count(self.trimmed, 'citation')} {one(self.trimmed, 'was', 'were')} removed because "
                f"{one(self.trimmed, 'its passage does', 'their passages do')} not support the statement."
            )
        if self.unverified:
            parts.append(
                f"{_count(self.unverified, 'statement')} {one(self.unverified, 'is', 'are')} marked as "
                f"unverified because no retrieved passage supports {one(self.unverified, 'it', 'them')}."
            )
        return " ".join(parts) or None

    def as_dict(self) -> dict[str, Any]:
        return {
            "checked": self.checked,
            "supported": self.supported,
            "moved": self.moved,
            "removed": self.removed,
            "unverified": self.unverified,
            "sourcesAdded": self.sources_added,
            "notice": self.notice(),
        }


def _is_abbreviation(line: str, dot: int) -> bool:
    word = re.search(r"([A-Za-z][A-Za-z.]*)$", line[:dot])
    if not word:
        return False
    w = word.group(1)
    return w.lower().rstrip(".") in _ABBREVIATIONS or (len(w) == 1 and w.isupper())


def _sentence_spans(line: str) -> list[tuple[int, int]]:
    """Split a line into sentences, keeping a citation that follows a full stop with its sentence."""
    spans: list[tuple[int, int]] = []
    start = pos = 0
    n = len(line)
    while (m := _SENTENCE_END.search(line, pos)) is not None:
        end = m.end()
        while True:  # absorb "[1]" in "…allowed. [1] Next…"
            gap = end
            while gap < n and line[gap] in " \t":
                gap += 1
            run = _CITATION_RUN.match(line, gap)
            if not run:
                break
            end = run.end()
        nxt = end
        while nxt < n and line[nxt].isspace():
            nxt += 1
        # A bracketed source note after a full stop, "… risk. (NAB 2024 Annual Report) [5]",
        # still belongs to the sentence before it.
        starts_new = nxt >= n or line[nxt].isupper() or line[nxt].isdigit() or line[nxt] in "\"“'*_"
        if starts_new and not _is_abbreviation(line, m.start()):
            spans.append((start, end))
            start = pos = nxt
            if nxt >= n:
                break
        else:
            pos = m.end()
    if start < n and line[start:].strip():
        spans.append((start, n))
    return spans


def _check_group(
    numbers: list[int],
    claim: _Claim,
    profiles: dict[int, _SupportProfile],
    index: _KnowledgeIndex,
    report: CitationCheck,
) -> str:
    """Return the replacement text for one citation group such as "[1, 2]"."""
    nums = list(dict.fromkeys(numbers))
    report.checked += len(nums)
    in_range = [n for n in nums if n in profiles]
    if not claim.checkable:
        # Nothing to contradict (for example "See [2]."), so only range is checked.
        report.supported += len(in_range)
        report.removed += len(nums) - len(in_range)
        report.trimmed += len(nums) - len(in_range)
        return "[" + ", ".join(map(str, in_range)) + "]" if in_range else ""

    threshold = _SUPPORT_THRESHOLD if len(in_range) <= 1 else _SUPPORT_THRESHOLD_SHARED
    kept = [n for n in in_range if _supports(claim, profiles[n], index, threshold)[0]]
    if kept and not _has_numbers(claim, [profiles[n] for n in kept]):
        kept = []
    if kept:
        report.supported += len(kept)
        report.removed += len(nums) - len(kept)
        report.trimmed += len(nums) - len(kept)
        return "[" + ", ".join(map(str, kept)) + "]"

    replacement = _best_support(claim, profiles, index)
    if replacement is not None:
        report.moved += 1
        report.removed += len(nums) - 1
        report.trimmed += len(nums) - 1
        return f"[{replacement}]"
    report.removed += len(nums)
    report.unverified += 1
    return UNVERIFIED_MARK


def _check_line(
    line: str,
    profiles: dict[int, _SupportProfile],
    index: _KnowledgeIndex,
    report: CitationCheck,
) -> str:
    runs = list(_CITATION_RUN.finditer(line))
    if not runs:
        return line
    replacements: dict[int, str] = {}
    for start, end in _sentence_spans(line):
        sentence_runs = [r for r in runs if start <= r.start() < end]
        if not sentence_runs:
            continue
        whole = _claim_from_text(line[start:end], index)
        for i, run in enumerate(sentence_runs):
            if len(sentence_runs) == 1:
                claim = whole
            else:
                # With several citations in one sentence, each covers the words just before it.
                seg_start = sentence_runs[i - 1].end() if i else start
                segment = line[seg_start:run.start()]
                if i == len(sentence_runs) - 1:
                    segment += " " + line[run.end():end]
                claim = _claim_from_text(segment, index)
                if not (claim.terms or claim.actor_iris):
                    claim = whole
            numbers = [int(n) for n in re.findall(r"\d+", run.group(0))]
            replacements[run.start()] = _check_group(numbers, claim, profiles, index, report)
    for run in runs:
        if run.start() not in replacements:  # never let a citation skip the check
            numbers = [int(n) for n in re.findall(r"\d+", run.group(0))]
            claim = _claim_from_text(line, index)
            replacements[run.start()] = _check_group(numbers, claim, profiles, index, report)

    out: list[str] = []
    cursor = 0
    for run in runs:
        new = replacements.get(run.start(), run.group(0))
        before = line[cursor:run.start()]
        after = line[run.end():run.end() + 1]
        if not new:
            if after.isalnum():
                new = " "
            else:
                before = before.rstrip(" \t")
        out.extend((before, new))
        cursor = run.end()
    out.append(line[cursor:])
    return "".join(out)


def _check_citations(
    answer_text: str,
    profiles: dict[int, _SupportProfile],
    index: _KnowledgeIndex,
) -> tuple[str, set[int], CitationCheck]:
    """Keep only citations whose passage supports their sentence; report what changed."""
    report = CitationCheck()
    lines = [_check_line(line, profiles, index, report) for line in answer_text.split("\n")]
    text = re.sub(r"[ \t]{2,}", " ", "\n".join(lines)).strip()

    if not report.checked and profiles:
        # The model cited nothing: list only passages that support at least one of its statements.
        report.uncited_answer = True
        found: list[int] = []
        for line in text.split("\n"):
            for start, end in _sentence_spans(line):
                claim = _claim_from_text(line[start:end], index)
                if len(claim.terms) < 2:
                    continue
                best = _best_support(claim, profiles, index)
                if best is not None and best not in found:
                    found.append(best)
        if found:
            report.sources_added = len(found)
            text = f"{text}\n\nSources: " + " ".join(f"[{n}]" for n in found)

    cited = {int(n) for run in _CITATION_RUN.finditer(text) for n in re.findall(r"\d+", run.group(0))}
    return text, cited, report


# ---------------------------------------------------------------------------
# Public API entrypoints called by explorer/server.py
# ---------------------------------------------------------------------------

def chat_status(
    service: GraphService,
    ollama_url: str | None = None,
    ollama_probe: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return available $0 AI engines, local Ollama discovery, and live graph coverage."""
    index = _get_index(service)
    ollama = ollama_probe if ollama_probe is not None else probe_ollama(ollama_url)
    env_local_url = os.environ.get("AFG_LLM_URL", "").strip()
    env_local_model = os.environ.get("AFG_LLM_MODEL", "").strip()

    engines = [
        {
            "id": "builtin",
            "label": "Built-in Graph QA",
            "description": "Local offline knowledge-graph engine. Zero setup, deterministic, $0.",
            "available": True,
            "cost": "$0 · offline",
            "models": [],
        },
        {
            "id": "ollama",
            "label": "Ollama (Local LLM)",
            "description": "Free open-weight models running locally on your machine via Ollama.",
            "available": bool(ollama["available"] and ollama["models"]),
            "reachable": bool(ollama["available"]),
            "url": ollama["url"],
            "models": ollama["models"],
            "cost": "$0 · local",
        },
        {
            "id": "local",
            "label": "Local OpenAI-compatible",
            "description": "LM Studio, llama.cpp server, or another localhost OpenAI-compatible server.",
            "available": bool(env_local_url and env_local_model),
            "url": env_local_url or "http://127.0.0.1:1234/v1",
            "defaultModel": env_local_model,
            "cost": "$0 · local",
        },
    ]

    default_engine = "ollama" if (ollama["available"] and ollama["models"]) else "builtin"
    default_model = ollama["models"][0] if default_engine == "ollama" else None

    return {
        "engines": engines,
        "defaultEngine": default_engine,
        "defaultModel": default_model,
        "coverage": {
            "firms": sum(1 for a in index.actors.values() if a.kind == "firm"),
            "frameworks": sum(1 for a in index.actors.values() if a.kind == "regulator"),
            "documents": len(views.documents(service)),
            "snippets": len(index.records),
        },
        "suggestions": list(STARTER_SUGGESTIONS),
    }


def retrieve_passages(service: GraphService, question: str, limit: int) -> list[str]:
    """Use Chat's first-turn retriever without its graph-specific synthesis."""
    index = _get_index(service)
    analysis = _analyze_query(question, [], index)
    return [rec.iri for rec in _retrieve_evidence(analysis, index, limit=limit)]


def prepare_retrieval(service: GraphService, payload: dict[str, Any]) -> dict[str, Any]:
    """Run all RDFLib graph indexing, retrieval, and SPARQL execution under the graph lock."""
    if not isinstance(payload, dict):
        raise ValueError("Expected a JSON object.")
    raw_message = payload.get("message")
    if not isinstance(raw_message, str) or not raw_message.strip():
        raise ValueError("Enter a question to ask the knowledge graph.")
    if len(raw_message) > MAX_MESSAGE_CHARS:
        raise ValueError(f"Questions must be at most {MAX_MESSAGE_CHARS} characters.")
    question = raw_message.strip()

    raw_history = payload.get("history") or []
    if not isinstance(raw_history, list):
        raise ValueError("Conversation history must be a list.")
    history: list[dict[str, str]] = []
    for item in raw_history[-MAX_HISTORY_TURNS:]:
        if isinstance(item, dict) and item.get("role") in ("user", "assistant") and isinstance(item.get("content"), str):
            history.append({"role": item["role"], "content": item["content"][:MAX_MESSAGE_CHARS]})

    engine = str(payload.get("engine") or "builtin").strip().lower()
    if engine not in ("builtin", "ollama", "local"):
        raise ValueError("Choose a supported local engine: builtin, ollama, or local.")

    model = str(payload.get("model") or "").strip()
    local_url = str(payload.get("localUrl") or "").strip()
    if engine == "ollama":
        resolved_url = _validate_local_url(
            local_url or os.environ.get("AFG_OLLAMA_URL") or DEFAULT_OLLAMA_URL,
            allow_remote_env=bool(not local_url and os.environ.get("AFG_ALLOW_REMOTE_LLM")),
        )
    elif engine == "local":
        resolved_url = _validate_local_url(
            local_url or os.environ.get("AFG_LLM_URL") or "http://127.0.0.1:1234/v1",
            allow_remote_env=bool(not local_url and os.environ.get("AFG_ALLOW_REMOTE_LLM")),
        )
        model = model or os.environ.get("AFG_LLM_MODEL", "").strip()
    else:
        resolved_url = ""

    index = _get_index(service)
    analysis = _analyze_query(question, history, index)
    records = _retrieve_evidence(analysis, index, limit=MAX_CITATIONS)
    question_id, sparql, sparql_rows = _sparql_for_analysis(analysis, index, records)

    # Pre-compute built-in answer and LLM prompt payload while holding the graph snapshot.
    builtin_answer, follow_ups = _synthesize_builtin(analysis, records, index)
    llm_messages = _build_llm_messages(analysis, records, history, index) if engine != "builtin" else None
    citations = [_citation_payload(i, rec, cited=True) for i, rec in enumerate(records, 1)]

    return {
        "engine": engine,
        "model": model,
        "url": resolved_url,
        "analysis": analysis,
        "index": index,
        "records": records,
        "support_profiles": {i: index.support_profiles[rec.iri] for i, rec in enumerate(records, 1)},
        "citations": citations,
        "builtin_answer": builtin_answer,
        "follow_ups": follow_ups,
        "llm_messages": llm_messages,
        "trace": {
            "intent": analysis.intents[0][0].id if analysis.intents else None,
            "intentLabel": analysis.intents[0][0].label if analysis.intents else (
                "Knowledge graph lookup" if records else "No matched evidence"
            ),
            "actors": [
                {"iri": a.iri, "label": a.label, "kind": a.kind, "jurisdiction": a.jurisdiction}
                for a in analysis.actors
            ],
            "jurisdictions": analysis.jurisdictions,
            "inheritedContext": analysis.inherited_from_history,
            "questionId": question_id,
            "sparql": sparql,
            "sparqlRows": sparql_rows,
            "matchedSnippets": len(records),
            "totalSnippets": len(index.records),
        },
    }


def _mark_inline_citations(answer: str, citations: list[dict[str, Any]]) -> None:
    """Mark as cited only the passages the answer refers to with an inline [n]."""
    cited_in_text = {int(n) for n in re.findall(r"\[(\d+)\]", answer)}
    for c in citations:
        c["cited"] = c["index"] in cited_in_text


def complete_response(prepared: dict[str, Any], started_at: float) -> dict[str, Any]:
    """Finalize the answer outside the graph lock (running optional local LLM if requested)."""
    engine = prepared["engine"]
    model = prepared["model"]
    url = prepared["url"]
    citations = prepared["citations"]
    answer = prepared["builtin_answer"]
    fallback_notice: str | None = None
    citation_check: dict[str, Any] | None = None
    used_engine = "builtin"
    used_label = "Built-in Graph QA"
    used_model: str | None = None
    used_cost = "$0 · offline"

    if engine in ("ollama", "local") and prepared["llm_messages"]:
        try:
            chosen_model = model
            if engine == "ollama" and not chosen_model:
                probe = probe_ollama(url)
                if probe["models"]:
                    chosen_model = probe["models"][0]
                else:
                    raise RuntimeError("No Ollama models found locally. Run `ollama pull llama3.2` first.")
            if engine == "local" and not chosen_model:
                raise RuntimeError("Enter a local model name for your OpenAI-compatible server.")

            raw = (
                _call_ollama(url, chosen_model, prepared["llm_messages"])
                if engine == "ollama"
                else _call_local_openai(url, chosen_model, prepared["llm_messages"])
            )
            verified_text, cited_nums, check = _check_citations(
                raw, prepared["support_profiles"], prepared["index"],
            )
            for c in citations:
                c["cited"] = c["index"] in cited_nums
            answer = verified_text
            citation_check = check.as_dict()
            used_engine = engine
            used_label = "Ollama (Local LLM)" if engine == "ollama" else "Local LLM"
            used_model = chosen_model
            used_cost = "$0 · local"
        except Exception as exc:
            fallback_notice = f"Local LLM unavailable ({exc}); answered with Built-in Graph QA instead."
            _mark_inline_citations(answer, citations)
    else:
        _mark_inline_citations(answer, citations)

    trace = dict(prepared["trace"])
    trace["elapsedMs"] = round((time.perf_counter() - started_at) * 1000, 1)

    return {
        "answer": answer,
        "citations": citations,
        "engine": {
            "id": used_engine,
            "label": used_label,
            "model": used_model,
            "cost": used_cost,
            "fallbackNotice": fallback_notice,
        },
        "citationCheck": citation_check,
        "trace": trace,
        "followUps": prepared["follow_ups"],
    }


def answer_question(service: GraphService, payload: dict[str, Any]) -> dict[str, Any]:
    """Convenience entrypoint that executes both retrieval and response synthesis."""
    started = time.perf_counter()
    with service._lock:
        service.ensure_fresh()
        prepared = prepare_retrieval(service, payload)
    return complete_response(prepared, started)
