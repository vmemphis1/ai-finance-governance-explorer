"""Regression tests for the zero-cost knowledge-graph AI chat engine, API, and formatter."""

import base64
from email.message import Message
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from rdflib import Namespace

EXPLORER = Path(__file__).resolve().parents[1]
REPOSITORY = EXPLORER.parent
sys.path.insert(0, str(EXPLORER))

from app import chat, corpus
from app.graph_service import GraphService
import server

A = Namespace('https://w3id.org/ai-finance-governance#')


class ChatEngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """Load the real bundled knowledge graph once for read-only QA assertions."""
        cls.service = GraphService()

    def ask(self, message, history=None, **extra):
        payload = {'message': message, 'history': history or [], **extra}
        return chat.answer_question(self.service, payload)

    def assert_all_citations_openable(self, response):
        """Verify every returned citation points to an archived file and exact quote."""
        self.assertTrue(response['citations'], f"Expected citations for answer: {response['answer']}")
        for idx, cite in enumerate(response['citations'], 1):
            self.assertEqual(cite['index'], idx)
            self.assertTrue(cite['exactText'])
            self.assertIsNotNone(cite['document'])
            self.assertTrue(cite['document']['exists'], cite['document'])
            if cite['document']['format'] == 'pdf':
                self.assertIsInstance(cite['pdfPage'], int)
                self.assertGreaterEqual(cite['pdfPage'], 1)

    def test_cq05_approval_process_cites_jpmorgan_page_185_with_exceptions(self):
        """Approval-process question cites JPMorgan PDF page 185 and preserves exceptions."""
        res = self.ask('Which firms describe a review or approval process before deploying an AI system?')
        self.assert_all_citations_openable(res)
        self.assertEqual(res['trace']['questionId'], 'cq05-approval-process')
        jpm_2025 = [
            c for c in res['citations']
            if c['pdfPage'] == 185 and 'JPMorgan' in c['document']['label']
        ]
        self.assertTrue(jpm_2025, res['citations'])
        self.assertIn('exceptions may be granted', jpm_2025[0]['exactText'])
        self.assertIn('evidence gap', res['answer'].lower())
        self.assertIn('[1]', res['answer'])

    def test_cq04_ai_definitions_cites_all_four_recorded_sources(self):
        """AI definition question returns CBA, Westpac, NIST (p. 6), and EU AI Act (p. 46)."""
        res = self.ask('How do banks and regulators define an AI system?')
        self.assert_all_citations_openable(res)
        actors = {a['label'] for c in res['citations'] for a in c['actors']}
        self.assertTrue({
            'Commonwealth Bank of Australia',
            'Westpac Banking Corporation',
            'EU AI Act',
            'NIST AI RMF 1.0',
        } <= actors, actors)
        pages = {(a['label'], c['pdfPage']) for c in res['citations'] for a in c['actors']}
        self.assertIn(('EU AI Act', 46), pages)
        self.assertIn(('NIST AI RMF 1.0', 6), pages)

    def test_cq07_reports_policy_reference_gap_honestly_with_disclosure_citations(self):
        """CQ7 does not overclaim policy references and cites external disclosures separately."""
        res = self.ask("Which international AI governance frameworks are explicitly referenced in each firm's AI policy?")
        self.assert_all_citations_openable(res)
        self.assertIn('no firm', res['answer'].lower())
        self.assertEqual(res['trace']['sparqlRows'], 0)
        actors = {a['label'] for c in res['citations'] for a in c['actors']}
        self.assertTrue({'ANZ Banking Group', 'National Australia Bank'} <= actors, actors)

    def test_cq03_explainability_distinguishes_binding_from_voluntary(self):
        """Explainability query returns EU Art 13 (p. 59), NIST (p. 21), and AU Ethics Principles."""
        res = self.ask('Which regulatory frameworks explicitly require an AI explainability obligation?')
        self.assert_all_citations_openable(res)
        self.assertEqual(len(res['citations']), 3)
        self.assertIn('voluntary', res['answer'].lower())
        pages = {(a['label'], c['pdfPage']) for c in res['citations'] for a in c['actors']}
        self.assertIn(('EU AI Act', 59), pages)
        self.assertIn(('NIST AI RMF 1.0', 21), pages)

    def test_cq08_high_risk_compares_eu_and_jpmorgan_without_equating(self):
        """High-risk vs model tiering cites EU p. 53/127 and JPMorgan p. 185 without asserting equivalence."""
        res = self.ask("How does JPMorgan's model tiering compare with the EU AI Act's high-risk classification?")
        self.assert_all_citations_openable(res)
        pages = {(a['label'], c['pdfPage']) for c in res['citations'] for a in c['actors']}
        self.assertIn(('EU AI Act', 53), pages)
        self.assertIn(('JPMorgan Chase & Co.', 185), pages)
        self.assertIn('without asserting', res['answer'].lower())

    def test_contestability_and_mas_status_preserve_qualifiers(self):
        """Contestability and MAS status queries cite exact pages and preserve dates/status."""
        contest = self.ask('What do banks and regulators say about contestability and challenging AI decisions?')
        self.assert_all_citations_openable(contest)
        actors = {a['label'] for c in contest['citations'] for a in c['actors']}
        self.assertTrue({'Westpac Banking Corporation', 'HSBC Holdings plc', 'EU AI Act', 'ASIC RG 271'} <= actors, actors)

        mas = self.ask('What is the status of the MAS AIRM guidelines?')
        self.assert_all_citations_openable(mas)
        self.assertEqual(mas['citations'][0]['pdfPage'], 1)
        self.assertIn('20 March 2026', mas['answer'])

    def test_multi_topic_comparison_between_two_firms(self):
        """Comparing two firms on two topics returns both topics for both firms."""
        res = self.ask('Compare CBA and Westpac on privacy and fairness')
        self.assert_all_citations_openable(res)
        pairs = {(a['label'], c['sectionReference']) for c in res['citations'] for a in c['actors']}
        self.assertIn(('Commonwealth Bank of Australia', 'Fairness'), pairs)
        self.assertIn(('Commonwealth Bank of Australia', 'Privacy'), pairs)
        self.assertIn(('Westpac Banking Corporation', 'Fairness'), pairs)
        self.assertIn(('Westpac Banking Corporation', 'Privacy'), pairs)

    def test_multiturn_followup_inherits_prior_topic(self):
        """Follow-up naming another firm carries the topic from the preceding user turn."""
        first = self.ask('What does CBA say about fairness?')
        history = [
            {'role': 'user', 'content': 'What does CBA say about fairness?'},
            {'role': 'assistant', 'content': first['answer']},
        ]
        second = self.ask('What about Westpac?', history=history)
        self.assert_all_citations_openable(second)
        self.assertTrue(second['trace']['inheritedContext'])
        self.assertEqual(second['citations'][0]['actors'][0]['label'], 'Westpac Banking Corporation')
        self.assertIn('Fairness', {c['sectionReference'] for c in second['citations']})

    def test_unknown_institution_and_unextracted_framework_are_honest(self):
        """Out-of-scope banks return zero fabricated citations; APRA reports its graph record."""
        unknown = self.ask('What does Barclays say about AI governance?')
        self.assertEqual(unknown['citations'], [])
        self.assertIn('not represented', unknown['answer'].lower())

        apra = self.ask('Tell me about APRA CPG 234')
        self.assertEqual(apra['citations'], [])
        self.assertIn('APRA CPG 234', apra['answer'])
        self.assertIn('no extracted evidence snippets', apra['answer'].lower())


