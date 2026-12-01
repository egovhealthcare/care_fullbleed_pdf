import logging
import os
import threading
from functools import cache

import fullbleed
from care.emr.reports.renderer.generators.weasyprint_generator import (
    WeasyPrintGenerator,
    WeasyPrintGeneratorOptions,
)
from care.emr.reports.renderer.html_sanitizer import sanitize_report_html

from care_fullbleed_pdf.settings import plugin_settings

logger = logging.getLogger(__name__)

_FONT_EXTENSIONS = (".ttf", ".otf", ".ttc")
_thread = threading.local()


@cache
def _font_dirs(roots: tuple[str, ...]) -> tuple[str, ...]:
    # fullbleed has no fontconfig and does not search font_dirs recursively.
    return tuple(
        sorted(
            dirpath
            for root in roots
            for dirpath, _, filenames in os.walk(root)
            if any(name.lower().endswith(_FONT_EXTENSIONS) for name in filenames)
        )
    )


def _engine() -> fullbleed.PdfEngine:
    # Page geometry comes from each document's @page rules, so an engine is reusable.
    # One per thread, because the engine is not documented as thread-safe.
    engine = getattr(_thread, "engine", None)
    if engine is None:
        font_dirs = _font_dirs(tuple(plugin_settings.FULLBLEED_FONT_DIRS))
        engine = _thread.engine = fullbleed.PdfEngine(font_dirs=list(font_dirs) or None)
    return engine


def build_document(html: str, css: str) -> str:
    """Sanitize the report into a passive document fullbleed can render safely.

    fullbleed reads local files named by <img src>, CSS url() and SVG <image>, so care's
    report sanitizer is applied to everything, the generator CSS included. It keeps only
    allow-listed tags and data: or allow-listed https resources. fullbleed never fetches
    https resources, so templates must embed images as PNG/JPEG data: URIs.

    The generator CSS goes first so template styles override it, like the user
    stylesheets WeasyPrint is given. The leading doctype keeps the parse in standards mode.
    """
    return sanitize_report_html(f"<!DOCTYPE html><style>{css}</style>{html}")


class FullbleedGenerator(WeasyPrintGenerator):
    """care's "pdf" generator, rendered with fullbleed instead of WeasyPrint.

    Takes the WeasyPrint generator's options so existing templates keep validating.
    Failures are raised, never re-rendered with WeasyPrint.
    """

    options_model = WeasyPrintGeneratorOptions

    def generate(self, html: str, options: WeasyPrintGeneratorOptions | None = None) -> bytes:
        options = options or WeasyPrintGeneratorOptions()
        try:
            css = "\n".join(options.stylesheets) if options.stylesheets else self._get_default_css(options)
            return bytes(_engine().render_pdf(build_document(html, css), ""))
        except BaseException as e:
            # Rust panics surface as pyo3's PanicException, a BaseException subclass that
            # callers catching Exception would miss. Interrupts and exits still propagate.
            if not isinstance(e, Exception) and type(e).__name__ != "PanicException":
                raise
            logger.error("Fullbleed PDF generation failed: %s", e)
            raise Exception(f"Failed to generate PDF: {e!s}") from e
