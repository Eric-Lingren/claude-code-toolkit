"""Fixture scorer. Values differ from the dotfiles defaults on purpose."""

MODELS = {"sonnet": ("anthropic", "model-a")}

CUTS = {"sonnet": (2, 4, 8), "gemini": (2, 4, 7)}
PTS = [1, 2, 3, 5, 8]

NON_BLOCKING_FLAGS = frozenset({"spec-only", "stub-incomplete"})

THOROUGH_MODEL = "gemini"
THOROUGH_SCORE = 4
THOROUGH_CODE_LINES = 250

NON_RUNTIME_PATTERNS = (
    "docs/*",
    "*.md",
)