class ChatLocalLLMAndAPITests(unittest.TestCase):
    def setUp(self):
        """Set up an isolated temporary ontology copy for corpus-refresh and API tests."""
        self.temp = tempfile.TemporaryDirectory(prefix='explorer-chat-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        (self.root / 'ontology').mkdir()
        for name in ('ai-finance-governance.ttl', 'airo.ttl'):
            shutil.copyfile(REPOSITORY / 'ontology' / name, self.root / 'ontology' / name)
        self.service = GraphService(self.root)

    def request(self, method, path, payload=None, origin=None):
        """Invoke explorer.server.Handler directly without binding an external port."""
        body = json.dumps(payload).encode() if payload is not None else b''
        handler = object.__new__(server.Handler)
        handler.command, handler.path = method, path
        handler.request_version = 'HTTP/1.1'
        handler.requestline = f'{method} {path} HTTP/1.1'
        handler.close_connection = False
        handler.headers = Message()
        if payload is not None:
            handler.headers['Content-Type'] = 'application/json'
            handler.headers['Content-Length'] = str(len(body))
        handler.headers['Host'] = '127.0.0.1:8042'
        if origin:
            handler.headers['Origin'] = origin
        handler.rfile, handler.wfile = BytesIO(body), BytesIO()
        handler.log_message = lambda *args: None
        with patch.object(server, 'service', self.service, create=True):
            getattr(handler, 'do_' + method)()
        header, response = handler.wfile.getvalue().split(b'\r\n\r\n', 1)
        return int(header.splitlines()[0].split()[1]), json.loads(response)

    def test_newly_uploaded_corpus_snippet_is_immediately_citable_in_chat(self):
        """Chat re-indexes automatically after a Corpus upload and cites the new excerpt."""
        quote = 'Quantum risk telemetry is reviewed quarterly by the CBA Innovation Council.'
        saved = corpus.save_document(self.service, {
            'title': 'CBA 2026 Quantum AI Addendum',
            'documentClass': str(A.FirmAIGovernanceDisclosure),
            'documentType': 'Test addendum',
            'documentDate': '2026',
            'owner': {'iri': str(A.CommonwealthBank)},
            'file': {'name': 'addendum.html', 'content': base64.b64encode(f'<html><body><p>{quote}</p></body></html>'.encode()).decode()},
            'snippets': [{
                'exactText': quote,
                'pageReference': 'Not paginated',
                'sectionReference': 'Quantum telemetry',
                'target': {
                    'classIri': str(A.GovernanceStatement),
                    'label': 'CBA quarterly quantum risk telemetry review',
                    'details': {
                        str(A.statementTopic): 'Testing and monitoring',
                        str(A.statementStatus): 'Test source; review pending',
                    },
                    'links': [{'property': str(A.hasStatement), 'target': '@owner', 'direction': 'in'}],
                },
            }],
        })
        status, res = self.request('POST', '/api/chat', {'message': 'What does CBA say about quantum risk telemetry?'})
        self.assertEqual(status, 200, res)
        self.assertTrue(any(c['iri'] == saved['snippets'][0] for c in res['citations']), res['citations'])
        self.assertTrue(any(c['exactText'] == quote for c in res['citations']))

    def test_api_status_and_security_validation(self):
        """Chat endpoints enforce same-origin, valid payloads, and loopback-only LLM URLs."""
        status, info = self.request('GET', '/api/chat/status')
        self.assertEqual(status, 200)
        self.assertTrue(any(e['id'] == 'builtin' and e['available'] for e in info['engines']))
        self.assertGreater(info['coverage']['snippets'], 0)

        self.assertEqual(self.request('POST', '/api/chat', {'message': '   '})[0], 400)
        self.assertEqual(
            self.request('POST', '/api/chat', {'message': 'Hello'}, origin='https://evil.example')[0],
            400,
        )
        # Reject non-loopback client-supplied LLM URLs to prevent SSRF or paid API redirection.
        status, err = self.request('POST', '/api/chat', {
            'message': 'Which firms have approval processes?',
            'engine': 'ollama',
            'model': 'llama3.2',
            'localUrl': 'https://api.openai.com',
        })
        self.assertEqual(status, 400)
        self.assertIn('localhost', err['error'].lower())

    def test_ollama_local_llm_verifies_citations_and_strips_hallucinated_indices(self):
        """Mocked local Ollama server receives grounded evidence and invalid [99] is stripped."""
        seen = {}

        class MockOllama(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path == '/api/tags':
                    body = json.dumps({'models': [{'name': 'llama3.2:latest'}]}).encode()
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers.get('Content-Length') or 0)
                seen['request'] = json.loads(self.rfile.read(length).decode())
                reply = 'JPMorgan reviews models before use, with exceptions allowed [1]. Fake cite [99].'
                body = json.dumps({'message': {'role': 'assistant', 'content': reply}}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        httpd = HTTPServer(('127.0.0.1', 0), MockOllama)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.shutdown)
        self.addCleanup(httpd.server_close)

        url = f'http://127.0.0.1:{httpd.server_port}'
        probe = chat.probe_ollama(url)
        self.assertTrue(probe['available'])
        self.assertEqual(probe['models'], ['llama3.2:latest'])

        res = chat.answer_question(self.service, {
            'message': 'Which firms describe a review or approval process before deploying an AI system?',
            'engine': 'ollama',
            'model': 'llama3.2:latest',
            'localUrl': url,
        })
        self.assertEqual(res['engine']['id'], 'ollama')
        self.assertEqual(res['engine']['model'], 'llama3.2:latest')
        self.assertIsNone(res['engine']['fallbackNotice'])
        self.assertIn('[1]', res['answer'])
        self.assertNotIn('[99]', res['answer'])
        self.assertTrue(res['citations'][0]['cited'])
        # Confirm the prompt sent to Ollama actually carried exact verbatim evidence quotes.
        user_prompt = seen['request']['messages'][-1]['content']
        self.assertIn('Exact verbatim quote:', user_prompt)

    def test_unreachable_local_llm_falls_back_gracefully_to_builtin(self):
        """If Ollama is not running, the chat falls back cleanly to Built-in Graph QA."""
        res = chat.answer_question(self.service, {
            'message': 'Which firms describe a review or approval process before deploying an AI system?',
            'engine': 'ollama',
            'model': 'llama3.2',
            'localUrl': 'http://127.0.0.1:1',
        })
        self.assertEqual(res['engine']['id'], 'builtin')
        self.assertIsNotNone(res['engine']['fallbackNotice'])
        self.assertTrue(res['citations'])


class ChatFormatJSTests(unittest.TestCase):
    def test_markdown_and_citation_parser_in_node(self):
        """Exercise the actual browser chat-format.js module via Node.js."""
        script = """
import assert from 'node:assert/strict';
import {
  parseInline,
  parseAnswerBlocks,
  formatCitationBadge,
  openPageLabel,
} from './explorer/static/js/chat-format.js';

const tokens = parseInline('**JPMorgan** allows exceptions [1, 2] and `MRGR` <script>alert(1)</script>.');
assert.deepEqual(tokens.map((t) => t.type), ['strong', 'text', 'citation', 'citation', 'text', 'code', 'text']);
assert.equal(tokens[2].index, 1);
assert.equal(tokens[3].index, 2);
assert.ok(tokens[6].value.includes('<script>'));

const blocks = parseAnswerBlocks('## Findings\\n\\nIntro text [1].\\n\\n- First bullet [2]\\n- Second bullet');
assert.deepEqual(blocks.map((b) => b.type), ['heading', 'paragraph', 'list']);
assert.equal(blocks[2].items.length, 2);

assert.equal(formatCitationBadge({ index: 1, pdfPage: 185, pageReference: 'PDF page 185' }), '1 · p. 185');
assert.equal(formatCitationBadge({ index: 2, pdfPage: null, pageReference: 'Form 10-K page 98' }), '2 · p. 98');
assert.equal(formatCitationBadge({ index: 3, pdfPage: null, pageReference: 'Not paginated', sectionReference: 'Contestability' }), '3 · §Contestability');

assert.equal(openPageLabel({ index: 1, pdfPage: 185, pageReference: 'PDF page 185' }), 'Open highlighted page 185');
assert.equal(openPageLabel({ index: 2, pdfPage: null, pageReference: 'Form 10-K page 98' }), 'Open highlighted Form 10-K page 98');
assert.equal(openPageLabel({ index: 3, pdfPage: null, pageReference: 'Not paginated' }), 'Open highlighted passage');
"""
        result = subprocess.run(
            ['node', '--input-type=module', '-e', script],
            cwd=REPOSITORY,
            capture_output=True,
            text=True,
        )
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
