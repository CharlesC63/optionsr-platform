"""OptionsR ML helpers: Optuna wrapper, HMM regime, SHAP attribution."""

from optionsr_ml.shap_attribution import (
    ShapResult,
    attribution_for_decision,
    compute_shap_values,
    feature_importance_summary,
    per_sample_top_features,
    top_k_features,
)
from optionsr_ml.shap_reports import (
    build_sleeve_report,
    render_markdown,
    write_sleeve_report,
)

__version__ = "0.0.1"

__all__ = [
    "ShapResult",
    "attribution_for_decision",
    "build_sleeve_report",
    "compute_shap_values",
    "feature_importance_summary",
    "per_sample_top_features",
    "render_markdown",
    "top_k_features",
    "write_sleeve_report",
]
