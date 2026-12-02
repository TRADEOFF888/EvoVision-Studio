"""One bounded, killable worker for the desktop's existing serialized lens queue."""
from contextlib import redirect_stderr, redirect_stdout
import json
import os
from pathlib import Path
import re
import sys
import threading
import time
import traceback
import uuid

from atomic_json import atomic_json
from superseded_depth import DepthHandedOff
from owned_process import OwnedProcess
from runtime_paths import HERE


class LensTicket:
    def __init__(self, pool, work):
        self.pool = pool
        self.tree = pool.tree
        self.work = work
        self.returncode = None
        self.superseded = False
        self.marker_busy_since = None

    def poll(self):
        marker = self.work/"nested-finished.json"
        if self.returncode is None and marker.is_file():
            try:
                self.returncode = json.loads(marker.read_text("utf-8"))["code"]
                self.marker_busy_since = None
            except PermissionError as exc:
                # Windows can briefly report sharing/access denied while the finished
                # receipt is being published. A lasting ACL error must still be raised.
                if getattr(exc, "winerror", None) not in (5, 32, 33) and exc.errno != 13:
                    raise
                now = time.monotonic()
                if self.marker_busy_since is None:
                    self.marker_busy_since = now
                elif now - self.marker_busy_since >= 1.0:
                    raise
        if self.returncode is None and self.tree.poll() is not None:
            self.returncode = 1
        return self.returncode

    def supersede(self):
        if not self.superseded:
            (self.work/"nested-superseded").touch()
            self.superseded = True

    def kill_tree(self):
        self.pool.stop()
        self.returncode = 1

    def close(self):
        with self.pool.lock:
            self.pool.active = False
            self.pool.served = self.returncode == 0
            self.pool.last_use = time.monotonic()


class LensPool:
    def __init__(self, data, film_only=False):
        self.film_only = film_only
        self.served = False
        self.data = Path(data)
        self.lock = threading.RLock()
        self.tree = None
        self.active = False
        self.last_use = 0.
        self.mailbox = None

    def has_served_job(self):
        with self.lock:
            return self.served and self.tree is not None and self.tree.poll() is None

    def start(self):
        with self.lock:
            if self.tree is None or self.tree.poll() is not None:
                self.stop()
                role='film-only' if self.film_only else 'nested'
                self.mailbox = self.data/"runtime"/(role+"-worker-"+uuid.uuid4().hex+".json")
                self.tree = OwnedProcess([sys.executable,"-B",str(HERE/"nested_jobs.py"),
                                          str(self.data), str(self.mailbox), role],
                                         HERE,self.data/"logs"/(role+"-worker.log"),os.environ.copy())
            self.last_use = time.monotonic()

    def submit(self, work):
        with self.lock:
            self.start()
            if self.active:
                raise RuntimeError("Nested 镜头任务重叠。")
            ticket = LensTicket(self, work)
            atomic_json(self.mailbox, {"id":work.name})
            self.active = True
            return ticket

    def expire(self):
        with self.lock:
            if not self.active and time.monotonic()-self.last_use>(60 if self.film_only else 180):
                self.stop()

    def stop(self):
        with self.lock:
            if self.tree is not None:
                self.tree.close()
                self.tree = None
            self.served = False
            if self.mailbox is not None:
                self.mailbox.unlink(missing_ok=True)
            self.active = False


def take_command(mailbox):
    """A published command is accepted exactly once, after its mailbox is released."""
    deadline = time.monotonic() + 2.0
    while True:
        try:
            command = json.loads(mailbox.read_text("utf-8"))
            mailbox.unlink()
            return command
        except FileNotFoundError:
            return None
        except PermissionError as exc:
            # Windows readers and antivirus can hold a freshly replaced file briefly.
            if ((getattr(exc, "winerror", None) not in (5, 32, 33) and exc.errno != 13)
                    or time.monotonic() >= deadline):
                raise
            time.sleep(.025)


def serve(root, mailbox, role="nested"):
    # Import-only prewarming may run while the user is choosing a lens.
    # Model weights and image analysis remain lazy, including film-only sessions.
    import engine_adapter
    import motion_preview
    from film_session import session as film_session
    if role=="nested":
        import torch
        import cv2
        from legacy_catalog import pipeline_module
        from nested_depth import warm_imports
        warm_imports()
        pipeline_module()
    os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",DA3_LOG_LEVEL="WARN",
                      NUMBA_CACHE_DIR=str(root/"cache/numba"),PYTHONDONTWRITEBYTECODE="1")
    motion_writer = None
    while True:
        command = take_command(mailbox)
        if command is None:
            film_session.expire()
            time.sleep(.025)
            continue
        identifier = command["id"]
        if not re.fullmatch("[0-9a-f]{32}",identifier):
            raise ValueError("任务标识无效。")
        work = root/"jobs"/identifier
        code = 0
        try:
            with (work/"worker.log").open("a",encoding="utf-8") as log, redirect_stdout(log), redirect_stderr(log):
                try:
                    request = json.loads((work/"request.json").read_text("utf-8"))
                    capture = request.get("previewMotion") is True and role == "nested"
                    if capture and motion_writer is None:
                        try:
                            motion_writer = motion_preview.Writer()
                        except RuntimeError:
                            pass  # The physical job remains usable without thumbnails.
                    with motion_preview.observe(engine_adapter, work, motion_writer if capture else None):
                        engine_adapter.run_job(request, work)
                except DepthHandedOff:
                    pass
                except Exception:
                    traceback.print_exc()
                    raise
        except Exception as exc:
            atomic_json(work/"error.json",{"error":type(exc).__name__+": "+str(exc)})
            code = 1
        atomic_json(work/"nested-finished.json",{"code":code,"pid":os.getpid()})


if __name__=="__main__":
    serve(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), sys.argv[3] if len(sys.argv)>3 else "nested")
