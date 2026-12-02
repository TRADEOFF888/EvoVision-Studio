"""Stop an obsolete interactive recipe at the depth publication boundary."""
import re


class DepthHandedOff(Exception):
    """The superseded recipe has made its complete analysis available."""


_DRAFT = re.compile(r"(editor|comparison)-[0-9]+")
_MARKER = "nested-share-depth-and-retire"


def _draft_owner(job):
    instance = job["instanceId"]
    parts = instance.split("/")
    if len(parts) == 3 and _DRAFT.fullmatch(parts[2]):
        return parts[0], parts[1], parts[2].split("-")[0]
    # The interactive API also allows a stable unsuffixed instance identifier.
    if len(parts) == 1:
        return (instance,)
    return None


def _can_receive(old, new):
    if new.get("status") != "queued" or new.get("cancelRequested") or new.get("derivedCacheReleased"):
        return False
    keys = ("purpose", "imageId", "quality", "resolutionPolicy", "workingMaxEdge", "device")
    if any(old[k] != new[k] for k in keys) or new["revision"] <= old["revision"]:
        return False
    owner = _draft_owner(old)
    if owner is None or owner != _draft_owner(new):
        return False
    lens = new["settings"]["lens"]
    return lens["enabled"] and lens.get("focus_mode") != "preserve" and new["settings"]["optics"]["effect_strength"] > 0


def offer_depth_handoff(store, old, work):
    # A single consumer owns dispatch. Inspect queue order while holding the
    # same store -> queue lock order as submit/clear. Historical jobs and cache
    # release tickets must never be mistaken for a live recipient.
    with store.lock:
        if (store.stopping or old["purpose"] != "interactive" or not old.get("cancelRequested")
                or old.get("cancelReason") != "superseded" or old.get("derivedCacheReleased")):
            return False
        with store.queue.mutex:
            for identifier in store.queue.queue:
                if not isinstance(identifier, str):
                    return False  # cache release ticket or shutdown sentinel
                other = store.jobs.get(identifier)
                if other is not None and _can_receive(old, other):
                    break
            else:
                return False
        # The marker is an intent only. It cannot interrupt shared inference.
        try:
            (work / _MARKER).touch()
        except OSError:
            return False  # fall back to the existing supervisor cancellation
        return True


def stop_after_depth_publish(work):
    if (work / _MARKER).is_file():
        raise DepthHandedOff()


def _patch(text, original, changed):
    if text.count(changed) == 1:
        return text
    if text.count(original) != 1:
        raise RuntimeError("Unrecognized depth handoff patch target: " + original[:90])
    return text.replace(original, changed)


def patch_server(text):
    text = _patch(text, "from nested_jobs import LensPool",
                 "from nested_jobs import LensPool\nfrom superseded_depth import offer_depth_handoff")
    text = _patch(text, "                    while process.poll() is None:",
                 "                    handoff_offered = False\n                    while process.poll() is None:")
    anchor = "                        if self.stopping or (value.get('cancelRequested') and not finishing_depth):"
    return _patch(text, anchor, "                        if finishing_depth and not handoff_offered:\n"
                  "                            handoff_offered = offer_depth_handoff(self, value, work)\n" + anchor)


def patch_adapter(text):
    text = _patch(text, "from atomic_json import atomic_json",
                 "from atomic_json import atomic_json\nfrom superseded_depth import stop_after_depth_publish")
    anchor = "            atomic_json(work/'depth-ready.json', {'key': analysis_key})\n            return result"
    return _patch(text, anchor, anchor.replace("            return result",
                  "            stop_after_depth_publish(work)\n            return result"))


def patch_worker(text):
    text = _patch(text, "from atomic_json import atomic_json",
                 "from atomic_json import atomic_json\nfrom superseded_depth import DepthHandedOff")
    anchor = "                except Exception:\n                    traceback.print_exc()"
    return _patch(text, anchor, "                except DepthHandedOff:\n                    pass\n" + anchor)
