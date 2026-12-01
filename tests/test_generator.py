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

from PIL import Image  # noqa: E402

from care_fullbleed_pdf import generator  # noqa: E402


def _png(color):
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), color).save(buf, "PNG")
    return buf.getvalue()


class PanicException(BaseException):
    """Stands in for pyo3's PanicException, which is not importable."""


class GeneratorTests(unittest.TestCase):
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
