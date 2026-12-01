"""Tests run inside a care environment, e.g. `python -m unittest discover -s tests` in the care image."""

import os
import sys

import django

sys.path.insert(0, os.environ.get("CARE_ROOT", "/app"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.production")
django.setup()
