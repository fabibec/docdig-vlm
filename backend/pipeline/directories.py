import os
from pathlib import Path


def get_project_root() -> Path:
    """Finds project root by finding the pyproject.toml file"""
    current = Path(__file__).parent
    while current != current.parent:
        if (current / "pyproject.toml").exists():
            return current
        else:
            current = current.parent

    raise FileNotFoundError("No pyproject.toml could be found!")


PROJECT_ROOT = get_project_root()
DATA_DIR = PROJECT_ROOT / "data"
INPUT_DIR = DATA_DIR / "input"
PROMPT_DIR = DATA_DIR / "prompts"
OUTPUT_DIR = DATA_DIR / "output"

# The .env every settings class reads. DOCDIG_ENV_FILE overrides it; empty = read none (the tests do this, so a
# developer's real credentials are never picked up).
_env_file = os.environ.get("DOCDIG_ENV_FILE")
ENV_FILE: Path | None = PROJECT_ROOT / ".env" if _env_file is None else (Path(_env_file) if _env_file else None)
