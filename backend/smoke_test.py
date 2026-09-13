"""Smoke test: run every adapter and print a redacted summary."""
import json

import plugin_api as pb

s = pb.summary()
for p in s["providers"]:
    print(f"{p['id']:12} ok={p['ok']!s:5} value={p['value']} err={(p['error'] or '')[:100]}")
print("combined:", s["combined_balance"])
