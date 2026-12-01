import base64
import hashlib
import logging
import os
import threading
from functools import cache
from io import BytesIO
from urllib.parse import unquote_to_bytes
from xml.etree import ElementTree as ET

import fullbleed
import tinyhtml5
from care.emr.reports.renderer.generators.weasyprint_generator import (
    ReportURLFetcher,
    WeasyPrintGenerator,
    WeasyPrintGeneratorOptions,
)
from care.emr.reports.renderer.html_sanitizer import sanitize_report_html
from care.emr.reports.renderer.resource_policy import IMAGE_MIME_TYPES
from django.core.cache import cache as django_cache
from PIL import Image

from care_fullbleed_pdf.settings import plugin_settings

logger = logging.getLogger(__name__)

_FONT_EXTENSIONS = (".ttf", ".otf", ".ttc")
# The only raster formats fullbleed decodes. Others are converted to one of them.
_NATIVE_IMAGE_TYPES = ("image/png", "image/jpeg")
_IMAGE_CACHE_TTL_S = 3600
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


def _native_image(content_type: str, body: bytes) -> tuple[str, bytes]:
    """Convert an image fullbleed cannot decode: JPEG when opaque, PNG when it has transparency."""
    if content_type in _NATIVE_IMAGE_TYPES:
        return content_type, body
    buffer = BytesIO()
    with Image.open(BytesIO(body)) as image:
        image = image.convert("RGBA")
        if image.getchannel("A").getextrema()[0] < 255:
            image.save(buffer, "PNG")
            return "image/png", buffer.getvalue()
        image.convert("RGB").save(buffer, "JPEG", quality=90)
    return "image/jpeg", buffer.getvalue()


def _data_uri(content_type: str, body: bytes) -> str:
    return f"data:{content_type};base64,{base64.b64encode(body).decode('ascii')}"


def _fetch_image(url: str) -> str:
    """Return an allow-listed https image as a data: URI fullbleed can decode.

    ReportURLFetcher is the fetcher care's WeasyPrint generator uses: same origin
    allow-list, size limit, no redirects, and the body is verified as a raster image.
    The converted image is kept in care's cache for an hour, because report logos repeat
    on every render. The data: URI is always built here from a known image type, so a
    cached value can never become a path.
    """
    key = f"care_fullbleed_pdf:image:{hashlib.sha256(url.encode()).hexdigest()}"
    cached = django_cache.get(key)
    if cached and cached[0] in _NATIVE_IMAGE_TYPES:
        return _data_uri(*cached)
    response = ReportURLFetcher().fetch(url)
    content_type = response.headers.get_content_type()
    if content_type not in IMAGE_MIME_TYPES:
        raise ValueError(f"{content_type} is not an image")
    content_type, body = _native_image(content_type, response.read())
    django_cache.set(key, (content_type, body), timeout=_IMAGE_CACHE_TTL_S)
    return _data_uri(content_type, body)


def _embed_images(document: str) -> str:
    """Make every <img> a PNG/JPEG data: URI, as fullbleed neither fetches nor decodes other formats.

    Runs on sanitized HTML, so each src is already a data: image or an allow-listed
    https URL. Images that cannot be loaded are dropped, as WeasyPrint does.
    """
    # Substring pre-check on the sanitizer's own serialization, which always writes
    # src="...". URL schemes are case-insensitive. A false positive only costs a parse.
    lowered = document.lower()
    native = sum(lowered.count(f'src="data:{t}') for t in _NATIVE_IMAGE_TYPES)
    if 'src="https://' not in lowered and lowered.count('src="data:') == native:
        return document
    root = tinyhtml5.parse(document, namespace_html_elements=False)
    changed = False
    for img in root.iter("img"):
        src = img.get("src", "")
        if not src or src.lower().startswith(tuple(f"data:{t};" for t in _NATIVE_IMAGE_TYPES)):
            continue
        try:
            if src.lower().startswith("data:"):
                header, _, payload = src.partition(",")
                header = header.lower()
                body = base64.b64decode(payload) if header.endswith(";base64") else unquote_to_bytes(payload)
                img.set("src", _data_uri(*_native_image(header[5:].split(";")[0], body)))
            else:
                img.set("src", _fetch_image(src))
        except Exception as e:
            logger.warning("Dropping report image %.80s: %s", src, e)
            img.attrib.pop("src", None)
        changed = True
    if not changed:
        return document
    return "<!DOCTYPE html>\n" + ET.tostring(root, encoding="unicode", method="html")


def build_document(html: str, css: str) -> str:
    """Sanitize the report into a passive document fullbleed can render safely.

    fullbleed reads local files named by <img src>, CSS url() and SVG <image>, so care's
    report sanitizer is applied to everything, the generator CSS included. It keeps only
    allow-listed tags and data: or allow-listed https resources. <img> sources are then
    embedded, since fullbleed never fetches https resources. CSS url() images must already
    be PNG/JPEG data: URIs.

    The generator CSS goes first so template styles override it, like the user
    stylesheets WeasyPrint is given. The leading doctype keeps the parse in standards mode.
    """
    return _embed_images(sanitize_report_html(f"<!DOCTYPE html><style>{css}</style>{html}"))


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
