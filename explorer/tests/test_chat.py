"""Regression tests for the zero-cost knowledge-graph AI chat engine, API, and formatter."""

import base64
from email.message import Message
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO
import json
from pathlib import Path
import re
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
        # The opening counts come from the graph, not from fixed wording.
        policies = chat._formal_policy_links(chat._get_index(self.service))
        firms = {p['firmLabel'] for p in policies}
        self.assertIn(f"**{len(policies)} formal policies** recorded for **{len(firms)} firms**", res['answer'])
        self.assertIn(f"**{len(actors)} firms**", res['answer'])
        self.assertNotIn('ten pages', res['answer'])

    def test_builtin_answers_pass_the_citation_support_check_unchanged(self):
        """Grounded built-in answers are the reference case: the check must not flag them."""
        index = chat._get_index(self.service)
        for question in chat.STARTER_SUGGESTIONS:
            with self.subTest(question=question):
                prepared = chat.prepare_retrieval(self.service, {'message': question})
                text, cited, report = chat._check_citations(
                    prepared['builtin_answer'], prepared['support_profiles'], index)
                self.assertGreater(report.checked, 0)
                self.assertEqual((report.moved, report.removed, report.unverified), (0, 0, 0), text)
                self.assertEqual(text, prepared['builtin_answer'].strip())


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
        # The coverage lists come from the graph, not from fixed wording.
        index = chat._get_index(self.service)
        firms = sorted(a.label for a in index.actors.values() if a.kind == 'firm')
        frameworks = sorted(a.label for a in index.actors.values() if a.kind == 'regulator')
        self.assertIn(f'**{len(firms)} financial institutions** ({chat._join_names(firms)})', unknown['answer'])
        self.assertIn(f'**{len(frameworks)} regulatory and standards frameworks** ({chat._join_names(frameworks)})', unknown['answer'])

        nothing = self.ask('What is the weather in Paris?')
        self.assertEqual(nothing['citations'], [])
        self.assertIn(f'**{len(firms)} covered financial institutions** ({chat._join_names(firms)})', nothing['answer'])

        apra = self.ask('Tell me about APRA CPG 234')
        self.assertEqual(apra['citations'], [])
        self.assertIn('APRA CPG 234', apra['answer'])
        self.assertIn('no extracted evidence snippets', apra['answer'].lower())


    def test_opening_lines_and_notes_are_built_from_the_graph(self):
        """Leads and notes describe what the graph records, so they follow changes to the corpus."""
        def supports(response, predicate):
            return [c for c in response['citations'] if any(predicate(s) for s in c['supports'])]

        risk = self.ask('What term does each firm use for model risk?')
        users = sorted({
            c['actors'][0]['label']
            for c in supports(risk, lambda s: (s.get('usesTerminology') or '').lower() == 'model risk')
        })
        self.assertGreaterEqual(len(users), 2)
        self.assertIn(
            f"the most common risk term is **“model risk”**. It is used by **{len(users)} firms** ({chat._join_names(users)})",
            risk['answer'])
        self.assertNotIn('Artificial Intelligence Risk”**', risk['answer'])

        definitions = self.ask('How do banks and regulators define an AI system?')
        self.assertIn(
            'The definitions of Commonwealth Bank of Australia and Westpac Banking Corporation closely follow '
            'the wording of the **EU AI Act** definition, but the graph records no citation of the EU AI Act',
            definitions['answer'])
        self.assertNotIn('OECD', definitions['answer'])

        explain = self.ask('Which regulatory frameworks explicitly require an AI explainability obligation?')
        self.assertIn('EU AI Act is recorded as enacted regulation.', explain['answer'])
        self.assertIn("Australia's AI Ethics Principles and NIST AI RMF 1.0 are recorded as voluntary.", explain['answer'])

        bodies = self.ask('Which governance bodies oversee AI risk at each firm?')
        names = list(dict.fromkeys(
            s['label'] for c in bodies['citations'] for s in c['supports'] if 'AIGovernanceBody' in s['classes']
        ))
        ai_named = [n for n in names if re.search(r'\bAI\b|artificial intelligence', n, re.I)]
        self.assertTrue(ai_named and len(ai_named) < len(names), names)
        self.assertIn(f'Of the {len(names)} recorded bodies, {len(ai_named)} have AI in their name.', bodies['answer'])
        self.assertNotIn('MRGC listing versus', bodies['answer'])

        third = self.ask('Which firms address third-party AI vendor governance, and what do regulators say?')
        self.assertIn("**Scope note:** NAB's statement governs data shared with third parties", third['answer'])
        self.assertNotIn('Weaker than the HSBC finding', third['answer'])

        policies = self.ask('Which firms have published a formal AI governance policy?')
        self.assertIn('No published page is recorded for *CBA Group Artificial Intelligence Policy*', policies['answer'])

        firms = sum(1 for a in chat._get_index(self.service).actors.values() if a.kind == 'firm')
        coverage = self.ask('Show coverage gaps across all seven financial institutions.')
        self.assertIn(f'**Coverage across all {firms} institutions**', coverage['answer'])


