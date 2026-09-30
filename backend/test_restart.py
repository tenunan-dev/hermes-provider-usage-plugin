"""Hermetic coverage for the provider-balance plugin's in-place route reload."""
import importlib.util
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from starlette.responses import JSONResponse


PLUGIN_PREFIX = "/api/plugins/provider-balance"
SOURCE = Path(__file__).with_name("plugin_api.py")


class RestartTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.copy = Path(self.tempdir.name) / "plugin_api.py"
        shutil.copyfile(SOURCE, self.copy)
        self.good_source = self.copy.read_text()
        self.name = "hermes_dashboard_plugin_provider-balance"
        spec = importlib.util.spec_from_file_location(self.name, self.copy)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules[self.name] = module
        spec.loader.exec_module(module)
        self.addCleanup(sys.modules.pop, self.name, None)
        self.app = FastAPI()
        self.app.include_router(module.router, prefix=PLUGIN_PREFIX)
        decoy = APIRouter()

        @decoy.get("/alive")
        def alive():
            return {"ok": True}

        self.app.include_router(decoy, prefix="/api/plugins/other")

        @self.app.get("/{full_path:path}")
        def catch_all(full_path: str):
            return JSONResponse({"detail": f"No such API endpoint: /{full_path}"}, status_code=404)

        self.client = TestClient(self.app)
        self.decoy_routes = self._routes("/api/plugins/other")

    def _routes(self, prefix):
        return [(route.path, tuple(sorted(route.methods or ()))) for route in self.app.router.routes
                if str(getattr(route, "path", "")).startswith(prefix)]

    def _plugin_routes(self):
        return [route for route in self.app.router.routes
                if str(getattr(route, "path", "")) == PLUGIN_PREFIX
                or str(getattr(route, "path", "")).startswith(PLUGIN_PREFIX + "/")]

    def _assert_decoy_survives(self):
        self.assertEqual(self._routes("/api/plugins/other"), self.decoy_routes)
        self.assertEqual(self.client.get("/api/plugins/other/alive").status_code, 200)

    def test_restart_is_idempotent_and_preserves_other_routes(self):
        first = self.client.post(f"{PLUGIN_PREFIX}/restart")
        self.assertEqual(first.status_code, 200)
        body = first.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["pid"], os.getpid())
        self.assertGreaterEqual(body["routes"], 1)
        unknown = self.client.get(f"{PLUGIN_PREFIX}/nope")
        self.assertEqual(unknown.status_code, 200)
        self.assertEqual(unknown.json(), {"error": "unknown provider 'nope'"})
        catch_all_index = next(index for index, route in enumerate(self.app.router.routes)
                               if getattr(route, "path", None) == "/{full_path:path}")
        self.assertLess(max(self.app.router.routes.index(route) for route in self._plugin_routes()),
                        catch_all_index)
        self.assertEqual(body["routes"], len(self._plugin_routes()))
        routes_after_first = self._routes(PLUGIN_PREFIX)
        self._assert_decoy_survives()

        second = self.client.post(f"{PLUGIN_PREFIX}/restart")
        self.assertEqual(second.status_code, 200)
        self.assertTrue(second.json()["ok"])
        self.assertEqual(second.json()["routes"], body["routes"])
        self.assertEqual(len(self._plugin_routes()), len(routes_after_first))
        self.assertEqual(self._routes(PLUGIN_PREFIX), routes_after_first)
        self._assert_decoy_survives()
        print("restart idempotency and decoy preservation: passed")

    def test_restart_loads_new_source_and_recovers_from_bad_source(self):
        self.copy.write_text(self.good_source + '\nRESTART_TEST_MARKER = "fresh module loaded"\n')
        reloaded = self.client.post(f"{PLUGIN_PREFIX}/restart")
        self.assertEqual(reloaded.status_code, 200)
        self.assertTrue(reloaded.json()["ok"])
        self.assertEqual(sys.modules[self.name].RESTART_TEST_MARKER, "fresh module loaded")
        self.assertEqual(self.client.get(f"{PLUGIN_PREFIX}/nope").status_code, 200)
        self._assert_decoy_survives()
        previous = sys.modules[self.name]

        self.copy.write_text("def broken(:\n")
        failed = self.client.post(f"{PLUGIN_PREFIX}/restart")
        self.assertEqual(failed.status_code, 200)
        self.assertFalse(failed.json()["ok"])
        self.assertTrue(failed.json()["error"])
        self.assertIs(sys.modules[self.name], previous)
        self.assertEqual(self.client.get(f"{PLUGIN_PREFIX}/nope").status_code, 200)
        self._assert_decoy_survives()

        self.copy.write_text(self.good_source)
        recovered = self.client.post(f"{PLUGIN_PREFIX}/restart")
        self.assertEqual(recovered.status_code, 200)
        self.assertTrue(recovered.json()["ok"])
        self.assertEqual(self.client.get(f"{PLUGIN_PREFIX}/nope").status_code, 200)
        self._assert_decoy_survives()
        print("fresh source, failed reload rollback, and recovery: passed")

    def test_reload_carries_the_billable_payg_probe(self):
        # The Z.ai funding probe is a billable request with its own TTL, so re-importing the
        # module must not throw the cached answer away and buy a fresh probe.
        sys.modules[self.name]._cache["zai:probe"] = (1234.5, {"funded": True})
        response = self.client.post(f"{PLUGIN_PREFIX}/restart")
        self.assertTrue(response.json()["ok"])
        self.assertEqual(sys.modules[self.name]._cache.get("zai:probe"), (1234.5, {"funded": True}))
        print("billable PAYG probe survives the reload: passed")

    def test_app_without_this_plugins_routes_is_refused_and_keeps_the_module(self):
        # Reachable when the module is mounted under another prefix: the swap must refuse and
        # leave sys.modules pointing at the module whose routes are actually serving.
        elsewhere = FastAPI()
        elsewhere.include_router(sys.modules[self.name].router, prefix="/api/plugins/elsewhere")
        before = sys.modules[self.name]
        response = TestClient(elsewhere).post("/api/plugins/elsewhere/restart")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["ok"])
        self.assertIs(sys.modules[self.name], before)
        print("app without this plugin's routes refused, module reference intact: passed")


if __name__ == "__main__":
    unittest.main(verbosity=2)
