# Care Fullbleed PDF

A [care](https://github.com/ohcnetwork/care) plugin that renders report PDFs with
[fullbleed](https://fullbleed.dev), a Rust HTML/CSS-to-PDF engine, instead of the built-in
WeasyPrint engine.

## How it works

On startup the plugin registers `FullbleedGenerator` as care's `pdf` report generator. Report
generation, template preview and template validation all use it from then on.

- **Options:** it accepts the same template options as the WeasyPrint generator (`page_size`,
  `margin`, `orientation`, `stylesheets`).
- **Sanitizing:** every document goes through care's `sanitize_report_html` before rendering.
  Only allow-listed tags, attributes and CSS survive. Local file paths, `file:` URLs, scripts and
  SVG are removed.
- **Images:** `<img>` URLs are fetched with care's `ReportURLFetcher`, the same fetcher, origin
  allow-list and size limit WeasyPrint uses. Each image is then embedded in the document.
  Formats fullbleed can't decode are converted: to JPEG when opaque, to PNG when transparent.
  Fetched images are kept in care's cache (Redis) for an hour. Images that fail to load are
  left out.
- **Errors:** a failed render raises `Failed to generate PDF: ...`. There is no fallback to
  WeasyPrint.

## Template requirements

- **Images:** use an `https://` URL from an origin in `REPORT_ALLOWED_RESOURCE_ORIGINS`, or a
  `data:` URI. Images set through CSS `url()` are not fetched or converted, so they must be PNG
  or JPEG `data:` URIs.
- **Repeated headers:** `position: fixed` elements are not rendered. Put the header in the
  `<thead>` of a table that wraps the report, and it repeats on every page:

  ```html
  <table>
    <thead><tr><td><img src="data:image/jpeg;base64,..."></td></tr></thead>
    <tbody><tr><td>...report...</td></tr></tbody>
  </table>
  ```

- **Italics:** fullbleed doesn't generate slanted text from regular fonts, so italics need an
  italic font file in `FULLBLEED_FONT_DIRS`.

## Configuration

| Setting | Default | Description |
| --- | --- | --- |
| `FULLBLEED_FONT_DIRS` | `["/usr/share/fonts", "/usr/local/share/fonts"]` | Font directories, searched recursively. |

The plugin checks the plug's `configs` first, then environment variables, then the default.

## Installation

Add the plug to care's [`plug_config.py`](https://github.com/ohcnetwork/care/blob/develop/plug_config.py):

```python
fullbleed_pdf_plug = Plug(
    name="care_fullbleed_pdf",
    package_name="git+https://github.com/egovhealthcare/care_fullbleed_pdf.git",
    version="@main",
    configs={},
)
plugs = [fullbleed_pdf_plug]
```

Or set it in the `ADDITIONAL_PLUGS` build arg or environment variable:

```bash
ADDITIONAL_PLUGS='[{"name": "care_fullbleed_pdf", "package_name": "git+https://github.com/egovhealthcare/care_fullbleed_pdf.git", "version": "@main"}]'
```

The only dependency is `fullbleed`, which ships prebuilt wheels and needs no system libraries.
See the [plug installation docs](https://care-be-docs.ohc.network/pluggable-apps/configuration.html)
for more.

## Development

```bash
uv venv .venv
uv pip install -e ".[dev]"
.venv/bin/ruff check . && .venv/bin/ruff format --check .
```

The tests import care, so run them inside a care container that has the plugin installed:

```bash
python -m unittest discover -s tests -t .
```

## Benchmarks

- [`benchmarks/http_bench.py`](benchmarks/http_bench.py) measures end-to-end report generation
  through care's API with waves of parallel users.
- [`benchmarks/bench_pdf.py`](benchmarks/bench_pdf.py) compares fullbleed and WeasyPrint
  rendering on their own.

Results are in [`benchmarks/RESULTS.md`](benchmarks/RESULTS.md).
