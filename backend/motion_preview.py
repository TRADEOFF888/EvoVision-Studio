"""Optional small display copies of the lens worker's actual intermediate data."""
from contextlib import ExitStack, contextmanager, nullcontext
from functools import wraps
from io import BytesIO
import json
import logging
from queue import Full, Queue
import sys
from threading import Thread

from atomic_json import atomic_json


MAX_EDGE = 480
SCENE_KINDS = ("depth", "near", "far")
KINDS = (*SCENE_KINDS, "blur")
FILES = ("motion-state.json", *(f"motion-{kind}.{ext}" for kind in KINDS for ext in ("json", "webp")))
COLOURS = {
    "depth": ((14, 21, 35), (24, 47, 87), (50, 117, 157), (120, 224, 217), (226, 255, 235)),
    "near": ((16, 21, 26), (25, 49, 51), (48, 103, 98), (99, 188, 163), (216, 252, 225)),
    "far": ((21, 20, 33), (40, 38, 68), (82, 71, 126), (144, 134, 203), (231, 222, 255)),
    "blur": ((11, 12, 22), (41, 28, 62), (111, 52, 103), (204, 107, 100), (255, 226, 157)),
}


def _metadata(path):
    try:
        return json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def payload(work, job, *, include_completed=False):
    """Keep history polling light, but expose finished plates to the current viewer."""
    status = job["status"]
    if (not job.get("previewMotion") or job.get("derivedCacheReleased") or
            (status not in ("queued", "running") and not (include_completed and status == "completed"))):
        return None
    state = _metadata(work / "motion-state.json")
    phase = state.get("phase", "preparing")
    if status == "completed":
        phase = "complete"
    elif job["stage"] == "film":
        phase = "film"
    elif job["stage"] == "saving":
        phase = "composing"
    elif phase in ("preparing", "depth") and (work / "depth-ready.json").is_file():
        # A full lens or geometry cache hit doesn't call the render observers.
        phase = "lens"
    motion = {"phase": phase}
    if "depthReused" in state:
        motion["depthReused"] = state["depthReused"]
    for kind in KINDS:
        descriptor = _metadata(work / f"motion-{kind}.json")
        if descriptor:
            motion[kind] = {**descriptor, "previewUrl": f"/api/jobs/{job['id']}/motion/{kind}"}
    return motion


def _thumbnail(work, kind, normalized):
    import numpy as np
    from PIL import Image

    positions = (0., .23, .54, .82, 1.) if kind in SCENE_KINDS else (0., .2, .46, .72, 1.)
    rgb = np.stack([np.interp(normalized, positions, channel)
                    for channel in zip(*COLOURS[kind])], axis=-1).astype(np.uint8)
    target = work / f"motion-{kind}.webp"
    encoded = BytesIO()
    Image.fromarray(rgb).save(encoded, "WEBP", quality=82, method=2)
    target.write_bytes(encoded.getbuffer())
    height, width = normalized.shape
    # The descriptor becomes visible only after the image bytes are complete.
    atomic_json(work / f"motion-{kind}.json", {"width": width, "height": height})


def _clip_range(sample, low, high):
    import numpy as np

    return np.clip((sample - low) / max(high - low, 0.0001), 0., 1.)


def _scene_thumbnails(work, sample):
    import numpy as np

    inverse_depth = 1.0 / np.maximum(sample, 0.001)
    low, high = np.percentile(inverse_depth, (1, 99))
    depth = _clip_range(inverse_depth, low, high)
    _thumbnail(work, "depth", depth)
    # These plates weight the near and far ends of the same scene depth range.
    # They describe distance and can be reused when focus, optics or aperture change.
    _thumbnail(work, "near", _clip_range(depth, .28, .95))
    _thumbnail(work, "far", _clip_range(1. - depth, .28, .95))


def _blur_thumbnail(work, sample):
    import numpy as np

    _thumbnail(work, "blur", _clip_range(sample, 0., np.percentile(sample, 99.5)))


