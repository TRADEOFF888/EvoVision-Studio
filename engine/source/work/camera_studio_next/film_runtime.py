"""Pinned spektrafilm array adapter; run only in the isolated .venv-film.

legacy_v1 executes upstream nodes unchanged. v2 adds explicit scan shadow
adaptation and structure-preserving density grain outside the vendor checkout.
JPEG inverse-sRGB values are a display-referred approximation, not recovered RAW.
"""
from __future__ import annotations

import dataclasses
import copy
import hashlib
import json
import math
from pathlib import Path
import sys
import time

import numpy as np
from PIL import Image
from numba import njit, set_num_threads, get_num_threads
from scipy.ndimage import gaussian_filter
from spektrafilm import init_params, digest_params
from spektrafilm.runtime.pipeline import SimulationPipeline
from spektrafilm.runtime.topology import Node
from spektrafilm.model.grain import apply_grain
from spektrafilm.model.density_curves import interp_density_cmy_layers

HERE = Path(__file__).resolve().parent
REPO = HERE / "vendor" / "spektrafilm"
COMMIT = "3bb2c2d2801ff68b92019cf1dbcbb133d60832bc"
VERSION = "0.3.4"
PROFILES = {"film_profile": "kodak_vision3_250d", "print_profile": "kodak_2383"}
ALLOWED_PROFILES = {
    "film_profile": ("kodak_vision3_250d", "kodak_vision3_500t"),
    "print_profile": ("kodak_2383", "kodak_2393"),
}
SHADOW_PIVOT = 0.184


def resolve_settings(settings):
    version = settings.get("render_version", "legacy_v1")
    if version not in ("legacy_v1", "v2"):
        raise ValueError("render_version must be legacy_v1 or v2")
    if version == "legacy_v1":
        return {"render_version": version, "shadow_recovery": 0.0,
                "grain_strength": 1.0 if settings.get("grain", False) else 0.0,
                "halation_strength": 1.0 if settings.get("halation", False) else 0.0}
    result = {"render_version": version}
    for name, default, maximum in (("shadow_recovery", .5, 1), ("grain_strength", .5, 2), ("halation_strength", 1, 2)):
        value = float(settings.get(name, default))
        if not math.isfinite(value) or not 0 <= value <= maximum:
            raise ValueError(f"{name} must be finite within [0, {maximum}]")
        effect = name.removesuffix("_strength")
        if name != "shadow_recovery":
            if effect in settings and not isinstance(settings[effect], bool):
                raise ValueError(f"{effect} must be a boolean when supplied")
            enabled = settings.get(effect, name in settings)
            if not enabled:
                value = 0.0
        result[name] = value
    return result


def adapt_scan_shadows(rgb, strength):
    """Pointwise display adaptation. Black, RGB ratios and bright pixels are fixed.

    For t=max(RGB)/.184 below one: f(t)=t+3.6*s*t*(1-t)^3.
    f'(t)>=1-.9*s>=.1, so the peak response is monotone for s in [0,1].
    f and its first derivative join identity at the pivot. No source-image mix.
    """
    if strength == 0:
        return rgb, np.ones(rgb.shape[:2], dtype=rgb.dtype)
    peak = np.max(rgb, axis=-1)
    u = np.maximum(1.0 - peak / SHADOW_PIVOT, 0.0)
    gain = 1.0 + 3.6 * strength * u ** 3
    return rgb * gain[..., None], gain


