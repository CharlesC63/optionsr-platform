"""OptionsR alpha-mining scaffold.

Public surface:

- :mod:`optionsr_alpha.feature_library` — vectorized indicator + microstructure + options features
- :mod:`optionsr_alpha.triple_barrier` — AFML §3.4 triple-barrier labels + §4.4 sample uniqueness
- :mod:`optionsr_alpha.meta_labeler` — secondary classifier on top of a primary signal
- :mod:`optionsr_alpha.cv_purged` — AFML §7.4 purged k-fold CV with embargo
"""

from optionsr_alpha import cv_purged, feature_library, meta_labeler, triple_barrier
from optionsr_alpha.cv_purged import PurgedKFold
from optionsr_alpha.meta_labeler import MetaLabeler
from optionsr_alpha.triple_barrier import (
    apply_triple_barrier,
    average_uniqueness,
    sample_weights,
)

__all__ = [
    "MetaLabeler",
    "PurgedKFold",
    "apply_triple_barrier",
    "average_uniqueness",
    "cv_purged",
    "feature_library",
    "meta_labeler",
    "sample_weights",
    "triple_barrier",
]
