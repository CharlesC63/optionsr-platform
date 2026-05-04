"""Modal application + shared image + cache volume.

Importing this module lazily imports :mod:`modal`. The app is a singleton
keyed by name ``optionsr-research`` so deploys idempotently.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover — type-only
    import modal as _modal_types  # noqa: F401

# Modal Volume names (created on first use, reused across deploys).
THETADATA_VOLUME_NAME = "optionsr-thetadata-cache"
ARTIFACT_SCRATCH_VOLUME_NAME = "optionsr-research-scratch"

# Cache mount path inside Modal containers.
THETADATA_CACHE_MOUNT = "/cache/thetadata"
SCRATCH_MOUNT = "/scratch"

APP_NAME = "optionsr-research"

_RUNTIME_PY_DEPS: tuple[str, ...] = (
    "pandas>=2.2",
    "numpy>=1.26",
    "pyarrow>=15",
    "structlog>=24",
    "pydantic>=2.5",
    "pyyaml>=6",
    "httpx>=0.27",
    "lumibot>=3.8",
    "boto3>=1.34",
)

# Workspace libs to ship into the Modal image. Each tuple is
# (lib_dir_name, package_name) where the local directory at
# ``libs/<lib_dir_name>/src/<package_name>`` is mounted at
# ``/root/optionsr/<package_name>`` inside the container so that
# ``import <package_name>`` resolves on the remote worker.
_WORKSPACE_LIBS: tuple[tuple[str, str], ...] = (
    ("optionsr_core", "optionsr_core"),
    ("optionsr_data", "optionsr_data"),
    ("optionsr_compute", "optionsr_compute"),
)

# Container path under which workspace libs are mounted.
_REMOTE_LIB_ROOT = "/root/optionsr"


def _workspace_root() -> Path:
    """Resolve the repo root from this file's location.

    ``modal_app.py`` lives at
    ``libs/optionsr_compute/src/optionsr_compute/modal_app.py`` so the repo
    root is five parents up.
    """

    return Path(__file__).resolve().parents[4]


def _build_app() -> tuple[Any, Any, Any, Any]:
    """Construct the Modal :class:`App`, image, and Volume handles.

    Importing :mod:`modal` is deferred so the module is import-safe in
    environments without the dep (CI, mock-only, terraform plan).

    The workspace libs ``optionsr_core``, ``optionsr_data`` and
    ``optionsr_compute`` are copied into the Modal image with
    :meth:`modal.Image.add_local_dir` at deterministic remote paths under
    ``/root/optionsr`` and exposed via ``PYTHONPATH``. This makes
    ``import optionsr_core`` (and the sibling packages) resolve on the
    remote worker without publishing wheels and is what unblocks
    ``backtest_one`` deserialisation in production.
    """

    import modal

    repo_root = _workspace_root()
    pythonpath = ":".join(f"{_REMOTE_LIB_ROOT}/{pkg}" for _lib_dir, pkg in _WORKSPACE_LIBS)

    image = (
        modal.Image.debian_slim(python_version="3.12")
        .pip_install(*_RUNTIME_PY_DEPS)
        .env(
            {
                "OPTIONSR_RUNTIME": "modal",
                "THETADATA_BASE_URL": "http://127.0.0.1:25503/v3",
                "THETADATA_CACHE_ROOT": THETADATA_CACHE_MOUNT,
                "PYTHONPATH": pythonpath,
            }
        )
    )

    for lib_dir, pkg in _WORKSPACE_LIBS:
        local_pkg_dir = repo_root / "libs" / lib_dir / "src" / pkg
        if not local_pkg_dir.is_dir():  # pragma: no cover — mis-layout guard
            raise RuntimeError(
                f"Workspace lib not found at {local_pkg_dir}; Modal image cannot be built."
            )
        image = image.add_local_dir(
            str(local_pkg_dir),
            remote_path=f"{_REMOTE_LIB_ROOT}/{pkg}",
        )

    thetadata_volume = modal.Volume.from_name(THETADATA_VOLUME_NAME, create_if_missing=True)
    scratch_volume = modal.Volume.from_name(ARTIFACT_SCRATCH_VOLUME_NAME, create_if_missing=True)
    app = modal.App(APP_NAME, image=image)
    return app, image, thetadata_volume, scratch_volume


# Resolved on first import. Tests that do not have :mod:`modal` installed
# can patch :func:`_build_app`.
app: Any
image: Any
thetadata_volume: Any
scratch_volume: Any
try:  # pragma: no cover — Modal availability is environment-dependent
    app, image, thetadata_volume, scratch_volume = _build_app()
except ImportError:  # pragma: no cover — keep the module import-safe
    app = None
    image = None
    thetadata_volume = None
    scratch_volume = None


__all__ = [
    "APP_NAME",
    "ARTIFACT_SCRATCH_VOLUME_NAME",
    "SCRATCH_MOUNT",
    "THETADATA_CACHE_MOUNT",
    "THETADATA_VOLUME_NAME",
    "app",
    "image",
    "scratch_volume",
    "thetadata_volume",
]
