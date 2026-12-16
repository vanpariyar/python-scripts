# 🧹 WordPress Bulk User Deleter CLI

A multithreaded command-line tool to export WordPress users for review and bulk-delete spam users from a CSV using the WordPress REST API.

> [!WARNING]
> Your Shree Hari Charitra mobile app plugin (`shc-app-api.php`) also assigns legitimate app users the `subscriber` role. Always export users first, filter out genuine users, and run `--dry-run` before deleting.

---

## 🔧 Setup

### 1. Install requirements

```bash
cd bulk-delete-users
python3 -m pip install -r requirements.txt
```

### 2. Configure `.env`

`.env` is pre-configured (and gitignored). Reference template in `.env.example`:

```env
WP_SITE_URL=https://your-wordpress-site.com
WP_USERNAME=your_wp_username
WP_APP_PASSWORD=your_wp_application_password
```

---

## 📄 CSV Format

Your CSV should include a `user_id` (or `id`) column:

```csv
user_id,username,email,roles
101,spamuser1,spam1@example.com,subscriber
102,spamuser2,spam2@example.com,subscriber
```

---

## 🚀 Run the Script

### Step 1: Export users to review & filter spam

```bash
python3 src/wp_user_deleter.py --export users.csv --role subscriber --workers 10
```

Review `users.csv` and keep only the spam user rows you want to delete (for example, save them as `spam_users.csv`).

### Step 2: Dry run (recommended)

```bash
python3 src/wp_user_deleter.py --csv spam_users.csv --workers 10 --dry-run
```

### Step 3: Delete spam users in bulk (multithreaded)

```bash
python3 src/wp_user_deleter.py --csv spam_users.csv --workers 10 --retries 3
```

- `--reassign <user_id>` is optional (defaults to the authenticated user's ID, which is also protected from deletion).
- `--workers` sets thread pool concurrency (default: `10`).
- `--retries` sets retry attempts per user on `429`/`5xx`/network errors (default: `3`). Any remaining failures are saved to `logs/failed_<timestamp>.csv` so you can re-run `--csv` on just those IDs.
- Logs are saved daily in `logs/YYYY-MM-DD.log`.
