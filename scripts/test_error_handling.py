"""异常分类、连接池与 Embedding 初始化的回归测试。

运行：.venv\\Scripts\\python.exe scripts\\test_error_handling.py
"""

import asyncio
import json
import logging
import os
import sys
import threading
import time
import types
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import pymysql
import queue

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

logging.disable(logging.INFO)

from app import db, main  # noqa: E402
from labs import embedding  # noqa: E402


class FakeRequest:
    def __init__(self, path="/api/test"):
        self.method = "GET"
        self.url = SimpleNamespace(path=path)
        self.headers = {}


class MySQLErrorClassificationTests(unittest.TestCase):
    def _run(self, handler, exc):
        return asyncio.run(handler(FakeRequest(), exc))

    def test_sql_error_is_not_reported_as_database_down(self):
        resp = self._run(main.handle_db_operational_error,
                         pymysql.err.OperationalError(1054, "Unknown column 'x'"))
        self.assertEqual(resp.status_code, 400)
        body = json.loads(resp.body)
        self.assertEqual(body["message"], "数据库操作失败")

    def test_deadlock_is_reported_as_conflict(self):
        resp = self._run(main.handle_db_operational_error,
                         pymysql.err.OperationalError(1213, "Deadlock found"))
        self.assertEqual(resp.status_code, 400)
        self.assertIn("操作冲突", json.loads(resp.body)["message"])

    def test_connection_error_is_reported_as_503(self):
        resp = self._run(main.handle_db_operational_error,
                         pymysql.err.OperationalError(2003, "Can't connect"))
        self.assertEqual(resp.status_code, 503)
        self.assertIn("数据库连接失败", json.loads(resp.body)["message"])

    def test_integrity_error_uses_sql_error_handler(self):
        resp = self._run(main.handle_sql_error,
                         pymysql.err.IntegrityError(1062, "Duplicate entry"))
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(json.loads(resp.body)["message"], "数据库操作失败")


class ConnectionPoolTests(unittest.TestCase):
    def test_failed_open_releases_pool_slot(self):
        pool = db._Pool(1, {})
        with patch.object(pool, "_open",
                          side_effect=pymysql.err.OperationalError(2002, "refused")):
            for _ in range(3):
                with self.assertRaises(pymysql.err.OperationalError):
                    pool.acquire()
        self.assertEqual(pool._count, 0)

    def test_wait_timeout_is_reported_as_database_unavailable(self):
        pool = db._Pool(1, {})
        fake_conn = SimpleNamespace(ping=lambda reconnect=True: None)
        with patch.object(pool, "_open", return_value=fake_conn):
            first = pool.acquire()
        self.assertIs(first, fake_conn)
        self.assertEqual(pool._count, 1)
        with patch.object(pool._idle, "get", side_effect=queue.Empty):
            with self.assertRaises(pymysql.err.OperationalError) as ctx:
                pool.acquire()
        self.assertEqual(ctx.exception.args[0], 2003)


class EmbeddingInitTests(unittest.TestCase):
    def test_concurrent_get_embedder_builds_model_once(self):
        created = []

        class FakeMnnEmbeddingFunction:
            def __init__(self, **kwargs):
                time.sleep(0.05)
                created.append(kwargs)

        module_chain = {
            "pyseekdb": types.ModuleType("pyseekdb"),
            "pyseekdb.utils": types.ModuleType("pyseekdb.utils"),
            "pyseekdb.utils.embedding_functions": types.ModuleType(
                "pyseekdb.utils.embedding_functions"),
            "pyseekdb.utils.embedding_functions.mnn_embedding_function":
                types.ModuleType(
                    "pyseekdb.utils.embedding_functions.mnn_embedding_function"),
        }
        module_chain[
            "pyseekdb.utils.embedding_functions.mnn_embedding_function"
        ].MnnEmbeddingFunction = FakeMnnEmbeddingFunction

        original = embedding._embedder
        embedding._embedder = None
        try:
            with patch.dict(sys.modules, module_chain):
                results = []
                barrier = threading.Barrier(8)

                def worker():
                    barrier.wait()
                    results.append(embedding.get_embedder())

                threads = [threading.Thread(target=worker) for _ in range(8)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(timeout=10)

            self.assertEqual(len(created), 1)
            self.assertEqual(len(results), 8)
            self.assertTrue(all(item is results[0] for item in results))
        finally:
            embedding._embedder = original


class CatalogEmbeddingSyncTests(unittest.TestCase):
    def test_sync_after_catalog_change_dedupes_and_collects_failures(self):
        from app.services import embedding_service

        calls = []

        def fake_ensure(book_id):
            calls.append(book_id)
            if book_id == 3:
                raise RuntimeError("model down")
            return book_id == 2

        with patch.object(embedding_service, "ensure_embedding",
                          side_effect=fake_ensure):
            result = embedding_service.sync_after_catalog_change([1, 2, 3, 2])

        self.assertEqual(calls, [1, 2, 3])
        self.assertFalse(result["ok"])
        self.assertEqual(result["changed"], 1)
        self.assertEqual(result["failed"], 1)
        self.assertEqual(result["total"], 3)
        self.assertIn("sync_embeddings.py", result["message"])

    def test_sync_after_catalog_change_empty_list(self):
        from app.services import embedding_service

        result = embedding_service.sync_after_catalog_change([])
        self.assertTrue(result["ok"])
        self.assertEqual(result["total"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
