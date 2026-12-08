import sys
import unittest
from pathlib import Path
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parent.parent / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import chat_orchestrator
from retrieval_pipeline.risk_analyzer import analyze_risk_batch, get_risk_summary


class TestRiskAnalyzerAndChatOrchestrator(unittest.TestCase):
    def _sample_analyses(self):
        return [
            {
                "clause_text": "Employee may not work in any competing business worldwide for 5 years.",
                "risk_level": "HIGH",
                "explanation": "Overly broad 5-year worldwide non-compete severely restricts future employment.",
                "similar_clauses": [
                    {
                        "text": "Non-compete restricted to 12 months in local region.",
                        "score": 0.88,
                        "severity": "HIGH",
                        "clause_type": "non-compete",
                        "rule_name": "Non-Compete Restriction",
                    }
                ],
            },
            {
                "clause_text": "This Agreement automatically renews each year unless notice is given 60 days prior.",
                "risk_level": "MEDIUM",
                "explanation": "Auto-renewal requires tracking a 60-day advance cancellation window.",
                "similar_clauses": [],
            },
            {
                "clause_text": "This Agreement is governed by the laws of California.",
                "risk_level": "LOW",
                "explanation": "Standard governing law clause.",
                "similar_clauses": [],
            },
        ]

    def test_get_risk_summary_counts_and_percentages(self):
        empty = get_risk_summary([])
        self.assertEqual(empty["total_clauses"], 0)
        self.assertEqual(empty["high_risk_percentage"], 0.0)

        summary = get_risk_summary(self._sample_analyses())
        self.assertEqual(summary["total_clauses"], 3)
        self.assertEqual(summary["high_risk_count"], 1)
        self.assertEqual(summary["medium_risk_count"], 1)
        self.assertEqual(summary["low_risk_count"], 1)
        self.assertAlmostEqual(summary["high_risk_percentage"], 33.33, places=2)

    def test_analyze_risk_batch_rejects_mismatched_lengths(self):
        with self.assertRaises(ValueError):
            analyze_risk_batch(["clause 1"], [[], []])

    def test_analyze_risk_batch_falls_back_per_clause_when_batch_raises(self):
        clauses = ["Clause one text", "Clause two text"]
        query_results = [{"matches": []}, {"matches": []}]
        with mock.patch(
            "retrieval_pipeline.risk_analyzer.analyze_clauses_with_llm_batch",
            side_effect=RuntimeError("batch down"),
        ), mock.patch(
            "retrieval_pipeline.risk_analyzer.analyze_risk",
            side_effect=[
                {"clause_text": "Clause one text", "similar_clauses": [], "risk_level": "LOW", "explanation": "ok"},
                RuntimeError("single failed"),
            ],
        ):
            results = analyze_risk_batch(clauses, query_results)

        self.assertEqual(len(results), 2)
        self.assertEqual(results[0]["risk_level"], "LOW")
        self.assertEqual(results[1]["risk_level"], "UNKNOWN")
        self.assertIn("Analysis failed", results[1]["explanation"])

    def test_chat_orchestrator_handles_distribution_and_clause_questions(self):
        analyses = self._sample_analyses()

        dist_resp = chat_orchestrator.answer_contract_question(
            question="What is the risk distribution across clauses?",
            analyses=analyses,
            summary="Summary",
            chat_history=[],
        )
        self.assertIn("1 HIGH", dist_resp["answer"])
        self.assertIn("1 MEDIUM", dist_resp["answer"])
        self.assertIn("1 LOW", dist_resp["answer"])
        self.assertFalse(dist_resp["fallback_used"])

        clause_resp = chat_orchestrator.answer_contract_question(
            question="Explain this clause in simple terms",
            analyses=analyses,
            summary="Summary",
            chat_history=[],
            selected_clause_index=0,
        )
        self.assertIn("non-compete", clause_resp["answer"].lower())
        self.assertEqual(clause_resp["citations"][0]["clause_index"], 0)
        self.assertFalse(clause_resp["fallback_used"])

    def test_chat_orchestrator_handles_why_risky_question(self):
        analyses = self._sample_analyses()
        resp = chat_orchestrator.answer_contract_question(
            question="Why is this contract risky?",
            analyses=analyses,
            summary="Summary",
            chat_history=[],
        )
        self.assertIn("Clause 1", resp["answer"])
        self.assertTrue(len(resp["citations"]) >= 1)


if __name__ == "__main__":
    unittest.main()
