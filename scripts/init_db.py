"""Initialize Neon Postgres tables for WeatherPulse.

Usage:
    python scripts/init_db.py
"""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.db import init_schema  # noqa: E402


def main() -> None:
    init_schema()
    print("WeatherPulse database schema initialized successfully.")


if __name__ == "__main__":
    main()
