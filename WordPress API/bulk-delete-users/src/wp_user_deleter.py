import argparse
import csv
import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

sys.path.append(os.path.dirname(__file__))
from utils import get_session, load_config, load_user_ids_from_csv, write_users_csv

# === Logging Setup ===
log_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "logs"))
os.makedirs(log_dir, exist_ok=True)
log_filename = os.path.join(log_dir, f"{datetime.now().strftime('%Y-%m-%d')}.log")
logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(log_filename, encoding="utf-8"),
        logging.StreamHandler(),
    ],
)

REQUEST_TIMEOUT = (10, 60)
EXPORT_FIELDS = "id,username,email,name,roles,registered_date,url"
RETRY_STATUS_CODES = {429, 500, 502, 503, 504}


def get_current_user_id(site_url, auth):
    """Fetch the authenticated user's ID to use as safe default reassign target."""
    session = get_session(auth)
    resp = session.get(
        f"{site_url}/wp-json/wp/v2/users/me",
        params={"_fields": "id"},
        timeout=REQUEST_TIMEOUT,
    )
    resp.raise_for_status()
    return int(resp.json()["id"])


def fetch_users_page(site_url, auth, page, per_page=100, role=None, search=None):
    """Fetch a single page of WordPress users ordered by primary key ID."""
    params = {
        "context": "edit",
        "per_page": per_page,
        "page": page,
        "orderby": "id",
        "order": "asc",
        "_fields": EXPORT_FIELDS,
    }
    if role:
        params["roles"] = role
    if search:
        params["search"] = search

    session = get_session(auth)
    last_exc = None
    for attempt in range(1, 4):
        try:
            resp = session.get(
                f"{site_url}/wp-json/wp/v2/users",
                params=params,
                timeout=REQUEST_TIMEOUT,
            )
            if resp.status_code in RETRY_STATUS_CODES and attempt < 3:
                time.sleep(attempt * 2)
                continue
            resp.raise_for_status()
            total_pages = int(resp.headers.get("X-WP-TotalPages", 1))
            return resp.json(), total_pages
        except Exception as exc:
            last_exc = exc
            if attempt < 3:
                time.sleep(attempt * 2)
    raise last_exc


def export_users(site_url, auth, output_csv, workers=5, role=None, search=None):
    """Export all matching WordPress users concurrently to CSV for review."""
    first_page_users, total_pages = fetch_users_page(
        site_url, auth, page=1, role=role, search=search
    )
    pages_data = {1: first_page_users}

    if total_pages > 1:
        logging.info(f"Fetching {total_pages} pages of users using {workers} threads...")
        completed = 1
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = {
                executor.submit(
                    fetch_users_page, site_url, auth, page, 100, role, search
                ): page
                for page in range(2, total_pages + 1)
            }
            for future in as_completed(futures):
                page = futures[future]
                users, _ = future.result()
                pages_data[page] = users
                completed += 1
                if completed % 25 == 0 or completed == total_pages:
                    logging.info(f"Fetched {completed}/{total_pages} pages...")

    all_users = []
    for page in range(1, total_pages + 1):
        all_users.extend(pages_data.get(page, []))

    write_users_csv(output_csv, all_users)
    logging.info(f"✅ Exported {len(all_users)} users to {output_csv}")
    return len(all_users)


def delete_user(
    site_url, auth, user_id, reassign_id, protected_ids, dry_run=False, retries=3
):
    """Delete a single WordPress user via REST API with retries on transient failures."""
    if user_id in protected_ids:
        logging.warning(f"⚠️ Skipped protected user ID {user_id}")
        return user_id, "skipped", "protected user"

    if dry_run:
        logging.info(
            f"[DRY-RUN] Would delete user ID {user_id} (reassign -> {reassign_id})"
        )
        return user_id, "deleted", "dry-run"

    session = get_session(auth)
    url = f"{site_url}/wp-json/wp/v2/users/{user_id}"
    params = {"force": "true", "reassign": reassign_id}
    max_attempts = max(1, retries + 1)

    last_err = ""
    for attempt in range(1, max_attempts + 1):
        try:
            resp = session.delete(url, params=params, timeout=REQUEST_TIMEOUT)
            if resp.status_code == 200:
                logging.info(f"✅ Deleted user ID {user_id}")
                return user_id, "deleted", "ok"

            try:
                err_detail = resp.json().get("message", resp.text)
            except ValueError:
                err_detail = resp.text
            last_err = f"{resp.status_code}: {err_detail}"

            if resp.status_code in RETRY_STATUS_CODES and attempt < max_attempts:
                logging.warning(
                    f"↻ Retry {attempt}/{retries} for user ID {user_id} ({last_err})"
                )
                time.sleep(attempt * 2)
                continue

            logging.error(f"❌ Failed to delete user ID {user_id} ({last_err})")
            return user_id, "failed", last_err
        except Exception as exc:
            last_err = str(exc)
            if attempt < max_attempts:
                logging.warning(
                    f"↻ Retry {attempt}/{retries} for user ID {user_id} ({last_err})"
                )
                time.sleep(attempt * 2)
                continue

    logging.error(f"❌ Error deleting user ID {user_id}: {last_err}")
    return user_id, "failed", last_err


