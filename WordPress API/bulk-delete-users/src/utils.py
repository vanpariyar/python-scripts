import csv
import os
import threading
import requests
from dotenv import load_dotenv

_thread_local = threading.local()


def load_config():
    """Load and validate WordPress credentials from .env."""
    project_env = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".env"))
    load_dotenv()
    if os.path.exists(project_env):
        load_dotenv(project_env, override=False)

    site_url = (os.getenv("WP_SITE_URL") or "").strip().rstrip("/")
    username = (os.getenv("WP_USERNAME") or "").strip()
    app_password = (os.getenv("WP_APP_PASSWORD") or "").strip()

    missing = [
        name
        for name, val in [
            ("WP_SITE_URL", site_url),
            ("WP_USERNAME", username),
            ("WP_APP_PASSWORD", app_password),
        ]
        if not val
    ]
    if missing:
        raise ValueError(f"Missing required environment variables: {', '.join(missing)}")

    return site_url, (username, app_password)


def get_session(auth):
    """Return a per-thread requests.Session for safe connection pooling."""
    session = getattr(_thread_local, "session", None)
    if session is None:
        session = requests.Session()
        session.auth = auth
        _thread_local.session = session
    return session


def load_user_ids_from_csv(csv_path):
    """Read unique positive integer user IDs from a CSV ('user_id' or 'id' column)."""
    if not os.path.exists(csv_path):
        raise FileNotFoundError(f"CSV file not found: {csv_path}")

    user_ids = []
    seen = set()

    with open(csv_path, mode="r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames:
            raise ValueError("CSV file is empty or missing headers")

        normalized = {col.strip().lower(): col for col in reader.fieldnames}
        id_col = normalized.get("user_id") or normalized.get("id")
        if not id_col:
            raise ValueError("CSV must contain a 'user_id' or 'id' column")

        for row_num, row in enumerate(reader, start=2):
            raw = (row.get(id_col) or "").strip()
            if not raw:
                continue
            try:
                uid = int(raw)
                if uid <= 0:
                    raise ValueError("non-positive")
            except ValueError:
                raise ValueError(f"Invalid user ID '{raw}' at CSV line {row_num}")

            if uid not in seen:
                seen.add(uid)
                user_ids.append(uid)

    return user_ids


def write_users_csv(csv_path, users):
    """Write exported WordPress user records to CSV."""
    fieldnames = ["user_id", "username", "email", "name", "roles", "registered_date", "url"]
    with open(csv_path, mode="w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for user in users:
            writer.writerow(
                {
                    "user_id": user.get("id", ""),
                    "username": user.get("username") or user.get("slug", ""),
                    "email": user.get("email", ""),
                    "name": user.get("name", ""),
                    "roles": ",".join(user.get("roles") or []),
                    "registered_date": user.get("registered_date", ""),
                    "url": user.get("url", ""),
                }
            )
