"""End-to-end route test: mount the plugin router like the gateway does and
exercise /summary, /refresh, /{provider} over real HTTP. Real provider calls."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path.home() / ".hermes/hermes-agent"))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

PLUGIN = Path(__file__).resolve().parent

import importlib.util  # noqa: E402

spec = importlib.util.spec_from_file_location("pb_api", PLUGIN / "plugin_api.py")
mod = importlib.util.module_from_spec(spec)
sys.modules["pb_api"] = mod
spec.loader.exec_module(mod)

app = FastAPI()
app.include_router(mod.router, prefix="/api/plugins/provider-balance")
client = TestClient(app)

r = client.get("/api/plugins/provider-balance/summary")
print("GET /summary ->", r.status_code)
assert r.status_code == 200
data = r.json()
assert len(data["providers"]) == len(mod.ORDER)
for provider in data["providers"]:
    for field in ("plan", "renewal_at", "next_reset_at", "weekly_reset_at", "monthly_reset_at"):
        assert field in provider
        assert provider[field] is None or isinstance(provider[field], str)
    for field in ("primary_usage_percent", "weekly_usage_percent", "monthly_usage_percent"):
        assert field in provider
        assert provider[field] is None or isinstance(provider[field], float)
for p in data["providers"]:
    flag = "OK " if p["ok"] else "ERR"
    print(f"  [{flag}] {p['label']:14} {p['value']} {p['unit']:8} {p['detail'][:60]} {('| ' + str(p['error'])[:50]) if p['error'] else ''}")
print("combined_balance:", data["combined_balance"])

r2 = client.get("/api/plugins/provider-balance/deepseek")
print("GET /deepseek ->", r2.status_code, r2.json()["value"], r2.json()["unit"])

r3 = client.get("/api/plugins/provider-balance/nope")
print("GET /nope ->", r3.status_code, r3.json())

r4 = client.post("/api/plugins/provider-balance/refresh")
print("POST /refresh ->", r4.status_code, "providers:", len(r4.json()["providers"]))

assert r2.status_code == r3.status_code == r4.status_code == 200
assert len(r4.json()["providers"]) == len(mod.ORDER)
print("Route assertions passed against", PLUGIN / "plugin_api.py")
