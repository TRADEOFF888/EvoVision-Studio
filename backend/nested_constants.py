"""Identity of the production depth route. Safe in the desktop server."""
MODEL_ID = "depth-anything/DA3NESTED-GIANT-LARGE-1.1"
REVISION = "b2359bdf726fb44ef62acca04d629dcf158053e7"
WEIGHTS_SHA256 = "8ebe871a022ed58d2fc8fdfb2ebdb31d57b60fe39611c849095851a7b7c6020c"


def geometry_version(pipeline):
    from pathlib import Path
    backend = Path(__file__).parent
    return pipeline.component_version(
        pipeline.ROOT/"work/camera_rgbdw_20261103/minimal_input.py",
        backend/"nested_repair.py", *sorted(backend.glob("nested_repair*.dll")))
