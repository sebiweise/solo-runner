"""solo-runner: ephemeral self-hosted GitHub Actions runners for personal accounts."""

import os

__version__ = "0.5.0"


def running_version() -> str:
    """The version of the image, from its VERSION build argument; __version__ outside of one.

    The two differ: automatic patch releases (auto-release.yml) do not raise __version__.
    """
    return os.environ.get("SOLO_RUNNER_VERSION") or __version__
