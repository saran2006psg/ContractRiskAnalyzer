import math
import sys
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from retrieval_pipeline.clause_segmenter import (
    preprocess_text,
    segment_clauses,
    segment_clauses_advanced,
)


class TestClauseSegmenter(unittest.TestCase):
    def test_preprocess_text_normalizes_whitespace_and_control_chars(self):
        raw = "  1.\tIndemnification \n\n  The   Vendor\x00 shall\x1f indemnify Buyer.  "
        cleaned = preprocess_text(raw)
        self.assertEqual(cleaned, "1. Indemnification The Vendor shall indemnify Buyer.")

    def test_preprocess_text_handles_none_and_nan(self):
        self.assertEqual(preprocess_text(None), "")
        self.assertEqual(preprocess_text(float("nan")), "")
        self.assertTrue(math.isnan(float("nan")))

    def test_segment_clauses_splits_numbered_sections(self):
        contract = (
            "\n1. Term and Renewal\n"
            "This Agreement remains in effect for twelve (12) months and renews automatically.\n"
            "\n2. Termination for Convenience\n"
            "Either party may terminate this Agreement upon thirty (30) days written notice.\n"
            "\n3. Governing Law\n"
            "This Agreement is governed by the laws of the State of Delaware."
        )
        clauses = segment_clauses(contract)
        self.assertEqual(len(clauses), 3)
        self.assertTrue(clauses[0].startswith("1. Term and Renewal"))
        self.assertTrue(clauses[1].startswith("2. Termination"))
        self.assertTrue(clauses[2].startswith("3. Governing Law"))

    def test_segment_clauses_falls_back_to_paragraphs_and_filters_short_segments(self):
        contract = (
            "Short.\n\n"
            "This first substantive paragraph defines payment terms within thirty days of invoice.\n\n"
            "This second substantive paragraph sets confidentiality obligations for five years."
        )
        clauses = segment_clauses(contract)
        self.assertEqual(len(clauses), 2)
        self.assertIn("payment terms", clauses[0])
        self.assertIn("confidentiality obligations", clauses[1])

    def test_segment_clauses_advanced_supports_custom_patterns(self):
        contract = (
            "WHEREAS the Disclosing Party owns proprietary technical specifications;\n"
            "WHEREAS the Receiving Party desires to evaluate such information for partnership;\n"
            "NOW THEREFORE the parties agree to protect all confidential materials."
        )
        clauses = segment_clauses_advanced(
            contract,
            custom_patterns=[r"(?=WHEREAS)", r"(?=NOW THEREFORE)"],
        )
        self.assertEqual(len(clauses), 3)
        self.assertTrue(clauses[0].startswith("WHEREAS"))
        self.assertTrue(clauses[2].startswith("NOW THEREFORE"))


if __name__ == "__main__":
    unittest.main()
