from django.apps import AppConfig

PLUGIN_NAME = "care_fullbleed_pdf"


class CareFullbleedPdfConfig(AppConfig):
    name = PLUGIN_NAME
    verbose_name = "Care Fullbleed PDF"

    def ready(self):
        # Importing the package registers care's WeasyPrint "pdf" generator first,
        # so the registration below takes precedence regardless of app load order.
        from care.emr.reports.renderer.generators import GeneratorRegistry

        from care_fullbleed_pdf.generator import FullbleedGenerator

        GeneratorRegistry.register("pdf", FullbleedGenerator, "application/pdf", ".pdf")
