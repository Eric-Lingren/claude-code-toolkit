"""Fixture scorer with THOROUGH_CODE_LINES removed."""

CUTS = {"sonnet": (2, 4, 8), "gemini": (2, 4, 7)}
PTS = [1, 2, 3, 5, 8]

NON_BLOCKING_FLAGS = frozenset({"spec-only"})

THOROUGH_MODEL = "gemini"
THOROUGH_SCORE = 4

NON_RUNTIME_PATTERNS = (
    "docs/*",
    "*.md",
)