def grain_residual_v2(base, film, grain_params, pixel_size_um, strength):
    """Add centered density noise; no structure enters the smoothing operation.

    Use the same upstream three-sublayer particle statistics, but remove their
    expected reconstructed density BEFORE smoothing. This removes interpolation
    bias as well as the old deterministic blur of the whole density image.
    """
    if strength == 0:
        return base, np.zeros_like(base), {"enabled": False}
    grain = copy.deepcopy(grain_params)
    residual_sigma_px = float(grain.blur)
    grain.active = True
    grain.blur = 0.0
    grain.blur_dye_clouds_um = 0.0
    curves = np.asarray(film.data.density_curves)
    curves = curves - np.nanmin(curves, axis=0)
    layers_curves = np.asarray(film.data.density_curves_layers)
    if not grain.sublayers_active:
        raise ValueError("v2 currently validates only the upstream three-sublayer grain model")
    layers = interp_density_cmy_layers(base, curves, layers_curves, positive_film=film.is_positive)
    density_max = np.nanmax(layers_curves, axis=0)
    density_min = np.asarray(grain.density_min)
    min_layers = density_max / density_max.sum(axis=0, keepdims=True) * density_min[None, :]
    max_layers = density_max + min_layers
    # Match the probability clamp in upstream layer_particle_model exactly.
    expected_layers = np.clip((layers + min_layers) / max_layers, 1e-6, 1 - 1e-6) * max_layers
    expected = expected_layers.sum(axis=2) - density_min
    del layers, expected_layers
    stochastic = apply_grain(base.copy(), pixel_size_um, grain, curves, layers_curves,
                             film.info.type, use_fast_stats=True)
    residual = stochastic - expected
    if residual_sigma_px > 0:
        residual = gaussian_filter(residual, sigma=(residual_sigma_px, residual_sigma_px, 0), mode="reflect")
    residual -= residual.mean(axis=(0, 1), keepdims=True)
    residual *= strength
    summary = {"enabled": True, "strength": strength,
        "algorithm": "upstream unblurred stochastic density minus analytical conditional expectation; Gaussian-filter only residual; subtract residual channel means; add to untouched density base",
        "residual_smoothing_sigma_native_px": residual_sigma_px,
        "base_density_blurred": False, "residual_mean_cmy": residual.mean(axis=(0, 1)).tolist(),
        "residual_rms_cmy": np.sqrt(np.mean(residual ** 2, axis=(0, 1))).tolist(),
        "upstream_profile_expected_reconstruction_mae": float(np.mean(np.abs(expected - base))),
        "physical_claim": "Stock-informed stochastic texture with adapter amplitude/shape control, not measured film MTF."}
    return base + residual, residual, summary


@njit(cache=True)
def _seed_numba(seed):
    np.random.seed(seed)


