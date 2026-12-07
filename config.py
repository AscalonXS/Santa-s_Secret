from pathlib import Path

# Database location is independent of the current working directory.
DB_PATH = str(Path(__file__).resolve().parent / "secretsanta.db")
