import sys
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from retrieval_pipeline.agreement_profiles import (
    build_role_review_context,
    get_agreement_type_user_type_map,
    validate_agreement_selection,
)


class TestAgreementProfiles(unittest.TestCase):
    def test_map_contains_expected_agreements_and_roles(self):
        mapping = get_agreement_type_user_type_map()
        self.assertIn("Employment Agreement", mapping)
        self.assertIn("Employee", mapping["Employment Agreement"])
        self.assertIn("Non-Disclosure Agreement (NDA)", mapping)

    def test_validate_agreement_selection_strips_and_validates(self):
        agreement, role = validate_agreement_selection(
            "  Employment Agreement ",
            " Employee ",
        )
        self.assertEqual(agreement, "Employment Agreement")
        self.assertEqual(role, "Employee")

    def test_validate_agreement_selection_rejects_unknown_agreement(self):
        with self.assertRaises(ValueError):
            validate_agreement_selection("Unknown Contract", "Buyer")

    def test_validate_agreement_selection_rejects_invalid_role_for_agreement(self):
        with self.assertRaises(ValueError):
            validate_agreement_selection("Rent Agreement", "Buyer")

    def test_build_role_review_context_includes_guidance(self):
        ctx = build_role_review_context("Rent Agreement", "Tenant")
        self.assertIn("Rent Agreement", ctx)
        self.assertIn("Tenant", ctx)
        self.assertIn("Guidance:", ctx)


if __name__ == "__main__":
    unittest.main()