def _json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def _sha(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def srgb_encode(linear):
    x = np.maximum(np.asarray(linear), 0)
    return np.where(x <= 0.0031308, 12.92 * x, 1.055 * x ** (1 / 2.4) - 0.055)


def _save_png(path, display_values):
    Image.fromarray(np.rint(np.clip(display_values, 0, 1) * 255).astype(np.uint8)).save(path)


def _fit(array, edge):
    h, w = array.shape[:2]
    if max(h, w) <= edge:
        return array
    from skimage.transform import resize
    scale = edge / max(h, w)
    return resize(array, (max(1, round(h * scale)), max(1, round(w * scale)), 3),
                  order=1, mode="reflect", anti_aliasing=True, preserve_range=True).astype(np.float32)


def build_params(settings):
    resolved = resolve_settings(settings)
    selected = {field: settings.get(field, default) for field, default in PROFILES.items()}
    for field, name in selected.items():
        if name == "kodak_vision3_50d":
            raise ValueError("Vision3 50D is present upstream but disabled: strict grayscale monotonicity failed in very dark exposure; see candidate_profile_probe_initial.json")
        allowed = (PROFILES[field],) if resolved["render_version"] == "legacy_v1" else ALLOWED_PROFILES[field]
        if name not in allowed:
            raise ValueError(f"Unsupported {field}={name} for {resolved['render_version']}")
    ev = float(settings.get("exposure_ev", 0))
    if not math.isfinite(ev) or abs(ev) > 6:
        raise ValueError("exposure_ev must be finite and within [-6, 6]")
    p = init_params(selected["film_profile"], selected["print_profile"])
    p.camera.auto_exposure = False
    p.camera.exposure_compensation_ev = ev
    p.camera.film_format_mm = 36.0  # Upstream defines this as image LONG edge.
    p.camera.lens_blur_um = 0.0
    p.camera.diffusion_filter.active = False
    p.enlarger.print_exposure = 1.0
    p.enlarger.print_exposure_compensation = False
    p.enlarger.normalize_print_exposure = True  # Fixed 0.184 gray, never image metering.
    p.enlarger.lens_blur = 0.0
    p.enlarger.diffusion_filter.active = False
    p.scanner.lens_blur = 0.0
    p.scanner.unsharp_mask = (0.0, 0.0)
    p.scanner.white_correction = False
    p.scanner.black_correction = False
    p.io.input_color_space = "sRGB"
    p.io.input_cctf_decoding = False
    p.io.output_color_space = "sRGB"
    p.io.output_cctf_encoding = False
    p.io.crop = False
    p.io.upscale_factor = 1.0
    p.io.scan_film = False
    p.settings.use_fast_stats = True
    p.settings.preview_mode = False
    p.settings.use_enlarger_lut = False
    p.settings.use_scanner_lut = False
    p.settings.neutral_print_filters_from_database = True
    p = digest_params(p)
    # Overrides after stock digestion are explicit and included in metadata.
    p.film_render.grain.active = resolved["grain_strength"] > 0
    p.film_render.halation.active = resolved["halation_strength"] > 0
    if resolved["render_version"] == "v2":
        # Scatter is a convex mixture probability. Values above 1 would sharpen
        # by subtracting unscattered light, so only backreflection can exceed 1.
        p.film_render.halation.scatter_amount = min(resolved["halation_strength"], 1.0)
        p.film_render.halation.halation_amount = resolved["halation_strength"]
    p.film_render.halation.boost_ev = 0.0  # No image-max-dependent highlight boost.
    p.film_render.glare.active = False
    p.print_render.glare.active = False
    p.film_render.dir_couplers.diffusion_size_um = 0.0
    p.film_render.dir_couplers.diffusion_tail_um = 0.0
    p.film_render.dir_couplers.diffusion_tail_weight = 0.0
    return p


def render_array(image, settings, on_node=None):
    """Return actual upstream taps. No gamma conversion, resize or display clipping."""
    p = build_params(settings)
    resolved = resolve_settings(settings)
    seed = int(settings.get("seed", 20261102))
    if not 0 <= seed < 2 ** 32:
        raise ValueError("seed must be an unsigned 32-bit integer")
    previous_threads = get_num_threads()
    numpy_rng_state = np.random.get_state()
    try:
        # Numba owns independent per-thread RNG state; NumPy seeding alone is insufficient.
        set_num_threads(1)
        np.random.seed(seed)
        _seed_numba(seed)
        t0 = time.perf_counter()
        pipeline = SimulationPipeline(p)
        timings = {"initialize": time.perf_counter() - t0}
        state = {"rgb_in": image}
        grain_summary = {"enabled": False}
        for node in pipeline._topology:
            t1 = time.perf_counter()
            if resolved["render_version"] == "v2" and node.label == "filming.develop":
                # Operate on this pipeline instance only; vendor functions and
                # the source/profile arrays remain unchanged.
                grain_params = pipeline.film_render.grain
                was_active = grain_params.active
                grain_params.active = False
                try:
                    node.fire(state)
                finally:
                    grain_params.active = was_active
                state["cmy_film_base"] = state["cmy_film"]
                state["cmy_film"], state["cmy_grain_residual"], grain_summary = grain_residual_v2(
                    state["cmy_film_base"], pipeline.film, grain_params,
                    pipeline._resize_service.pixel_size_um, resolved["grain_strength"])
            else:
                node.fire(state)
            timings[node.label] = time.perf_counter() - t1
            for tap in node.writes:
                if not np.isfinite(state[tap]).all():
                    raise ValueError(f"Non-finite output at upstream tap {tap}")
            if on_node:
                on_node(node, state, timings[node.label])
        if resolved["render_version"] == "v2":
            t1 = time.perf_counter()
            state["rgb_scan_unadapted"] = state["rgb_out"]
            state["rgb_out"], gain = adapt_scan_shadows(state["rgb_out"], resolved["shadow_recovery"])
            state["scan_shadow_gain"] = np.repeat(gain[..., None], 3, axis=-1)
            timings["adapter.v2"] = time.perf_counter() - t1
            state["adapter_metadata"] = {"resolved_settings": resolved, "grain": grain_summary,
                "shadow": {"strength": resolved["shadow_recovery"], "pivot_linear_peak_rgb": SHADOW_PIVOT,
                    "formula": "RGB * (1 + 3.6*strength*max(1-max(RGB)/0.184,0)^3)",
                    "peak_response_derivative_lower_bound": 1 - .9 * resolved["shadow_recovery"],
                    "black_zero_preserved": True, "rgb_ratios_preserved": True,
                    "pixels_at_or_above_pivot_unchanged": True,
                    "purpose": "Explicit scan/display shadow adaptation of already-rendered RGB, not recovered RAW or a changed physical stock."},
                "halation": {"strength": resolved["halation_strength"],
                    "scatter_amount": p.film_render.halation.scatter_amount,
                    "backreflection_amount": p.film_render.halation.halation_amount,
                    "sigma_changed_by_strength": False, "scatter_probability_capped_at_one": True}}
            if on_node:
                taps = ("cmy_film_base", "cmy_grain_residual", "rgb_scan_unadapted", "scan_shadow_gain", "rgb_out")
                on_node(Node((), taps, lambda: None, "adapter.v2"), state, timings["adapter.v2"])
        return state, p, timings
    finally:
        np.random.set_state(numpy_rng_state)
        set_num_threads(previous_threads)


TAP_SPECS = {
    "log_e_film": ("负片曝光 log10", "log10 relative exposure", (-5.0, 1.0),
                    "负片三感光通道曝光；固定[-5,1]伪彩显示，不是照片颜色。"),
    "cmy_film": ("负片 CMY 染料密度", "optical density", (0.0, 3.5),
                  "负片青/品红/黄染料密度；固定[0,3.5]以反相CMY伪彩显示。"),
    "log_e_print": ("印片曝光 log10", "log10 relative exposure", (-5.0, 1.0),
                     "负片透射光形成的正片曝光；固定[-5,1]伪彩显示。"),
    "cmy_print": ("正片 CMY 染料密度", "optical density", (0.0, 3.5),
                   "正片青/品红/黄染料密度；固定[0,3.5]以反相CMY伪彩显示。"),
    "cmy_film_base": ("负片密度：无颗粒基底", "optical density", (0.0, 3.5),
                      "未被颗粒模糊的CMY结构基底；只叠加随机密度残差。"),
    "cmy_grain_residual": ("颗粒密度残差", "optical density difference", (-0.06, 0.06),
                          "仅此随机残差接受平滑；固定[-0.06,0.06]显示，灰色为零。"),
    "rgb_scan_unadapted": ("扫描：暗部适配前", "linear sRGB", (0.0, 1.0),
                           "原始扫描颜色结果；仅显示时编码一次sRGB，便于核对暗部适配。"),
    "scan_shadow_gain": ("扫描暗部增益", "multiplicative RGB gain", (1.0, 4.6),
                         "固定[1,4.6]显示；黑色表示增益1，不代表画面黑。中灰以上不改变。"),
}


def run_job(job, progress=None):
    """Film adapter ABI. progress, if supplied, receives one small event dict."""
    started = time.perf_counter()
    source = Path(job["input_path"]).resolve()
    out = Path(job["output_dir"]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    settings = dict(job.get("settings") or {})
    resolved = resolve_settings(settings)
    previous_metadata = out / "metadata.json"
    if previous_metadata.exists():
        previous = json.loads(previous_metadata.read_text(encoding="utf-8"))
        if previous.get("render_version", "legacy_v1") != resolved["render_version"]:
            raise ValueError("Different render versions must use separate output directories; legacy evidence is retained")
    max_edge = int(settings.get("max_edge", 2048))
    if not 64 <= max_edge <= 4096:
        raise ValueError("max_edge must be between 64 and 4096")

    def emit(event):
        _json(out / "progress.json", event)
        if progress:
            progress(event)

    emit({"stage": "film", "progress": 0.02, "message": "读取线性 sRGB 浮点输入"})
    input_image = np.load(source, allow_pickle=False)
    if input_image.ndim != 3 or input_image.shape[2] != 3 or input_image.dtype.kind != "f":
        raise ValueError("Input must be HxWx3 float linear sRGB .npy, not encoded RGB or uint8")
    if min(input_image.shape[:2]) < 1 or max(input_image.shape[:2]) > 4096:
        raise ValueError("Input native long edge must be within 1..4096; caller should prepare native 2K")
    if not np.isfinite(input_image).all() or float(input_image.min()) < 0:
        raise ValueError("Input must contain finite, nonnegative relative linear RGB")
    diagnostics = []
    tap_stats = {}
    completed = 0

    def on_node(node, state, elapsed):
        nonlocal completed
        completed += 1
        for tap in node.writes:
            a = state[tap]
            tap_stats[tap] = {"min": float(a.min()), "max": float(a.max()),
                              "mean_rgb": a.mean(axis=(0, 1)).tolist()}
            if tap in TAP_SPECS:
                title, units, bounds, meaning = TAP_SPECS[tap]
                array_path = out / f"{tap}.npy"
                np.save(array_path, a.astype(np.float32))
                view = _fit(a, min(max_edge, 1024))
                view = (view - bounds[0]) / (bounds[1] - bounds[0])
                if tap.startswith("cmy") and tap != "cmy_grain_residual":
                    view = 1.0 - view
                if tap == "rgb_scan_unadapted":
                    view = srgb_encode(_fit(a, min(max_edge, 1024)))
                png_path = out / f"{tap}.png"
                _save_png(png_path, view)
                diagnostics.append({"id": tap, "title": title, "kind": tap,
                    "path": str(png_path), "array_path": str(array_path), "stage": "film",
                    "units": units, "meaning": meaning, "display_range": list(bounds),
                    "image_wh": [view.shape[1], view.shape[0]],
                    "array_wh": [a.shape[1], a.shape[0]]})
        emit({"stage": "film", "progress": 0.05 + min(completed, 6) / 6 * 0.85,
              "message": node.label, "node_seconds": round(elapsed, 4)})

    state, params, timings = render_array(input_image, settings, on_node)
    native = state["rgb_out"].astype(np.float32)
    np.save(out / "film_linear_native.npy", native)
    rendered = _fit(native, max_edge)
    linear_path = out / "film_linear.npy"
    np.save(linear_path, rendered)
    image_path = out / "film.png"
    _save_png(image_path, srgb_encode(rendered))
    selected_profiles = {key: settings.get(key, default) for key, default in PROFILES.items()}
    profile_paths = {key: REPO / "src/spektrafilm/data/profiles" / f"{name}.json"
                     for key, name in selected_profiles.items()}
    effective = {name: dataclasses.asdict(getattr(params, name)) for name in
                 ("camera", "enlarger", "scanner", "io", "settings", "film_render", "print_render", "debug")}
    metadata = {"adapter_version": 2, "render_version": resolved["render_version"],
        "adapter_effects": state.get("adapter_metadata", {"resolved_settings": resolved, "algorithm": "unchanged upstream legacy_v1"}),
        "engine": "spektrafilm", "version": VERSION,
        "commit": COMMIT, "repo_path": str(REPO), "input_path": str(source),
        "source_is_true_scene_linear": bool(job.get("source_is_true_scene_linear", False)),
        "input_provenance": job.get("input_provenance", "Unknown; default assumes display-derived linear sRGB, not RAW scene exposure."),
        "input_sha256": _sha(source), "profiles": {key: {"name": selected_profiles[key],
            "path": str(path), "sha256": _sha(path)} for key, path in profile_paths.items()},
        "requested_settings": settings, "effective_params": effective,
        "seed": int(settings.get("seed", 20261102)), "numba_threads_for_reproducible_grain": 1,
        "native_wh": [native.shape[1], native.shape[0]],
        "output_wh": [rendered.shape[1], rendered.shape[0]],
        "pixel_size_um": 36000.0 / max(input_image.shape[:2]),
        "float_encoding": "linear sRGB, relative output-referred RGB; no display OETF",
        "png_encoding": "sRGB OETF once, clipped and quantized for 8-bit viewing only",
        "normalization": {
            "camera_auto_exposure": False, "image_dependent_exposure_or_white_balance": False,
            "print_exposure_compensation": False,
            "fixed_reference_gray": 0.184, "normalize_print_exposure": True,
            "explanation": "Fixed profile reference gray and database neutral filters, not per-image metering.",
            "highlight_image_max_boost_ev": 0.0,
            "input_gamut_compression": "upstream fixed xy soft compression",
            "output_gamut_compression": "upstream fixed CAM16-UCS chroma/lightness compression"},
        "limitations": [
            "Inverse-sRGB from a JPEG is not recovered scene-linear RAW; original tone mapping remains.",
            "RGB-to-spectrum reconstruction and film profiles are approximations, not a measured camera/stock reproduction.",
            "Film colour intentionally differs; lens-only colour preservation remains a separate stage.",
            "This minimum experiment disables coupler spatial diffusion, scanner sharpening, glare and extra lens diffusion.",
            "Native-size imaging precedes output resize; no sharpness/grain re-render at display resolution."],
        "timings_seconds": timings, "tap_stats": tap_stats,
        "elapsed_seconds": time.perf_counter() - started,
        "output_sha256": _sha(linear_path), "diagnostics": diagnostics}
    metadata_path = out / "metadata.json"
    _json(metadata_path, metadata)
    reply = {"status": "done", "image_path": str(image_path), "linear_path": str(linear_path),
        "render_version": resolved["render_version"],
        "native_linear_path": str(out / "film_linear_native.npy"), "metadata_path": str(metadata_path),
        "diagnostics": diagnostics, "image_wh": metadata["output_wh"],
        "elapsed_seconds": metadata["elapsed_seconds"], "engine": "spektrafilm", "commit": COMMIT}
    _json(out / "reply.json", reply)
    emit({"stage": "film", "progress": 1.0, "message": "胶片冲印扫描完成"})
    return reply


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python film_runtime.py job.json")
    request = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8-sig"))
    result = run_job(request, progress=lambda event: print(json.dumps(event, ensure_ascii=True), flush=True))
    print(json.dumps({"status": "done", "reply_path": str(Path(request["output_dir"]).resolve() / "reply.json")}), flush=True)
