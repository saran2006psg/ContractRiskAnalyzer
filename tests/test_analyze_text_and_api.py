import importlib.util
import sys
import unittest
from pathlib import Path
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parent.parent / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from retrieval_pipeline.main import analyze_contract_text

HAS_FASTAPI = importlib.util.find_spec("fastapi") is not None and importlib.util.find_spec("httpx") is not None


class TestAnalyzeContractText(unittest.TestCase):
    def test_analyze_contract_text_rejects_empty_input(self):
        with self.assertRaises(ValueError):
            analyze_contract_text("   \n\t  ")

    def test_analyze_contract_text_runs_pipeline_without_pdf(self):
        sample_text = (
            "\n1. Liability\n"
            "Vendor shall indemnify Client for all direct damages arising under this Agreement.\n"
            "\n2. Governing Law\n"
            "This Agreement shall be governed by the laws of the State of New York."
        )
        fake_vectors = [[0.1] * 768, [0.2] * 768]
        fake_matches = [{"matches": []}, {"matches": []}]
        fake_analyses = [
            {
                "clause_text": "1. Liability ...",
                "risk_level": "MEDIUM",
                "explanation": "Standard indemnity.",
                "similar_clauses": [],
            },
            {
                "clause_text": "2. Governing Law ...",
                "risk_level": "LOW",
                "explanation": "Standard governing law.",
                "similar_clauses": [],
            },
        ]

        with mock.patch("retrieval_pipeline.main.embed_clauses", return_value=fake_vectors) as mock_embed, \
             mock.patch("retrieval_pipeline.main.query_pinecone_batch", return_value=fake_matches) as mock_query, \
             mock.patch("retrieval_pipeline.main.analyze_risk_batch", return_value=fake_analyses) as mock_analyze:
            result = analyze_contract_text(
                sample_text,
                agreement_type="Service Agreement",
                user_type="Client",
            )

        self.assertEqual(len(result), 2)
        self.assertEqual(mock_embed.call_count, 1)
        self.assertEqual(len(mock_embed.call_args[0][0]), 2)
        mock_query.assert_called_once_with(fake_vectors)
        mock_analyze.assert_called_once()


@unittest.skipUnless(HAS_FASTAPI, "fastapi and httpx are required for API endpoint tests")
class TestApiEndpoints(unittest.TestCase):
    def setUp(self):
        import os
        import tempfile
        from fastapi.testclient import TestClient
        import api
        import chat_session_store

        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmpdir.name, "api_test_sessions.db")
        self._db_patcher = mock.patch.object(chat_session_store, "CHAT_DB_PATH", self.db_path)
        self._db_patcher.start()
        chat_session_store.init_db()
        self.api = api
        self.client = TestClient(api.app)

    def tearDown(self):
        self._db_patcher.stop()
        self._tmpdir.cleanup()

    def test_analyze_text_and_delete_session_flow(self):
        fake_analyses = [
            {
                "clause_text": "Tenant must pay a 50% penalty for late rent.",
                "risk_level": "HIGH",
                "explanation": "Excessive late fee penalty.",
                "similar_clauses": [],
                "agreement_type": "Rent Agreement",
                "user_type": "Tenant",
            }
        ]
        with mock.patch.object(self.api, "analyze_contract_text", return_value=fake_analyses):
            resp = self.client.post(
                "/analyze-text",
                json={
                    "text": "1. Late Fee\nTenant must pay a 50% penalty for late rent.",
                    "title": "apartment-lease.txt",
                    "agreement_type": "Rent Agreement",
                    "user_type": "Tenant",
                },
            )

        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(len(body["results"]), 1)
        self.assertEqual(body["agreement_type"], "Rent Agreement")
        self.assertEqual(body["user_type"], "Tenant")
        session_id = body["session_id"]
        self.assertTrue(session_id)

        delete_resp = self.client.delete(f"/chat/sessions/{session_id}")
        self.assertEqual(delete_resp.status_code, 200)
        self.assertEqual(delete_resp.json(), {"deleted": True, "session_id": session_id})

        missing_resp = self.client.delete(f"/chat/sessions/{session_id}")
        self.assertEqual(missing_resp.status_code, 404)

    def test_analyze_text_rejects_empty_text(self):
        resp = self.client.post("/analyze-text", json={"text": "   "})
        self.assertEqual(resp.status_code, 400)

    def test_analyze_pdf_rejects_invalid_pdf_bytes_with_400(self):
        with mock.patch.object(self.api, "validate_pdf", return_value=False):
            resp = self.client.post(
                "/analyze",
                files={"file": ("broken.pdf", b"not-a-real-pdf", "application/pdf")},
            )
        self.assertEqual(resp.status_code, 400)


if __name__ == "__main__":
    unittest.main()
