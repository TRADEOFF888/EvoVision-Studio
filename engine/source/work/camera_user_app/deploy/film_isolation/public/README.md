# Spektrafilm TIFF converter

This independent CLI for Spektrafilm 0.3.4 reads linear three-channel TIFF and outputs physical exposure, dye density, or RGB TIFF. It accepts a JSON file or newline-delimited JSON batch and requires no account. The executable can also print or scan a CMY TIFF that has been edited in any other image editor.

Run `python convert.py --request job.json`. This example develops an RGB exposure with the upstream film defaults and saves the resulting CMY negative in `out/cmy_film.tif`.

```json
{"operation":"develop","input":"photo.tif","output":"out","seed":123,"profile":{"film_stock":"kodak_vision3_250d","print_stock":"kodak_2383"},"outputs":["cmy_film","log_e_film"]}
```

Use the same profile and set `operation` to `scan_density`, specify the resulting CMY file as `input`, and request `["rgb_out"]` for an RGB scan. `render` is the complete RGB-to-RGB process. Optional `profile_settings`, `render_settings` and `render_scales` name documented Spektrafilm dataclass fields using dotted names. The groups respectively set profile-loading fields, replace resolved render values, and scale resolved numeric values. `sampled_density` and `separations` optionally export emulsion density and three sublayer images during development. Use `grain_sample: "unblurred"` for an unsmoothed exposure. Repeating requests with a numeric seed gives deterministic sampling. In batch mode an omitted seed continues the process random stream. The tool reports upstream settings as JSON and progress by stage. It accepts no expressions, executable parameter values, plugins or remote requests.

The command-line converter is licensed under GNU GPL version 3. A full copy is in LICENSE. It uses the included Spektrafilm by Andrea Volpato, revision 3bb2c2d2801ff68b92019cf1dbcbb133d60832bc. The supplied source at spektrafilm/utils/fast_stats.py has a 2026-11-06 modification to the binomial CDF for underflow at high success probabilities. Original profile data retain the accompanying Spektrafilm CC BY-SA license and attribution.
