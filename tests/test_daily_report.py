import io
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from email.message import Message
from urllib.error import HTTPError
from unittest.mock import patch

import httpx
from scripts import fetch_papers as fetch
from scripts import generate_report as report


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
EMPTY = b'{"esearchresult":{"count":"0","idlist":[]}}'
ONE = b'{"esearchresult":{"count":"1","idlist":["123"]}}'
XML = b"<PubmedArticleSet><PubmedArticle><MedlineCitation><PMID>123</PMID><Article><ArticleTitle>Study</ArticleTitle></Article></MedlineCitation></PubmedArticle></PubmedArticleSet>"


def http_error(code, retry_after=None):
    headers = Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return HTTPError("https://example.test", code, "error", headers, io.BytesIO())


class FetchTests(unittest.TestCase):
    def setUp(self):
        self.sleep = self.enterContext(patch("time.sleep"))
        self.enterContext(patch.dict(os.environ, {"NCBI_API_KEY": ""}))

    def test_http_429_retries_and_honors_retry_after(self):
        with patch.object(fetch, "urlopen", side_effect=[http_error(429, "4"), io.BytesIO(ONE)]) as request:
            self.assertEqual(fetch.search_papers("example"), ["123"])
        self.assertEqual(request.call_count, 2)
        self.sleep.assert_any_call(4)
        self.sleep.assert_any_call(fetch.REQUEST_INTERVAL)

    def test_retry_wait_above_budget_aborts_without_retry(self):
        with patch.object(fetch, "urlopen", side_effect=http_error(429, "120")) as request:
            with self.assertRaisesRegex(fetch.PubMedError, "retry budget"):
                fetch.search_papers("example")
        self.assertEqual(request.call_count, 1)

    def test_invalid_search_payload_is_not_empty_success(self):
        with patch.object(fetch, "urlopen", return_value=io.BytesIO(b'{"error":"busy"}')):
            with self.assertRaisesRegex(fetch.PubMedError, "invalid"):
                fetch.search_papers("example")

    def test_partial_or_malformed_xml_fails(self):
        for payload in (b"<broken", XML, b"<PubmedArticleSet/>"):
            with self.subTest(payload=payload), patch.object(fetch, "urlopen", return_value=io.BytesIO(payload)):
                with self.assertRaises(fetch.PubMedError):
                    fetch.fetch_details(["123", "456"])

    def run_fetch(self, responses, *, success, count=None):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "papers.json"
            history = Path(tmp) / "published.json"
            original = '[{"date":"2000-01-01","pmids":["999"]}]'
            history.write_text(original)
            argv = ["fetch_papers.py", "--json", "--output", str(output), "--pmid-file", str(history)]
            with patch.object(sys, "argv", argv), patch("urllib.request.urlopen", side_effect=responses) as request:
                # Execute the script's real __main__ path to verify its exit status.
                if success:
                    runpy.run_path(str(SCRIPTS / argv[0]), run_name="__main__")
                else:
                    with self.assertRaises(SystemExit) as error:
                        runpy.run_path(str(SCRIPTS / argv[0]), run_name="__main__")
                    self.assertIn("HTTP 429", str(error.exception))
            if success:
                self.assertEqual(json.loads(output.read_text())["count"], count)
            else:
                self.assertFalse(output.exists())
            if count:
                self.assertEqual(json.loads(history.read_text())[-1]["pmids"], ["123"])
            else:
                self.assertEqual(history.read_text(), original)
            return request.call_count

    def test_detail_429_does_not_write_output_or_history(self):
        extras = [io.BytesIO(EMPTY) for _ in fetch.EXTRA_SEARCH_TEMPLATES]
        failures = [http_error(429) for _ in range(fetch.MAX_ATTEMPTS)]
        self.assertEqual(self.run_fetch([io.BytesIO(ONE), *extras, *failures], success=False),
                         1 + len(extras) + fetch.MAX_ATTEMPTS)

    def test_failed_extra_search_does_not_publish_partial_data(self):
        failures = [http_error(429) for _ in range(fetch.MAX_ATTEMPTS)]
        self.assertEqual(self.run_fetch([io.BytesIO(ONE), *failures], success=False),
                         1 + fetch.MAX_ATTEMPTS)

    def test_genuine_empty_search_creates_explicit_zero_result(self):
        self.run_fetch([io.BytesIO(EMPTY) for _ in range(1 + len(fetch.EXTRA_SEARCH_TEMPLATES))],
                       success=True, count=0)

    def test_complete_fetch_writes_papers_and_dedup_history(self):
        extras = [io.BytesIO(EMPTY) for _ in fetch.EXTRA_SEARCH_TEMPLATES]
        self.run_fetch([io.BytesIO(ONE), *extras, io.BytesIO(XML)], success=True, count=1)


class ReportTests(unittest.TestCase):
    def run_report(self, papers, responses=(), expected_error=None):
        with tempfile.TemporaryDirectory() as tmp:
            source, output = Path(tmp) / "papers.json", Path(tmp) / "report.html"
            source.write_text(json.dumps(papers))
            argv = ["generate_report.py", "--input", str(source), "--output", str(output), "--api-key", "test"]
            payloads = []

            def post(url, **kwargs):
                payloads.append(kwargs["json"].copy())
                return next(responses)

            responses = iter(responses)
            with patch.object(sys, "argv", argv), patch.object(report.httpx, "post", side_effect=post):
                if expected_error:
                    with self.assertRaises(SystemExit):
                        report.main()
                    self.assertFalse(output.exists())
                    return "", payloads
                report.main()
            return output.read_text(), payloads

    def test_410_switches_to_fallback_and_credits_it(self):
        request = httpx.Request("POST", "https://example.test")
        ok = httpx.Response(200, json={"choices":[{"message":{"content":'{"market_summary":"report"}'}}]}, request=request)
        retired = httpx.Response(410, request=request)
        html, payloads = self.run_report({"count": 1, "papers": [{"pmid": "123"}]}, [retired, ok])
        self.assertEqual([p["model"] for p in payloads], [report.MODEL_NAME, report.FALLBACK_MODELS[0]])
        self.assertNotIn("chat_template_kwargs", payloads[1])
        self.assertIn(f"分析模型：{report.FALLBACK_MODELS[0]}", html)

    def test_both_models_fail_without_writing_html(self):
        request = httpx.Request("POST", "https://example.test")
        retired = httpx.Response(410, request=request)
        _, calls = self.run_report({"count": 1, "papers": [{"pmid": "123"}]},
                                   [retired, retired], expected_error=True)
        self.assertEqual(len(calls), 2)

    def test_incomplete_input_is_rejected(self):
        _, calls = self.run_report({"count": 1, "papers": []}, expected_error=True)
        self.assertFalse(calls)

    def test_verified_zero_is_rendered_without_model_call(self):
        html, calls = self.run_report({"date": "2026-12-09", "count": 0, "papers": []})
        self.assertIn("暫無新的成癮醫學文獻", html)
        self.assertFalse(calls)


if __name__ == "__main__":
    unittest.main()
