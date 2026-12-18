"""Run the local Agent Changes plugin without adding dependencies to the project."""
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent / "engine"))
from review import main

if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, sqlite3.Error, KeyError) as error:
        print(f"Agent Changes: {error}", file=sys.stderr)
        sys.exit(1)
