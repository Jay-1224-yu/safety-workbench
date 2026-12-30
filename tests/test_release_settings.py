import os
import unittest
from unittest.mock import patch

from backend.platform.settings import database_options


class ReleaseSettings(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"HAZARD_DB_USER":"local", "HAZARD_DB_PASSWORD":"unit-placeholder"}, clear=True))

    def test_default_does_not_target_legacy_database(self):
        self.assertEqual(database_options()["database"], "safety_workbench")
        self.assertEqual(database_options()["port"], 13306)
        self.assertIn("+08:00", database_options()["init_command"])
        os.environ.pop("HAZARD_DB_PASSWORD")
        with self.assertRaises(ValueError):
            database_options()

    def test_custom_connection_and_invalid_port(self):
        os.environ.update(HAZARD_DB_HOST="db", HAZARD_DB_PORT="23316", HAZARD_DB_NAME="workbench_1")
        values = database_options()
        self.assertEqual((values["host"], values["port"], values["database"]), ("db", 23316, "workbench_1"))
        for bad in ("-1", "0", "65536", "x", ""):
            os.environ["HAZARD_DB_PORT"] = bad
            with self.assertRaises(ValueError):
                database_options()

    def test_misconfigured_lab_cannot_connect(self):
        for test in ("business", "inspection_test_other"):
            os.environ["INSPECTION_TEST_DB"] = test
            with self.assertRaises(ValueError):
                database_options()
        os.environ.update(SAFETY_DEMO="1", HAZARD_DB_NAME="inspection_test_other")
        with self.assertRaises(ValueError):
            database_options()
        name = "inspection_test_demo_example"
        os.environ.update(HAZARD_DB_NAME=name, INSPECTION_TEST_DB=name)
        self.assertEqual(database_options()["database"], name)
        os.environ["HAZARD_DB_HOST"] = "db.example.test"
        with self.assertRaises(ValueError):
            database_options()


class RecoveryBoundary(unittest.IsolatedAsyncioTestCase):
    async def test_knowledge_recovery_only_starts_for_configured_service(self):
        from unittest.mock import MagicMock
        from backend.knowledge.knowledge import knowledge_router
        for environment, expected in (({}, 0), ({"HAZARD_DB_PASSWORD": "mock"}, 1),
                ({"HAZARD_DB_PASSWORD": "mock", "INSPECTION_TEST_DB": "inspection_test_isolated"}, 0)):
            with self.subTest(expected=expected), patch.dict(os.environ, environment, clear=True), \
                    patch("backend.knowledge.knowledge_jobs.kick") as kick:
                queue = MagicMock()
                router = knowledge_router(queue, lambda _: None, {})
                async with router.lifespan_context(None):
                    self.assertEqual(kick.call_count, expected)
                if expected:
                    kick.assert_called_once_with(queue.connect)