def write_failed_csv(failed_rows):
    """Write failed user deletions to logs/failed_<timestamp>.csv for easy re-run."""
    path = os.path.join(
        log_dir, f"failed_{datetime.now().strftime('%Y-%m-%d_%H%M%S')}.csv"
    )
    with open(path, mode="w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["user_id", "error"])
        writer.writerows(failed_rows)
    return path


def process_csv(
    site_url, auth, csv_path, reassign_id=None, workers=10, dry_run=False, retries=3
):
    """Delete all user IDs listed in csv_path using a thread pool."""
    user_ids = load_user_ids_from_csv(csv_path)
    if not user_ids:
        logging.warning("⚠️ No user IDs found in CSV.")
        return {"deleted": 0, "skipped": 0, "failed": 0}

    current_user_id = get_current_user_id(site_url, auth)
    if reassign_id is None:
        reassign_id = current_user_id

    protected_ids = {current_user_id, reassign_id}
    total = len(user_ids)
    logging.info(
        f"Starting bulk delete: {total} users | workers={workers} | "
        f"retries={retries} | reassign={reassign_id} | dry_run={dry_run}"
    )

    counts = {"deleted": 0, "skipped": 0, "failed": 0}
    failed_rows = []
    done = 0

    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [
            executor.submit(
                delete_user,
                site_url,
                auth,
                uid,
                reassign_id,
                protected_ids,
                dry_run,
                retries,
            )
            for uid in user_ids
        ]
        for future in as_completed(futures):
            uid, status, detail = future.result()
            counts[status] += 1
            if status == "failed":
                failed_rows.append((uid, detail))
            done += 1
            if done % 250 == 0 or done == total:
                logging.info(
                    f"Progress: {done}/{total} | deleted={counts['deleted']} "
                    f"skipped={counts['skipped']} failed={counts['failed']}"
                )

    if failed_rows:
        failed_csv = write_failed_csv(failed_rows)
        logging.warning(f"⚠️ Saved {len(failed_rows)} failed IDs to {failed_csv}")

    logging.info(
        f"Done — deleted: {counts['deleted']}, skipped: {counts['skipped']}, failed: {counts['failed']}"
    )
    return counts


def main():
    parser = argparse.ArgumentParser(
        description="Bulk export and delete WordPress spam users via REST API"
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--export", help="Export users to CSV for review before deletion")
    group.add_argument("--csv", help="Path to CSV file with user_id column to delete")

    parser.add_argument("--role", help="Filter exported users by role (e.g. subscriber)")
    parser.add_argument("--search", help="Filter exported users by search term")
    parser.add_argument(
        "--reassign",
        type=int,
        default=None,
        help="User ID to reassign deleted users' posts to (defaults to authenticated user)",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=10,
        help="Number of concurrent worker threads (default: 10)",
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=3,
        help="Retry attempts per user on 429/5xx/network errors (default: 3)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate deletions without modifying WordPress",
    )
    args = parser.parse_args()

    if args.workers < 1:
        parser.error("--workers must be >= 1")
    if args.retries < 0:
        parser.error("--retries must be >= 0")

    try:
        site_url, auth = load_config()
        if args.export:
            export_users(
                site_url,
                auth,
                args.export,
                workers=args.workers,
                role=args.role,
                search=args.search,
            )
        else:
            process_csv(
                site_url,
                auth,
                args.csv,
                reassign_id=args.reassign,
                workers=args.workers,
                dry_run=args.dry_run,
                retries=args.retries,
            )
    except Exception as exc:
        logging.critical(f"❌ Fatal error: {exc}")
        sys.exit(1)


if __name__ == "__main__":
    main()
