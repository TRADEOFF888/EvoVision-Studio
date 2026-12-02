"""Publish complete JSON records while the local UI and workers poll them."""
import json
import os
import time
import uuid


def atomic_json(path, value):
    payload = json.dumps(value, ensure_ascii=False, allow_nan=False)
    temporary = path.with_name(f'.{path.name}.{uuid.uuid4().hex}.tmp')
    try:
        temporary.write_text(payload, encoding='utf-8')
        deadline = time.monotonic() + 2
        while True:
            try:
                temporary.replace(path)
                return
            except PermissionError as error:
                # On Windows a reader may temporarily hold the destination without delete sharing.
                if os.name != 'nt' or error.winerror not in (5, 32, 33) or time.monotonic() >= deadline:
                    raise
                time.sleep(0.02)
    finally:
        temporary.unlink(missing_ok=True)
