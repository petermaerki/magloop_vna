import math

F_CALIBRATION_MIN_HZ = 100e3
F_CALIBRATION_MAX_HZ = 100e6
F_CALIBRATION_STEP = 1.03


STEP_RATIO_INITIAL: float = 1.0679
F_MIN_HZ: float = 1.5e6
F_MAX_HZ: float = 60e6
ZOOM_PTS_MIN: int = 8
ZOOM_PTS_MAX: int = 101
_ZOOM_REFINEMENT_FACTOR: int = 4
_ZOOM_POINTS_PER_BLOADED: int = 5
GOOD_PTS_MIN: int = 4
GOOD_PTS_MAX: int = 101
GOOD_PTS: int = 8  # Ungerade Zahl: Punkt bei der Resonanz.
DEBUG_SAVE_SEARCH_SVG: bool = False
MIN_STEP_RATIO: float = 1.0001
MAX_STEP_RATIO: float = 1.1
PARK_SCAN_PAUSE_S: float = 1.0

_CIRCLE_MIN_PTS: int = 4

_ARC_DEG: float = 270.0
_ARC_TAN: float = math.tan(math.radians(_ARC_DEG / 2) / 2)  # tan(67.5°) ≈ 2.414
_BLOADED_SAFETY: float = 2.0

COLOR_BLUE = "#4477cc"
COLOR_RED = "#e63946"
COLOR_GREEN = "#00aa00"
COLOR_GRID = "#c7c7c7"
COLOR_BLACK = "#000000"
COLOR_BG = "white"
