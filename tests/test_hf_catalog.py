"""Unit tests for Hugging Face GGUF catalog parsing and filtering."""

import unittest
from unittest.mock import patch

from backend.services import hf_catalog


class HfCatalogTests(unittest.TestCase):
    def test_extract_quant_from_filename(self):
        self.assertEqual(hf_catalog.extract_quant_from_filename("model-Q4_K_M.gguf"), "Q4_K_M")
        self.assertEqual(hf_catalog.extract_quant_from_filename("qwen3.i1-iq4_xs.gguf"), "IQ4_XS")
        self.assertEqual(hf_catalog.extract_quant_from_filename("model-Q5_K_M-00001-of-00002.gguf"), "Q5_K_M")
        self.assertIsNone(hf_catalog.extract_quant_from_filename("model-Q5_K_M-00002-of-00002.gguf"))
        self.assertIsNone(hf_catalog.extract_quant_from_filename("mmproj-model-f16.gguf"))
        self.assertIsNone(hf_catalog.extract_quant_from_filename("imatrix.gguf"))
        self.assertIsNone(hf_catalog.extract_quant_from_filename("README.md"))

    def test_parse_quants_recommends_q4_k_m_and_formats_sizes(self):
        siblings = [
            {"rfilename": "model-Q8_0.gguf", "size": 15 * 1024**3},
            {"rfilename": "model-Q4_K_M.gguf", "size": 8 * 1024**3},
            {"rfilename": "model-Q3_K_M.gguf", "size": 6 * 1024**3},
            {"rfilename": "mmproj-f16.gguf", "size": 900 * 1024**2},
        ]
        quants = hf_catalog.parse_quants_from_siblings("org/model-GGUF", siblings)
        self.assertEqual([q["quant"] for q in quants], ["Q3_K_M", "Q4_K_M", "Q8_0"])
        self.assertEqual(quants[1]["pull_id"], "hf.co/org/model-GGUF:Q4_K_M")
        self.assertTrue(quants[1]["recommended"])
        self.assertEqual(quants[0]["tier"], "compact")
        self.assertEqual(quants[1]["tier"], "recommended")
        self.assertEqual(quants[2]["tier"], "quality")
        self.assertFalse(quants[0]["recommended"])
        self.assertEqual(quants[1]["size"], "8,0 ГБ")

    def test_normalize_and_flag_detection(self):
        raw = {
            "id": "huihui-ai/Qwen3-Coder-Abliterated-GGUF",
            "downloads": 12345,
            "likes": 67,
            "tags": ["gguf", "thinking"],
            "siblings": [{"rfilename": "mmproj-f16.gguf", "size": 100}],
        }
        model = hf_catalog.normalize_hf_model(raw)
        self.assertIsNotNone(model)
        self.assertTrue(model["uncensored"])
        self.assertTrue(model["code"])
        self.assertTrue(model["vision"])
        self.assertTrue(model["thinking"])
        self.assertIsNone(hf_catalog.normalize_hf_model({"id": "bad repo id/with spaces"}))

    def test_search_respects_include_uncensored(self):
        sample = [
            {"id": "user/safe-chat-GGUF", "downloads": 100, "likes": 10, "tags": ["gguf"]},
            {"id": "user/model-abliterated-GGUF", "downloads": 90, "likes": 20, "tags": ["gguf"]},
        ]
        with patch.object(hf_catalog, "_hf_get_json", return_value=sample):
            all_models = hf_catalog.search_hf_models(include_uncensored=True)
            safe_only = hf_catalog.search_hf_models(include_uncensored=False)
            blocked_cat = hf_catalog.search_hf_models(category="uncensored", include_uncensored=False)
        self.assertEqual(len(all_models), 2)
        self.assertEqual([m["repo_id"] for m in safe_only], ["user/safe-chat-GGUF"])
        self.assertEqual(blocked_cat, [])


if __name__ == "__main__":
    unittest.main()
