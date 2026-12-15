"""Fixture scorer that blows up if anything imports or executes it."""
raise RuntimeError("score_pr.py was imported or executed")

CUTS = {"sonnet": (2, 4, 8), "gemini": (2, 4, 7)}
PTS = [1, 2, 3, 5, 8]
NON_BLOCKING_FLAGS = frozenset({"spec-only"})
THOROUGH_MODEL = "gemini"
THOROUGH_SCORE = 4
THOROUGH_CODE_LINES = 250
NON_RUNTIME_PATTERNS = ("docs/*",)
