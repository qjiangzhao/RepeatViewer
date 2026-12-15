#!/usr/bin/env python3
"""PyInstaller entry point for the packaged RepeatViewer app.

Kept out of the repository root on purpose: a ``RepeatViewer.py`` next to the
``repeatviewer/`` package shadows it on case-insensitive file systems
(Windows, macOS), which breaks ``pip install`` when setuptools reads
``repeatviewer.__version__``. From a source checkout, start the app with
``repeatviewer`` or ``python -m repeatviewer``.
"""

from repeatviewer.cli import main

if __name__ == "__main__":
    main()
