"""Modal application + shared image + cache volume.

Importing this module lazily imports :mod:`modal`. The app is a singleton
keyed by name ``optionsr-research`` so deploys idempotently.
"""

from __future__ import annotations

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


def _build_app() -> tuple[Any, Any, Any, Any]:
    """Construct the Modal :class:`App`, image, and Volume handles.

    Importing :mod:`modal` is deferred so the module is import-safe in
    environments without the dep (CI, mock-only, terraform plan).

    The workspace libs ``optionsr_core``, ``optionsr_data`` and
    ``optionsr_compute`` are added to the Modal image as local Python
    source so the ThetaData adapter and the eight-gate validator are
    available inside the container without publishing wheels.
    """

    import modal

    image = (
        modal.Image.debian_slim(python_version="3.12")
        .pip_install(*_RUNTIME_PY_DEPS)
        .env(
            {
                "OPTIONSR_RUNTIME": "modal",
                "THETADATA_BASE_URL": "http://127.0.0.1:25503/v3",
                "THETADATA_CACHE_ROOT": THETADATA_CACHE_MOUNT,
            }
        )
        .add_local_python_source("optionsr_core")
        .add_local_python_source("optionsr_data")
        .add_local_python_source("optionsr_compute")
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
