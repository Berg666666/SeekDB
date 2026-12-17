"""Focused tests for image validation and visual-search candidate filtering."""

import io
import os
import sys
import unittest
from unittest.mock import patch

from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app import db as app_db  # noqa: E402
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


class StructuredSearchFilterTests(unittest.TestCase):
    def test_semantic_search_applies_availability_and_year_filters(self):
        with patch.object(search_service.embedding_service,
                          "query_vector_literal", return_value="[0.1,0.2]"), \
                patch.object(search_service.db, "query_all",
                             return_value=[]) as query:
            result = search_service.semantic_search(
                "人工智能", category_id=3, only_available=True,
                year_from=2000, year_to=2020,
            )

        sql, params = query.call_args.args
        self.assertIn("b.status = 'ON_SHELF'", sql)
        self.assertIn("b.available_copies > 0", sql)
        self.assertIn("b.publish_year >= %(year_from)s", sql)
        self.assertIn("b.publish_year <= %(year_to)s", sql)
        self.assertEqual(params["cat"], 3)
        self.assertEqual(params["year_from"], 2000)
        self.assertEqual(params["year_to"], 2020)
        self.assertEqual(result["books"], [])

    def test_image_search_applies_availability_and_year_filters(self):
        with patch.object(search_service.db, "query_all",
                          return_value=[]) as query, \
                patch.object(search_service, "_hydrate",
                             side_effect=lambda rows: rows):
            search_service.image_search(
                "[0.1,0.2]", only_available=True,
                year_from=2010, year_to=2024,
            )

        sql, params = query.call_args.args
        self.assertIn("b.available_copies > 0", sql)
        self.assertIn("b.publish_year >= %(year_from)s", sql)
        self.assertIn("b.publish_year <= %(year_to)s", sql)
        self.assertEqual(params["year_from"], 2010)
        self.assertEqual(params["year_to"], 2024)

    def test_year_range_validation(self):
        from app.routers import search as search_router

        self.assertEqual(search_router._validate_year_range(0, 0), (None, None))
        self.assertEqual(search_router._validate_year_range(2000, 2020), (2000, 2020))
        with self.assertRaises(BusinessError):
            search_router._validate_year_range(2020, 2000)
        with self.assertRaises(BusinessError):
            search_router._validate_year_range(999, 0)


class CoverSyncTests(unittest.TestCase):
    def _cover_file(self, tmp):
        from pathlib import Path

        root = Path(tmp)
        (root / "cover.png").write_bytes(png_bytes())
        return root, (root / "cover.png").read_bytes()

    def test_missing_cover_removes_stale_vector(self):
        with patch.object(image_embedding_service.settings,
                          "covers_dir", __import__("pathlib").Path(".")), \
                patch.object(app_db, "query_value",
                             side_effect=["book_image_embedding", "stale"]), \
                patch.object(app_db, "query_one",
                             return_value={"cover_path": None}), \
                patch.object(app_db, "execute") as execute:
            result = image_embedding_service.sync_book(7)

        self.assertTrue(result["ok"])
        self.assertTrue(result["changed"])
        self.assertIn("DELETE FROM book_image_embedding", execute.call_args.args[0])

    def test_unchanged_cover_skips_rebuild(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root, data = self._cover_file(tmp)
            digest = image_embedding_service.source_hash(data)
            with patch.object(image_embedding_service.settings,
                              "covers_dir", root), \
                    patch.object(app_db, "query_value",
                                 side_effect=["book_image_embedding", digest]), \
                    patch.object(app_db, "query_one",
                                 return_value={"cover_path": "cover.png"}), \
                    patch.object(app_db, "execute") as execute, \
                    patch.object(image_embedding_service, "embed_images") as embed:
                result = image_embedding_service.sync_book(7)

        self.assertTrue(result["ok"])
        self.assertFalse(result["changed"])
        execute.assert_not_called()
        embed.assert_not_called()

    def test_changed_cover_rebuilds_vector(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root, _data = self._cover_file(tmp)
            with patch.object(image_embedding_service.settings,
                              "covers_dir", root), \
                    patch.object(app_db, "query_value",
                                 side_effect=["book_image_embedding", "oldhash"]), \
                    patch.object(app_db, "query_one",
                                 return_value={"cover_path": "cover.png"}), \
                    patch.object(app_db, "execute") as execute, \
                    patch.object(image_embedding_service, "embed_images",
                                 return_value=[[0.1, 0.2]]) as embed:
                result = image_embedding_service.sync_book(7)

        self.assertTrue(result["ok"])
        self.assertTrue(result["changed"])
        embed.assert_called_once()
        sql, params = execute.call_args.args
        self.assertIn("INSERT INTO book_image_embedding", sql)
        self.assertEqual(params[0], 7)

    def test_invalid_cover_path_is_reported(self):
        from pathlib import Path

        with patch.object(image_embedding_service.settings,
                          "covers_dir", Path(".")), \
                patch.object(app_db, "query_value",
                             side_effect=["book_image_embedding", None]), \
                patch.object(app_db, "query_one",
                             return_value={"cover_path": "missing.png"}), \
                patch.object(app_db, "execute") as execute, \
                patch.object(image_embedding_service, "embed_images") as embed:
            result = image_embedding_service.sync_book(7)

        self.assertFalse(result["ok"])
        self.assertIn("封面路径无效", result["message"])
        execute.assert_not_called()
        embed.assert_not_called()

    def test_failed_rebuild_drops_stale_vector(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root, _data = self._cover_file(tmp)
            with patch.object(image_embedding_service.settings,
                              "covers_dir", root), \
                    patch.object(app_db, "query_value",
                                 side_effect=["book_image_embedding", "oldhash"]), \
                    patch.object(app_db, "query_one",
                                 return_value={"cover_path": "cover.png"}), \
                    patch.object(app_db, "execute") as execute, \
                    patch.object(image_embedding_service, "embed_images",
                                 side_effect=RuntimeError("boom")):
                result = image_embedding_service.sync_book(7)

        self.assertFalse(result["ok"])
        self.assertIn("DELETE FROM book_image_embedding", execute.call_args.args[0])


class ImageSearchDatabaseSmokeTests(unittest.TestCase):
    """真实库冒烟：验证 book_image_embedding 表、模型过滤与在架状态过滤。"""

    @classmethod
    def setUpClass(cls):
        from app import db

        cls.db = db
        if not db.ping():
            raise unittest.SkipTest("SeekDB 不可用")
        if db.query_value(
            "SHOW TABLES LIKE 'book_image_embedding'", default=None
        ) is None:
            raise unittest.SkipTest("book_image_embedding 未创建")
        if not db.query_value(
            "SELECT COUNT(*) FROM book_image_embedding", default=0
        ):
            raise unittest.SkipTest("book_image_embedding 无向量")

    def test_image_search_returns_only_on_shelf_books(self):
        from app.services import search_service

        row = self.db.query_one(
            "SELECT book_id, embedding FROM book_image_embedding ORDER BY book_id LIMIT 1"
        )
        result = search_service.image_search(row["embedding"], limit=5, threshold=-2)
        self.assertTrue(result["books"], "真实库图像检索应至少命中一条")
        self.assertLessEqual(len(result["books"]), 5)
        for book in result["books"]:
            status = self.db.query_value(
                "SELECT status FROM book WHERE book_id = %s", (book["book_id"],)
            )
            self.assertEqual(status, "ON_SHELF")
            self.assertIn("cover_path", book)
            self.assertIn("available_copies", book)


if __name__ == "__main__":
    unittest.main(verbosity=2)
