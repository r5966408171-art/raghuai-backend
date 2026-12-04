import os

DB_PATH = os.getenv(
    "DB_PATH",
    "./raghuai.db"
)

os.makedirs(
    os.path.dirname(DB_PATH) or ".",
    exist_ok=True
)
