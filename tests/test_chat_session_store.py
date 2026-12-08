import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parent.parent / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import chat_session_store


class TestChatSessionStore(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmpdir.name, "test_sessions.db")
        self._patcher = mock.patch.object(chat_session_store, "CHAT_DB_PATH", self.db_path)
        self._patcher.start()
        chat_session_store.init_db()

    def tearDown(self):
        self._patcher.stop()
        self._tmpdir.cleanup()

    def _sample_analyses(self):
        return [
            {
                "clause_text": "Vendor shall indemnify Client without any monetary cap.",
                "risk_level": "HIGH",
                "explanation": "Uncapped liability exposes vendor to unlimited damages.",
                "similar_clauses": [],
                "agreement_type": "Service Agreement",
                "user_type": "Service Provider",
            },
            {
                "clause_text": "This Agreement is governed by New York law.",
                "risk_level": "LOW",
                "explanation": "Standard governing law provision.",
                "similar_clauses": [],
                "agreement_type": "Service Agreement",
                "user_type": "Service Provider",
            },
        ]

    def test_create_get_and_list_sessions(self):
        sid = chat_session_store.create_session(
            "service_contract.pdf",
            self._sample_analyses(),
            "Summary text",
        )
        session = chat_session_store.get_session(sid)
        self.assertIsNotNone(session)
        self.assertEqual(session["file_name"], "service_contract.pdf")
        self.assertEqual(len(session["analyses"]), 2)

        listed = chat_session_store.list_sessions(limit=10)
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["session_id"], sid)
        self.assertEqual(listed[0]["clause_count"], 2)
        self.assertEqual(listed[0]["high_risk_count"], 1)
        self.assertEqual(listed[0]["agreement_type"], "Service Agreement")
        self.assertEqual(listed[0]["user_type"], "Service Provider")

    def test_add_and_get_messages_in_chronological_order(self):
        sid = chat_session_store.create_session("nda.pdf", self._sample_analyses(), "Summary")
        chat_session_store.add_message(sid, "user", "What is the risk here?")
        chat_session_store.add_message(
            sid,
            "assistant",
            "Liability is uncapped.",
            confidence=0.95,
            fallback_used=False,
            citations=[{"clause_index": 0, "risk_level": "HIGH", "relevance_score": 1.0, "snippet": "..."}],
        )

        messages = chat_session_store.get_messages(sid, limit=10)
        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[0]["role"], "user")
        self.assertEqual(messages[1]["role"], "assistant")
        self.assertEqual(messages[1]["citations"][0]["clause_index"], 0)

    def test_prune_sessions_and_cleanup_expired(self):
        s1 = chat_session_store.create_session("c1.pdf", self._sample_analyses(), "s1")
        time.sleep(0.01)
        s2 = chat_session_store.create_session("c2.pdf", self._sample_analyses(), "s2")
        time.sleep(0.01)
        s3 = chat_session_store.create_session("c3.pdf", self._sample_analyses(), "s3")

        deleted = chat_session_store.prune_sessions(max_sessions=2)
        self.assertEqual(deleted, 1)
        self.assertIsNone(chat_session_store.get_session(s1))
        self.assertIsNotNone(chat_session_store.get_session(s2))
        self.assertIsNotNone(chat_session_store.get_session(s3))

        # Expire everything by updating timestamps directly
        conn = chat_session_store._connect()
        try:
            conn.execute("UPDATE chat_sessions SET updated_at = updated_at - 1000")
            conn.commit()
        finally:
            conn.close()
        expired = chat_session_store.cleanup_expired_sessions(ttl_sec=60)
        self.assertEqual(expired, 2)
        self.assertEqual(chat_session_store.list_sessions(), [])

    def test_delete_session_removes_session_and_messages(self):
        sid = chat_session_store.create_session("nda.pdf", self._sample_analyses(), "Summary")
        chat_session_store.add_message(sid, "user", "Hello?")
        self.assertTrue(chat_session_store.delete_session(sid))
        self.assertIsNone(chat_session_store.get_session(sid))
        self.assertEqual(chat_session_store.get_messages(sid), [])
        self.assertFalse(chat_session_store.delete_session(sid))
        self.assertFalse(chat_session_store.delete_session(""))


if __name__ == "__main__":
    unittest.main()
