import base64
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.environ.get("CARE_ROOT", "/app"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.production")

import django  # noqa: E402

django.setup()

import django.test.signals  # noqa: E402, F401 - resets cache handlers on CACHES overrides
from django.core.cache import cache  # noqa: E402
from django.test import override_settings  # noqa: E402
from PIL import Image  # noqa: E402
from weasyprint.urls import URLFetcherResponse  # noqa: E402

from care_fullbleed_pdf import generator  # noqa: E402


def _image(color, fmt="PNG", mode="RGB"):
    buf = io.BytesIO()
    Image.new(mode, (8, 8), color).save(buf, fmt)
    return buf.getvalue()


def _png(color):
    return _image(color)


LOGO = "https://cdn.example.org/logo.webp"
allow_cdn = override_settings(REPORT_ALLOWED_RESOURCE_ORIGINS=["https://cdn.example.org"])


def _webp_response(url, headers=None):
    return URLFetcherResponse(url, _image("green", "WEBP"), {"Content-Type": "image/webp"})


class PanicException(BaseException):
    """Stands in for pyo3's PanicException, which is not importable."""


class GeneratorTests(unittest.TestCase):
    def setUp(self):
        # Tests run offline, so swap care's Redis cache for an in-process one.
        locmem = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
        local_cache = override_settings(CACHES=locmem)
        local_cache.enable()
        self.addCleanup(local_cache.disable)
        cache.clear()

    def test_local_files_never_reach_the_pdf(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "secret.png")
            with open(path, "wb") as f:
                f.write(_png("red"))
            inline = "data:image/png;base64," + base64.b64encode(_png("blue")).decode()
            html = (
                f'<img src="{path}"><img src="file://{path}"><img src="secret.png">'
                f'<div style="width:8px;height:8px;background-image:url({path})"></div>'
                f'<svg><image href="{path}" width="8" height="8"/></svg>'
                f'<img src="{inline}">'
            )
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                pdf = generator.FullbleedGenerator().generate(html)
            finally:
                os.chdir(cwd)
        self.assertEqual(pdf.count(b"/Subtype /Image"), 1)

    def test_allowed_https_images_are_fetched_once_and_embedded(self):
        with (
            allow_cdn,
            mock.patch.object(generator.ReportURLFetcher, "fetch", side_effect=_webp_response) as fetch,
        ):
            first = generator.build_document(f'<img src="{LOGO}">', "")
            pdf = generator.FullbleedGenerator().generate(f'<img src="{LOGO}">')
        fetch.assert_called_once_with(LOGO)
        self.assertIn('src="data:image/jpeg;base64,', first)
        self.assertNotIn(LOGO, first)
        self.assertEqual(pdf.count(b"/Subtype /Image"), 1)

    def test_other_origins_are_never_fetched(self):
        with mock.patch.object(generator.ReportURLFetcher, "fetch") as fetch:
            document = generator.build_document(f'<img src="{LOGO}">', "")
        fetch.assert_not_called()
        self.assertNotIn(LOGO, document)

    def test_images_that_fail_to_load_are_dropped(self):
        with (
            allow_cdn,
            mock.patch.object(generator.ReportURLFetcher, "fetch", side_effect=ValueError("too large")),
        ):
            pdf = generator.FullbleedGenerator().generate(f'<img src="{LOGO}"><p>text</p>')
        self.assertEqual(pdf.count(b"/Subtype /Image"), 0)

    def test_unsupported_formats_become_jpeg_or_png_by_transparency(self):
        cases = {
            "image/jpeg": _image("green", "WEBP"),
            "image/png": _image((0, 128, 0, 0), "WEBP", mode="RGBA"),
        }
        for expected, body in cases.items():
            with self.subTest(expected=expected):
                src = "data:image/webp;base64," + base64.b64encode(body).decode()
                document = generator.build_document(f'<img src="{src}">', "")
                self.assertIn(f'src="data:{expected};base64,', document)
                pdf = generator.FullbleedGenerator().generate(f'<img src="{src}">')
                # Transparent images also carry their alpha mask as an image object.
                self.assertGreater(pdf.count(b"/Subtype /Image"), 0)

    def test_uppercase_schemes_are_embedded(self):
        payload = base64.b64encode(_image("green", "WEBP")).decode()
        with (
            allow_cdn,
            mock.patch.object(generator.ReportURLFetcher, "fetch", side_effect=_webp_response),
        ):
            for src in ("HTTPS://cdn.example.org/logo.webp", f"DATA:image/webp;base64,{payload}"):
                with self.subTest(src=src[:6]):
                    document = generator.build_document(f'<img src="{src}">', "")
                    self.assertIn('src="data:image/jpeg;base64,', document)

    def test_generator_css_comes_before_template_css(self):
        document = generator.build_document("<style>body{font-family:Template}</style>", "body{font-family:Default}")
        self.assertLess(document.index("Default"), document.index("Template"))

    def test_generator_css_is_sanitized(self):
        document = generator.build_document("<p>x</p>", "p{background:url(/etc/secret.png)}")
        self.assertNotIn("/etc/secret.png", document)

    def test_engine_failures_are_raised_without_weasyprint(self):
        for error in (RuntimeError("bad layout"), PanicException("rust panic")):
            with self.subTest(error=type(error).__name__):
                engine = mock.Mock(render_pdf=mock.Mock(side_effect=error))
                with (
                    mock.patch.object(generator, "_engine", return_value=engine),
                    mock.patch.object(generator.WeasyPrintGenerator, "generate") as weasyprint,
                    self.assertRaisesRegex(Exception, "Failed to generate PDF"),
                ):
                    generator.FullbleedGenerator().generate("<p>x</p>")
                weasyprint.assert_not_called()

    def test_interrupts_are_not_swallowed(self):
        engine = mock.Mock(render_pdf=mock.Mock(side_effect=KeyboardInterrupt))
        with mock.patch.object(generator, "_engine", return_value=engine), self.assertRaises(KeyboardInterrupt):
            generator.FullbleedGenerator().generate("<p>x</p>")
