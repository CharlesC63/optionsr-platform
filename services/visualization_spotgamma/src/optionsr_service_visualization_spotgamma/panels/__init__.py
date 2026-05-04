"""Panel routers for the M01-M13 visualization endpoints."""

from optionsr_service_visualization_spotgamma.panels import (
    m01_gex_surface,
    m02_net_gamma_profile,
    m03_gex_regime,
    m04_net_premium_flow,
    m05_darkpool_prints,
    m06_flow_tape,
    m07_option_walls,
    m08_iv_smile,
    m09_greeks_panel,
    m10_term_structure,
    m11_market_tide,
    m12_political_insider,
    m13_hottest_chains,
)

ALL_ROUTERS = [
    m01_gex_surface.router,
    m02_net_gamma_profile.router,
    m03_gex_regime.router,
    m04_net_premium_flow.router,
    m05_darkpool_prints.router,
    m06_flow_tape.router,
    m07_option_walls.router,
    m08_iv_smile.router,
    m09_greeks_panel.router,
    m10_term_structure.router,
    m11_market_tide.router,
    m12_political_insider.router,
    m13_hottest_chains.router,
]

__all__ = ["ALL_ROUTERS"]
