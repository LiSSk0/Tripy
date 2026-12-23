"""Entrypoint for the local web app and its maintenance commands."""

import os
import sys

import django
from django.core.management import call_command, execute_from_command_line


if __name__ == "__main__":
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "tripy.settings")
    if len(sys.argv) == 1:
        django.setup()
        call_command("migrate", interactive=False, verbosity=0)
        call_command("load_starter", verbosity=0)
        sys.argv.extend(["runserver", "127.0.0.1:8000", "--noreload"])
    execute_from_command_line(sys.argv)