class CitationSupportCheckTests(unittest.TestCase):
    """Each citation must point to a passage that supports its sentence, not just exist."""

    @classmethod
    def setUpClass(cls):
        cls.service = GraphService()
        cls.index = chat._get_index(cls.service)
        names = (
            'JPMorganApproval2025Evidence',      # [1] JPMorgan: MRGR reviews models before use
            'HSBC2024AIModelReviewEvidence',     # [2] HSBC: risk teams review AI models
            'WestpacContestabilityEvidence',     # [3] Westpac: mechanisms to challenge AI outcomes
            'HSBCChallengeEvidence',             # [4] HSBC: forums for challenging AI
            'ASICComplaintTimeframeEvidence',    # [5] ASIC RG 271: 30 calendar days
        )
        cls.profiles = {n: cls.index.support_profiles[str(A[name])] for n, name in enumerate(names, 1)}

    def check(self, text):
        return chat._check_citations(text, self.profiles, self.index)

    def test_supported_citations_are_kept_as_written(self):
        text = (
            'JPMorgan reviews and approves new models before use, although exceptions may be granted [1]. '
            'Westpac says people should be able to challenge AI outcomes that significantly affect them [3] '
            'and HSBC provides forums for questioning the design or use of AI [4].'
        )
        out, cited, report = self.check(text)
        self.assertEqual(out, text)
        self.assertEqual(cited, {1, 3, 4})
        self.assertEqual((report.supported, report.moved, report.removed), (3, 0, 0))
        self.assertIsNone(report.notice())

    def test_citation_to_another_firms_passage_is_moved_to_the_supporting_one(self):
        out, cited, report = self.check('HSBC says AI models are reviewed by its risk teams [1].')
        self.assertEqual(out, 'HSBC says AI models are reviewed by its risk teams [2].')
        self.assertEqual(cited, {2})
        self.assertEqual(report.moved, 1)
        self.assertIn('now points to one that does', report.notice())

    def test_wrong_number_in_claim_is_not_supported(self):
        out, cited, report = self.check('Under ASIC RG 271, firms must respond to complaints within 45 calendar days [5].')
        self.assertTrue(out.endswith(f'{chat.UNVERIFIED_MARK}.'), out)
        self.assertEqual(cited, set())
        self.assertEqual((report.removed, report.unverified), (1, 1))
        self.assertIn('marked as unverified', report.notice())

        out, cited, _ = self.check('Under ASIC RG 271, firms must respond to complaints within 30 calendar days [2].')
        self.assertEqual(cited, {5}, out)

    def test_unrelated_and_out_of_range_citations_are_flagged(self):
        out, cited, report = self.check('Banks must publish quarterly carbon emission reports [3]. Fake cite [99].')
        self.assertEqual(out, f'Banks must publish quarterly carbon emission reports {chat.UNVERIFIED_MARK}. Fake cite {chat.UNVERIFIED_MARK}.')
        self.assertEqual(cited, set())
        self.assertEqual(report.unverified, 2)

    def test_only_the_unsupported_part_of_a_group_is_removed(self):
        out, cited, report = self.check('Westpac wants mechanisms to challenge AI outcomes [3, 5].')
        self.assertEqual(out, 'Westpac wants mechanisms to challenge AI outcomes [3].')
        self.assertEqual((report.supported, report.removed, report.unverified), (1, 1, 0))
        self.assertEqual(report.notice(), '1 citation was removed because its passage does not support the statement.')

    def test_uncited_answer_lists_only_supporting_sources(self):
        out, cited, report = self.check(
            'HSBC provides forums for challenging the design and use of AI. The weather in Sydney is sunny.')
        self.assertTrue(out.endswith('Sources: [4]'), out)
        self.assertEqual(cited, {4})
        self.assertTrue(report.uncited_answer)

        out, cited, report = self.check('The weather in Sydney is sunny. Cricket is popular in summer.')
        self.assertNotIn('Sources', out)
        self.assertEqual(cited, set())
        self.assertIn('none of its statements', report.notice())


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

    def start_mock_ollama(self, make_reply):
        """Serve a fake local Ollama whose reply is built from the evidence it is sent."""
        seen = {}

        class MockOllama(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send_json(self, payload):
                body = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == '/api/tags':
                    self.send_json({'models': [{'name': 'llama3.2:latest'}]})

            def do_POST(self):
                length = int(self.headers.get('Content-Length') or 0)
                seen['request'] = json.loads(self.rfile.read(length).decode())
                prompt = seen['request']['messages'][-1]['content']
                # Map each numbered evidence block to its actor, as a model would read it.
                actors = {int(n): label for n, label in re.findall(r'^\[(\d+)\] Actor: (.+?) \(', prompt, re.M)}
                self.send_json({'message': {'role': 'assistant', 'content': make_reply(actors)}})

        httpd = HTTPServer(('127.0.0.1', 0), MockOllama)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.shutdown)
        self.addCleanup(httpd.server_close)
        return f'http://127.0.0.1:{httpd.server_port}', seen

    def ask_ollama(self, url, message='Which firms describe a review or approval process before deploying an AI system?'):
        return chat.answer_question(self.service, {
            'message': message, 'engine': 'ollama', 'model': 'llama3.2:latest', 'localUrl': url,
        })

    def test_ollama_local_llm_verifies_citations_and_strips_hallucinated_indices(self):
        """Mocked local Ollama server receives grounded evidence and invalid [99] is flagged."""
        url, seen = self.start_mock_ollama(
            lambda actors: 'JPMorgan reviews models before use, with exceptions allowed [1]. Fake cite [99].')
        probe = chat.probe_ollama(url)
        self.assertTrue(probe['available'])
        self.assertEqual(probe['models'], ['llama3.2:latest'])

        res = self.ask_ollama(url)
        self.assertEqual(res['engine']['id'], 'ollama')
        self.assertEqual(res['engine']['model'], 'llama3.2:latest')
        self.assertIsNone(res['engine']['fallbackNotice'])
        self.assertIn('[1]', res['answer'])
        self.assertNotIn('[99]', res['answer'])
        self.assertIn(f'Fake cite {chat.UNVERIFIED_MARK}', res['answer'])
        self.assertTrue(res['citations'][0]['cited'])
        self.assertEqual(res['citationCheck']['unverified'], 1)
        self.assertTrue(res['citationCheck']['notice'])
        # Confirm the prompt sent to Ollama actually carried exact verbatim evidence quotes.
        user_prompt = seen['request']['messages'][-1]['content']
        self.assertIn('Exact verbatim quote:', user_prompt)

    def test_ollama_citations_to_the_wrong_passage_are_moved_or_flagged(self):
        """A citation in range but pointing at another firm's passage is not accepted."""
        numbers = {}

        def swapped_reply(actors):
            jpm = min(n for n, label in actors.items() if label.startswith('JPMorgan'))
            hsbc = min(n for n, label in actors.items() if label.startswith('HSBC'))
            numbers.update(jpm=jpm, hsbc=hsbc)
            return (
                f'HSBC says models using AI are reviewed by the relevant risk teams [{jpm}]. '
                f'JPMorgan MRGR reviews and approves new models before use [{hsbc}]. '
                f'Every bank publishes quarterly carbon emission reports [{jpm}].'
            )

        url, _ = self.start_mock_ollama(swapped_reply)
        res = self.ask_ollama(url)
        self.assertEqual(res['engine']['id'], 'ollama')
        by_index = {c['index']: c for c in res['citations']}
        sentences = res['answer'].split('. ')
        hsbc_cite = int(re.search(r'\[(\d+)\]', sentences[0]).group(1))
        jpm_cite = int(re.search(r'\[(\d+)\]', sentences[1]).group(1))
        self.assertEqual(by_index[hsbc_cite]['actors'][0]['label'], 'HSBC Holdings plc')
        self.assertTrue(by_index[jpm_cite]['actors'][0]['label'].startswith('JPMorgan'))
        self.assertIn(chat.UNVERIFIED_MARK, sentences[2])
        self.assertEqual(res['citationCheck']['moved'], 2)
        self.assertEqual(res['citationCheck']['unverified'], 1)
        cited = {c['index'] for c in res['citations'] if c['cited']}
        self.assertEqual(cited, {hsbc_cite, jpm_cite})

    def test_ollama_answer_without_citations_lists_only_supporting_sources(self):
        """A model that cites nothing gets a sources line built from checked passages only."""
        url, _ = self.start_mock_ollama(
            lambda actors: 'HSBC says models using AI are reviewed by the relevant risk teams and monitored by the business.')
        res = self.ask_ollama(url)
        self.assertRegex(res['answer'], r'Sources: \[\d+\]$')
        cited = [c for c in res['citations'] if c['cited']]
        self.assertEqual([c['actors'][0]['label'] for c in cited], ['HSBC Holdings plc'])
        self.assertTrue(res['citationCheck']['notice'])

    def test_framework_answer_follows_policy_framework_links_added_through_corpus(self):
        """CQ7's opening reflects the live graph after a policy that cites a framework is added."""
        question = "Which international AI governance frameworks are explicitly referenced in each firm's AI policy?"
        before = chat.answer_question(self.service, {'message': question})
        self.assertIn("No firm's **formal AI governance policy**", before['answer'])

        quote = 'This policy applies the NIST AI Risk Management Framework to every AI system we deploy.'
        saved = corpus.save_document(self.service, {
            'title': 'ANZ Group AI Policy 2026',
            'documentClass': str(A.FirmAIGovernanceDisclosure),
            'documentType': 'Policy',
            'documentDate': '2026',
            'owner': {'iri': str(A.ANZ)},
            'file': {'name': 'policy.html', 'content': base64.b64encode(f'<html><body><p>{quote}</p></body></html>'.encode()).decode()},
            'snippets': [{
                'exactText': quote,
                'pageReference': 'Not paginated',
                'sectionReference': 'Scope',
                'target': {
                    'classIri': str(A.AIGovernancePolicy),
                    'label': 'ANZ Group AI Policy',
                    'details': {str(A.policyURL): 'https://example.invalid/anz-ai-policy'},
                    'links': [
                        {'property': str(A.hasGovernancePolicy), 'direction': 'in', 'target': '@owner'},
                        {'property': str(A.referencesFramework), 'direction': 'out', 'target': str(A.NIST_AI_RMF)},
                    ],
                },
            }],
        })
        after = chat.answer_question(self.service, {'message': question})
        self.assertNotIn("No firm's", after['answer'])
        self.assertEqual(after['trace']['sparqlRows'], 1)
        self.assertIn('**1 of the 5 formal AI governance policies**', after['answer'])
        policy_line = next(line for line in after['answer'].splitlines() if 'ANZ Group AI Policy' in line)
        self.assertIn('**NIST AI RMF 1.0**', policy_line)
        new_citation = next(c for c in after['citations'] if c['iri'] == saved['snippets'][0])
        self.assertIn(f"[{new_citation['index']}]", policy_line)
        self.assertTrue(new_citation['cited'])
        self.assertIn('also reference external frameworks in other public disclosures', after['answer'])

        # The policy note on the formal policy question picks up the new published page too.
        policy_answer = chat.answer_question(self.service, {'message': 'Which firms have published a formal AI governance policy?'})
        note = next(line for line in policy_answer['answer'].splitlines() if line.startswith('**Epistemic note:**'))
        self.assertIn('*ANZ Group AI Policy*', note.split('No published page')[0])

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
        inline = {int(n) for n in re.findall(r'\[(\d+)\]', res['answer'])}
        self.assertEqual({c['index'] for c in res['citations'] if c['cited']}, inline)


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

const unverified = parseInline('Banks publish carbon reports [?]. HSBC reviews AI models [2].');
assert.deepEqual(unverified.map((t) => t.type), ['text', 'unverified', 'text', 'citation', 'text']);
assert.equal(unverified[3].index, 2);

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
