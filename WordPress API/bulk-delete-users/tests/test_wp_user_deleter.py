import csv
import os
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

# Allow running tests even before `pip install -r requirements.txt`.
if "requests" not in sys.modules:
    requests_stub = types.ModuleType("requests")
    requests_stub.Session = MagicMock
    sys.modules["requests"] = requests_stub

if "dotenv" not in sys.modules:
    dotenv_stub = types.ModuleType("dotenv")
    dotenv_stub.load_dotenv = lambda *args, **kwargs: False
    sys.modules["dotenv"] = dotenv_stub

SRC_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import utils
import wp_user_deleter


class TestBulkUserDeleter(unittest.TestCase):
    def test_load_user_ids_from_csv_dedupes_and_skips_blanks(self):
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".csv", delete=False, encoding="utf-8"
        ) as tmp:
            tmp.write("user_id,email\n10,a@x.com\n\n20,b@x.com\n10,a@x.com\n")
            path = tmp.name

        try:
            self.assertEqual(utils.load_user_ids_from_csv(path), [10, 20])
        finally:
            os.remove(path)

    def test_load_user_ids_rejects_invalid_id(self):
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".csv", delete=False, encoding="utf-8"
        ) as tmp:
            tmp.write("id\nabc\n")
            path = tmp.name

        try:
            with self.assertRaises(ValueError):
                utils.load_user_ids_from_csv(path)
        finally:
            os.remove(path)

    def test_process_csv_multithreaded_delete_and_protection(self):
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".csv", delete=False, encoding="utf-8"
        ) as tmp:
            tmp.write("user_id\n1\n101\n102\n103\n")
            csv_path = tmp.name

        def fake_delete(url, params=None, timeout=None):
            resp = MagicMock()
            if url.endswith("/103"):
                resp.status_code = 404
                resp.json.return_value = {"message": "Invalid user ID."}
            else:
                resp.status_code = 200
            return resp

        fake_session = MagicMock()
        fake_me_resp = MagicMock()
        fake_me_resp.json.return_value = {"id": 1}
        fake_session.get.return_value = fake_me_resp
        fake_session.delete.side_effect = fake_delete

        try:
            with patch.object(wp_user_deleter, "get_session", return_value=fake_session), patch.object(
                wp_user_deleter, "write_failed_csv", return_value="logs/failed_test.csv"
            ) as mock_write_failed:
                counts = wp_user_deleter.process_csv(
                    "https://example.com",
                    ("admin", "pass"),
                    csv_path,
                    workers=4,
                    dry_run=False,
                )

            self.assertEqual(counts, {"deleted": 2, "skipped": 1, "failed": 1})
            mock_write_failed.assert_called_once_with([(103, "404: Invalid user ID.")])
            called_urls = sorted(
                call.args[0] for call in fake_session.delete.call_args_list
            )
            self.assertEqual(
                called_urls,
                [
                    "https://example.com/wp-json/wp/v2/users/101",
                    "https://example.com/wp-json/wp/v2/users/102",
                    "https://example.com/wp-json/wp/v2/users/103",
                ],
            )
            for call in fake_session.delete.call_args_list:
                self.assertEqual(
                    call.kwargs["params"], {"force": "true", "reassign": 1}
                )
        finally:
            os.remove(csv_path)

    def test_process_csv_dry_run_makes_no_delete_calls(self):
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".csv", delete=False, encoding="utf-8"
        ) as tmp:
            tmp.write("user_id\n101\n102\n")
            csv_path = tmp.name

        fake_session = MagicMock()
        fake_me_resp = MagicMock()
        fake_me_resp.json.return_value = {"id": 1}
        fake_session.get.return_value = fake_me_resp

        try:
            with patch.object(wp_user_deleter, "get_session", return_value=fake_session):
                counts = wp_user_deleter.process_csv(
                    "https://example.com",
                    ("admin", "pass"),
                    csv_path,
                    workers=2,
                    dry_run=True,
                )

            self.assertEqual(counts, {"deleted": 2, "skipped": 0, "failed": 0})
            fake_session.delete.assert_not_called()
        finally:
            os.remove(csv_path)

    def test_export_users_fetches_all_pages(self):
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".csv", delete=False, encoding="utf-8"
        ) as tmp:
            out_csv = tmp.name

        def fake_get(url, params=None, timeout=None):
            page = params["page"]
            resp = MagicMock()
            resp.headers = {"X-WP-TotalPages": "2"}
            if page == 1:
                resp.json.return_value = [
                    {"id": 10, "username": "u10", "email": "u10@x.com", "roles": ["subscriber"]}
                ]
            else:
                resp.json.return_value = [
                    {"id": 20, "username": "u20", "email": "u20@x.com", "roles": ["subscriber"]}
                ]
            return resp

        fake_session = MagicMock()
        fake_session.get.side_effect = fake_get

        try:
            with patch.object(wp_user_deleter, "get_session", return_value=fake_session):
                total = wp_user_deleter.export_users(
                    "https://example.com", ("admin", "pass"), out_csv, workers=2
                )

            self.assertEqual(total, 2)
            with open(out_csv, mode="r", encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual([r["user_id"] for r in rows], ["10", "20"])
        finally:
            os.remove(out_csv)

    def test_delete_user_retries_transient_503_then_succeeds(self):
        resp_503 = MagicMock(status_code=503, text="Busy")
        resp_503.json.side_effect = ValueError("not json")
        resp_200 = MagicMock(status_code=200)

        fake_session = MagicMock()
        fake_session.delete.side_effect = [resp_503, resp_200]

        with patch.object(wp_user_deleter, "get_session", return_value=fake_session), patch.object(
            wp_user_deleter.time, "sleep"
        ):
            uid, status, detail = wp_user_deleter.delete_user(
                "https://example.com",
                ("admin", "pass"),
                555,
                1,
                {1},
                dry_run=False,
                retries=2,
            )

        self.assertEqual((uid, status, detail), (555, "deleted", "ok"))
        self.assertEqual(fake_session.delete.call_count, 2)


if __name__ == "__main__":
    unittest.main()
