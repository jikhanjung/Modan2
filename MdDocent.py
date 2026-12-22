"""Optional offline help (AppDocent): where its bundle is and how it is loaded.

AppDocent answers "how do I ..." and "why didn't ... work" questions from a
reviewed bundle built out of the Modan2 manual, using the state that
:mod:`MdDiagnostics` keeps. It is **not** a dependency of Modan2: nothing in the
requirements, the lock files, the build or CI installs it. When the package
cannot be found, or there is no bundle, the help menu simply has no entry for
it and Modan2 behaves as it does without it.

Nothing here imports ``appdocent`` at module import time. :func:`available` only
asks whether the package could be imported; the import itself happens in
:func:`load_docent`, which the question panel runs off the UI thread the first
time it is opened (reading and indexing the bundle takes about a third of a
second).

The bundle is looked for in the directory named by ``MODAN2_HELP_BUNDLE``, or
else in ``appdocent_bundle/`` next to this file (ignored by git). To make one::

    python -m appdocent build <Modan2 checkout> <AppDocent>/examples/modan2/source --out appdocent_bundle

No question is ever written to a file or a log, and nothing here uses the
network.
"""

import importlib.util
import os
from pathlib import Path

BUNDLE_ENV = "MODAN2_HELP_BUNDLE"
DEFAULT_BUNDLE_DIR = Path(__file__).resolve().parent / "appdocent_bundle"

# What the app can do for an answer, by the names AppDocent's bundle uses.
ACTION_OPEN_OBJECT = "open_object"
ACTIONS = (ACTION_OPEN_OBJECT,)


def bundle_path():
    """The bundle directory: ``$MODAN2_HELP_BUNDLE`` if set, else ``appdocent_bundle/``."""
    configured = os.environ.get(BUNDLE_ENV)
    return Path(configured).expanduser() if configured else DEFAULT_BUNDLE_DIR


def package_installed():
    """Whether ``appdocent`` could be imported, without importing it."""
    try:
        return importlib.util.find_spec("appdocent") is not None
    except (ImportError, ValueError):
        return False


def available():
    """Whether to offer the question panel: the package and a bundle are both there."""
    return package_installed() and (bundle_path() / "manifest.json").is_file()


def load_docent(path=None):
    """Import AppDocent and load the bundle. Raises whatever loading raises."""
    from appdocent import Docent

    return Docent.load(path or bundle_path())