def _sample(values):
    import cv2

    height, width = values.shape
    scale = min(1., MAX_EDGE / max(width, height))
    size = (max(1, round(width * scale)), max(1, round(height * scale)))
    # Both inputs are already CPU arrays. Even an equal-size resize owns its
    # own buffer, so the background writer never retains a depth cache view.
    return cv2.resize(values, size, interpolation=cv2.INTER_AREA)


class Writer:
    def __init__(self):
        self.queue = Queue(maxsize=8)
        Thread(target=self._consume, name="lens-motion-thumbnails", daemon=True).start()

    def _consume(self):
        while True:
            work, kind, data = self.queue.get()
            try:
                if not (work / "nested-superseded").exists():
                    if kind == "depth":
                        _scene_thumbnails(work, data)
                    elif kind == "blur":
                        _blur_thumbnail(work, data)
                    else:
                        atomic_json(work / "motion-state.json", data)
            except Exception:
                logging.debug("Optional lens motion preview unavailable", exc_info=True)
            finally:
                self.queue.task_done()

    def submit(self, work, kind, data):
        try:
            self.queue.put_nowait((work, kind, data))
        except Full:
            pass


class Capture:
    def __init__(self, writer, work):
        self.writer = writer
        self.work = work
        self.available = set()
        self.phase = "preparing"
        self.inferred = False
        self.depth_ready = False

    def advance(self, phase):
        if phase == self.phase:
            return
        self.phase = phase
        value = {"phase": phase}
        if self.depth_ready:
            value["depthReused"] = not self.inferred
        self.writer.submit(self.work, "state", value)

    def image(self, kind, array):
        if kind in self.available or self.writer.queue.full():
            return
        try:
            copy = _sample(array)
        except Exception:
            logging.debug("Optional lens motion sample unavailable", exc_info=True)
            return
        self.available.add(kind)
        self.writer.submit(self.work, kind, copy)

    @contextmanager
    def observe(self, adapter):
        # Jobs are serialized within this worker. Scope observation to the
        # current job while leaving physical code and cache keys untouched.
        physical = adapter._physical_environment
        use_depth = adapter.use_photo_depth
        patches = ExitStack()

        @wraps(physical)
        def physical_environment(*args, **kwargs):
            pipeline, settings, device = physical(*args, **kwargs)
            surface = sys.modules["surface_v2"]
            radius = surface.geometric_rms
            compose = surface.compose_torch

            @wraps(radius)
            def geometric_rms(*args, **kwargs):
                value = radius(*args, **kwargs)
                # The renderer's second call is for the one-dimensional PSF bank.
                if value.ndim == 2:
                    self.image("blur", value)
                return value

            @wraps(compose)
            def compose_torch(*args, **kwargs):
                self.advance("composing")
                return compose(*args, **kwargs)

            surface.geometric_rms = geometric_rms
            surface.compose_torch = compose_torch
            patches.callback(setattr, surface, "geometric_rms", radius)
            patches.callback(setattr, surface, "compose_torch", compose)
            return pipeline, settings, device

        @contextmanager
        def photo_depth(job, work, analysis_key, signature, pipeline, notify):
            import photo_analysis
            load_depth = pipeline._load_depth_uncached

            @wraps(load_depth)
            def load(*args, **kwargs):
                self.inferred = True
                self.advance("depth")
                return load_depth(*args, **kwargs)

            pipeline._load_depth_uncached = load
            try:
                with use_depth(job, work, analysis_key, signature, pipeline, notify) as stats:
                    prepare = photo_analysis.prepare

                    @wraps(prepare)
                    def read(*args, **kwargs):
                        result = prepare(*args, **kwargs)
                        self.depth_ready = True
                        self.advance("lens")
                        if job.get("previewScene") is not False:
                            self.image("depth", result[0]["resolved.npy"])
                        return result

                    photo_analysis.prepare = read
                    yield stats
            finally:
                pipeline._load_depth_uncached = load_depth

        adapter._physical_environment = physical_environment
        adapter.use_photo_depth = photo_depth
        try:
            yield
        finally:
            adapter.use_photo_depth = use_depth
            adapter._physical_environment = physical
            patches.close()


def observe(adapter, work, writer):
    return Capture(writer, work).observe(adapter) if writer is not None else nullcontext()
