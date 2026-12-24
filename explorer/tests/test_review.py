"""Synthetic evidence only. No changes to the working corpus."""
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import review
from app.graph_service import GraphService, AFG


class ReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root / "ontology").mkdir()
        (self.root / "corpus").mkdir()
        self.file = self.root / "corpus/fixture.html"
        self.file.write_bytes(b"<p>Synthetic quote.</p>")
        (self.root / "ontology/airo.ttl").touch()
        self.ttl = self.root / "ontology/ai-finance-governance.ttl"
        self.original = f"""
        @prefix : <{AFG}> .
        @prefix dc: <http://purl.org/dc/terms/> .
        :doc :localPath "corpus/fixture.html" ; :sha256 "{hashlib.sha256(self.file.read_bytes()).hexdigest()}" .
        :excerpt a :EvidenceSnippet ; :exactText "Synthetic quote." ; :pageReference "Not paginated" ;
            :confidenceLevel "high - manually verified" ; :supportsAssertion :forward ; :extractedFrom :doc .
        :reverse :hasEvidence :excerpt .
        :other :observedInDocument :doc .
        """
        self.ttl.write_text(self.original)
        self.service = GraphService(self.root)

    def scan(self):
        return review.update(self.service, {"action": "scan"})

    def test_byte_changes_missing_source_and_retention(self):
        self.assertEqual(self.scan()["items"], [])
        self.file.write_bytes(b"<p>New version</p>")
        data = self.scan()
        item, = data["items"]
        self.assertEqual(item["change"], "changed")
        self.assertEqual(item["after"]["archiveStatus"], "digest mismatch")
        self.assertEqual(item["before"]["observedRecords"], [AFG + "other"])
        self.assertEqual(set(item["after"]["claims"]), {AFG + "forward", AFG + "reverse"})
        self.assertEqual(self.scan(), data)
        self.file.unlink()
        self.assertEqual(self.scan()["items"][0]["after"]["archiveStatus"], "missing")
        name = item["before"]["actualSha256"] + ".html"
        self.assertEqual(review.archived_path(self.root, name).read_bytes(), b"<p>Synthetic quote.</p>")
        for bad in ("../" + name, "a" * 64 + ".ttl", "history.json"):
            self.assertIsNone(review.archived_path(self.root, bad))

    def test_supersession_is_explicit_and_reversible_review_is_separate(self):
        self.scan()
        self.ttl.write_text(self.original + """
        :new :localPath "corpus/next.html" ; dc:replaces :doc .
        :next a :EvidenceSnippet ; :exactText "New" ; :extractedFrom :new .
        :excerpt dc:isReplacedBy :next .
        """)
        preserved = self.ttl.read_bytes()
        items = self.scan()["items"]
        self.assertCountEqual([row["change"] for row in items], ["added", "added", "superseded", "superseded"])
        item = next(i for i in items if i["iri"] == AFG + "excerpt")
        self.assertEqual(item["replacedBy"], [AFG + "next"])
        decision = dict(action="decide", id=item["id"], revision=0, reviewer="Synthetic", note="Fixture", state="accepted")
        review.update(self.service, decision)
        with self.assertRaises(ValueError):
            review.update(self.service, decision)
        review.update(self.service, dict(decision, revision=1, state="pending"))
        restored = review.queue(GraphService(self.root))
        row = next(i for i in restored["items"] if i["id"] == item["id"])
        self.assertEqual([event["state"] for event in row["history"]], ["accepted", "pending"])
        self.assertEqual(self.ttl.read_bytes(), preserved)

    def test_quote_edit_then_removal_preserves_prior_diff(self):
        self.scan()
        self.ttl.write_text(self.original.replace("Synthetic quote.", "Modified."))
        item, = self.scan()["items"]
        self.assertEqual(item["fields"], ["exactText"])
        self.assertEqual(item["before"]["exactText"], "Synthetic quote.")
        self.ttl.write_text("")
        items = self.scan()["items"]
        self.assertEqual([i["change"] for i in items], ["removed", "removed", "changed"])
        self.assertEqual(items[-1], item)

    def test_initial_warning_and_no_traversal(self):
        self.file.unlink()
        self.assertEqual(self.scan()["items"][0]["change"], "archive warning")
        self.ttl.write_text(self.original.replace("corpus/fixture.html", "../outside.html"))
        with self.assertRaises(ValueError):
            self.scan()
        self.assertEqual(len(review.queue(self.service)["scans"]), 1)
