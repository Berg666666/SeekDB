"""Focused tests for image validation and visual-search candidate filtering."""

import io
import os
import sys
import unittest
from unittest.mock import patch

from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.errors import BusinessError  # noqa: E402
from app.services import image_embedding_service, search_service  # noqa: E402


def png_bytes(size=(16, 24), mode="RGB"):
    image = Image.new(mode, size, "red")
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


class ImageValidationTests(unittest.TestCase):
    def test_supported_image_decodes_to_rgb(self):
        image = image_embedding_service.decode_image(png_bytes(mode="RGBA"))
        self.assertEqual(image.mode, "RGB")
        self.assertEqual(image.size, (16, 24))

    def test_rejects_non_image_and_unsupported_format(self):
        with self.assertRaises(BusinessError):
            image_embedding_service.decode_image(b"not an image")

        output = io.BytesIO()
        Image.new("RGB", (4, 4), "red").save(output, format="BMP")
        with self.assertRaises(BusinessError):
            image_embedding_service.decode_image(output.getvalue())

    def test_rejects_oversized_file_and_dimensions(self):
        data = png_bytes()
        with patch.object(image_embedding_service.settings,
                          "image_upload_max_bytes", len(data) - 1):
            with self.assertRaises(BusinessError):
                image_embedding_service.decode_image(data)

        with patch.object(image_embedding_service.settings,
                          "image_max_pixels", 100):
            with self.assertRaises(BusinessError):
                image_embedding_service.decode_image(data)

    def test_cover_path_uses_only_filename(self):
        path = image_embedding_service.cover_path("../../outside.jpg")
        self.assertEqual(
            path.parent, image_embedding_service.settings.covers_dir.resolve()
        )


class ImageSearchTests(unittest.TestCase):
    def test_filters_by_model_category_status_and_threshold(self):
        candidates = [
            {"book_id": 1, "score": 0.83},
            {"book_id": 2, "score": 0.19},
        ]
        with patch.object(search_service.db, "query_all",
                          return_value=candidates) as query, \
                patch.object(search_service, "_hydrate",
                             side_effect=lambda rows: rows):
            result = search_service.image_search(
                "[0.1,0.2]", category_id=4, limit=1, threshold=0.2
            )

        sql, params = query.call_args.args
        self.assertIn("b.status = 'ON_SHELF'", sql)
        self.assertIn("e.model_name = %(model)s", sql)
        self.assertIn("b.category_id = %(cat)s", sql)
        self.assertIn("APPROXIMATE", sql)
        self.assertEqual(params["cat"], 4)
        self.assertEqual(params["limit"], 6)
        self.assertEqual([book["book_id"] for book in result["books"]], [1])
        self.assertEqual(result["dropped"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
