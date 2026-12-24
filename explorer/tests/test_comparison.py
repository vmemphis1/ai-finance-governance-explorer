"""All references, evidence and ratings in this module are synthetic test fixtures."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import comparison as study


def fixture(root):
    for folder in ("ontology", "glossary", "corpus"):
        (root / folder).mkdir()
    (root / "ontology/airo.ttl").touch()
    (root / "glossary/terms_v1.csv").touch()
    (root / "corpus/source.html").write_text("<p>Synthetic approval for models before use.</p>")
    (root / "ontology/ai-finance-governance.ttl").write_text("""
    @prefix : <https://w3id.org/ai-finance-governance#> .
    :doc :localPath "corpus/source.html" .
    :snippet a :EvidenceSnippet ; :exactText "Synthetic approval for models before use." ;
        :pageReference "Not paginated" ; :extractedFrom :doc ; :supportsAssertion :secretGraphNode .
    :secretGraphNode a :AIDeploymentApproval .
    """)
    frozen = root / "frozen"
    study.freeze(frozen, {"q": "Which review or approval process before deployment? </script>"}, root)
    return frozen


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.frozen = fixture(self.root)
        self.output = self.root / "experiment"
        self.reference = study.read(self.frozen / "reference-template.json")
        self.reference.update(expert="synthetic", required={"q": ["Synthetic requirement"]})

    def test_replay_blinding_and_no_model_calls(self):
        (self.root / "corpus/source.html").write_text("Working copy changed.")
        with patch("urllib.request.urlopen", side_effect=AssertionError("no network")):
            study.run(self.frozen, self.output, "private-seed")
            study.run(self.frozen, self.root / "second", "private-seed")
        for path in (self.output / "blind").iterdir():
            self.assertEqual(path.read_bytes(), (self.root / "second/blind" / path.name).read_bytes())
            for forbidden in ("private-seed", "secretGraphNode", '"arm"', "bm25", '"graph"', '"checks"'):
                self.assertNotIn(forbidden, path.read_text())
        self.assertIn(r"\u003c/script>", (self.output / "blind/review.html").read_text())
        self.assertEqual(len(study.read(self.output / "blind/packet.json")["answers"]), 2)
        with self.assertRaises(ValueError):
            study.score(self.output, study.read(self.output / "blind/labels.json"))
        (self.frozen / "corpus/source.html").write_text("Different bytes")
        with self.assertRaisesRegex(ValueError, "Frozen file changed"):
            study.run(self.frozen, self.root / "invalid", "a")

    def test_scoring_and_bad_labels(self):
        study.run(self.frozen, self.output, "seed", reference=self.reference)
        labels = study.read(self.output / "blind/labels.json")
        labels["reviewer"] = "synthetic"
        for row in labels["ratings"].values():
            self.assertEqual(len(row["claims"]), 1)
            row.update(omitted=[1], notes="Synthetic rating for test")
            row["claims"][0].update(supportedBy=[], faithful=True)
        report = study.score(self.output, labels)
        self.assertEqual(set(report["paired"]["q"]), {"bm25", "graph"})
        for arm in report["pooled"].values():
            self.assertEqual(arm["materialOmissionRate"], 1)
            self.assertEqual(arm["quoteFidelity"], 1)
            self.assertEqual(arm["citationSupport"], 0)
            self.assertEqual(arm["unsupportedClaimRate"], 1)
            self.assertEqual(arm["automatedQuoteMatch"], 1)
        next(iter(labels["ratings"].values()))["claims"][0]["supportedBy"] = [2]
        with self.assertRaises(ValueError):
            study.score(self.output, labels)
        labels["ratings"].popitem()
        with self.assertRaises(ValueError):
            study.score(self.output, labels)

    def test_quote_fidelity_does_not_follow_from_citation_presence(self):
        row = {"file": "corpus/source.html", "text": "Synthetic approval for models before use."}
        claim = {"citations": [1], "quote": "Synthetic approval for models before use. Invented tail."}
        self.assertEqual(study.quote_check(claim, [row], self.frozen, {}), "miss")
        row["text"] = claim["quote"]
        self.assertEqual(study.quote_check(claim, [row], self.frozen, {}), "miss")
        counts = study.rate({"claims": [], "sources": []},
                            {"claims": [], "omitted": None, "notes": "Synthetic abstention"}, [], None)
        self.assertEqual(counts["abstentions"], 1)
        self.assertIsNone(study.metrics(counts)["materialOmissionRate"])
        self.assertIsNone(study.metrics(counts)["quoteFidelity"])

    def test_equal_model_settings_and_invalid_citations_remain_visible(self):
        response = {"message": {"content": json.dumps({"claims": [
            {"text": "Synthetic", "citations": [999], "quote": None}]})}}
        from io import BytesIO
        with patch("urllib.request.urlopen", side_effect=lambda *a, **k: BytesIO(json.dumps(response).encode())) as mock:
            study.run(self.frozen, self.output, "seed", model="synthetic")
        self.assertEqual(mock.call_count, 2)
        requests = [json.loads(call.args[0].data) for call in mock.call_args_list]
        self.assertEqual(requests[0], requests[1])
        self.assertEqual(requests[0]["model"], "synthetic")
        for row in study.read(self.output / "blind/packet.json")["answers"].values():
            self.assertEqual(row["claims"][0]["citations"], [999])
