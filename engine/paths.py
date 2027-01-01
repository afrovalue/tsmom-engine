"""Every file location in the project, in one place.

Scripts anywhere in the repo add engine/ to sys.path and `import paths`; nothing else
hardcodes a directory, so moving a folder means changing one line here.
"""

import os

ENGINE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(ENGINE)

# inputs
CONFIG = os.path.join(ROOT, "config")
INSTRUMENTS = os.path.join(CONFIG, "instruments.csv")          # the signal universe
CONTRACT_SPECS = os.path.join(CONFIG, "contract_specs.csv")    # execution specs
DATA_CACHE = os.path.join(ROOT, "data_cache")                  # one CSV per ticker
CANDIDATES = os.path.join(CONFIG, "candidates.csv")           # universe screen input
TEMPLATES = os.path.join(ENGINE, "templates")                 # interactive page sources

# outputs
REPORTS = os.path.join(ROOT, "reports")
SIGNALS = os.path.join(REPORTS, "signals")            # dated signals_<date>.xlsx
PAGES = os.path.join(REPORTS, "pages")                # console.html, backtest.html + their data
LOGS = os.path.join(REPORTS, "logs")                  # update/app/schedule logs, last_run.json
IMPLEMENTATION_OUT = os.path.join(REPORTS, "implementation")   # implementation_<date>.xlsx
UNIVERSE_OUT = os.path.join(REPORTS, "universe")      # screen report + per-candidate detail


def ensure(*dirs: str) -> None:
    for d in dirs:
        os.makedirs(d, exist_ok=True)
