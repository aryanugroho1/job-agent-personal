import os
from pathlib import Path
from datetime import date, datetime, timezone
import gspread
from google.oauth2.service_account import Credentials

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive"
]

COLUMNS = [
    "timestamp", "platform", "job_id", "company", "role_title", "location",
    "target_timezone", "scheduled_utc", "applicant_count", "match_score",
    "pdf_path", "status", "applied_at", "notes"
]

class SheetsTracker:
    def __init__(self, credentials_path: str | None = None, spreadsheet_id: str | None = None):
        self.creds_path = credentials_path or os.getenv("GOOGLE_SHEETS_CREDENTIALS_FILE", "config/service_account.json")
        self.spreadsheet_id = spreadsheet_id or os.getenv("GOOGLE_SHEETS_SPREADSHEET_ID")
        self.client = None
        self.sheet = None

    def connect(self):
        if not self.spreadsheet_id:
            print("[SheetsTracker Warning] GOOGLE_SHEETS_SPREADSHEET_ID not set. Running in local dummy mode.")
            return False

        if not Path(self.creds_path).exists():
            print(f"[SheetsTracker Warning] Service account credentials '{self.creds_path}' not found.")
            return False

        try:
            creds = Credentials.from_service_account_file(self.creds_path, scopes=SCOPES)
            self.client = gspread.authorize(creds)
            spreadsheet = self.client.open_by_key(self.spreadsheet_id)
            self.sheet = spreadsheet.sheet1
            
            # Check headers
            existing = self.sheet.row_values(1)
            if not existing:
                self.sheet.append_row(COLUMNS)
            return True
        except Exception as e:
            print(f"[SheetsTracker Error] Google Sheets connection error: {e}")
            return False

    def append_job(self, job_record: dict) -> bool:
        """
        Appends a new job record with its initial status.
        """
        if not self.sheet and not self.connect():
            # Dummy log to stdout if sheets not configured
            print(f"[SheetsTracker Local] Record appended: {job_record.get('job_id')} - {job_record.get('company')} ({job_record.get('status')})")
            return True

        row = [
            job_record.get("timestamp", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")),
            job_record.get("platform", ""),
            job_record.get("job_id", ""),
            job_record.get("company", ""),
            job_record.get("role_title", ""),
            job_record.get("location", ""),
            job_record.get("target_timezone", ""),
            job_record.get("scheduled_utc", ""),
            job_record.get("applicant_count", 0),
            job_record.get("match_score", 0),
            job_record.get("pdf_path", ""),
            job_record.get("status", "QUEUED"),
            job_record.get("applied_at", ""),
            job_record.get("notes", "")
        ]

        try:
            self.sheet.append_row(row)
            return True
        except Exception as e:
            print(f"[SheetsTracker Error] Append failed: {e}")
            return False

    def get_queued_jobs(self, platform: str | None = None) -> list[dict]:
        """
        Retrieves all jobs with status == 'QUEUED', optionally filtered by platform.
        """
        return self.get_pending_jobs(
            platform=platform,
            include_auth=False,
            include_manual=False,
            include_queued=True,
        )

    def get_manual_review_jobs(self, platform: str | None = None) -> list[dict]:
        """
        Retrieves all jobs with status == 'MANUAL_REVIEW', optionally filtered by platform.
        """
        return self.get_pending_jobs(
            platform=platform,
            include_auth=False,
            include_manual=True,
            include_queued=False,
        )

    def get_pending_jobs(self, platform: str | None = None, include_auth: bool = True, include_manual: bool = True, include_queued: bool = True) -> list[dict]:
        """
        Retrieves all pending/actionable jobs, optionally filtered by platform.
        """
        if not self.sheet and not self.connect():
            return []

        target_statuses = set()
        if include_queued:
            target_statuses.add("QUEUED")
        if include_auth:
            target_statuses.add("AUTH_REQUIRED")
        if include_manual:
            target_statuses.add("MANUAL_REVIEW")

        target_platform = platform.strip().lower() if platform else None
        if target_platform == "all":
            target_platform = None

        try:
            records = self.sheet.get_all_records()
            pending = []
            for idx, r in enumerate(records, start=2):
                st = str(r.get("status", "")).strip()
                plat = str(r.get("platform", "")).strip().lower()
                if st in target_statuses:
                    if target_platform and plat != target_platform:
                        continue
                    r["_row_number"] = idx
                    pending.append(r)
            return pending
        except Exception as e:
            print(f"[SheetsTracker Error] Failed reading pending jobs: {e}")
            return []

    def get_job_by_row(self, row_number: int) -> dict | None:
        """
        Retrieves a single job record by its row number in the sheet.
        """
        if not self.sheet and not self.connect():
            return None

        try:
            row_vals = self.sheet.row_values(row_number)
            if not row_vals:
                return None
            headers = self.sheet.row_values(1)
            record = dict(zip(headers, row_vals))
            record["_row_number"] = row_number
            return record
        except Exception as e:
            print(f"[SheetsTracker Error] Failed reading row {row_number}: {e}")
            return None

    def update_job_status(self, row_number: int, status: str, notes: str = "", applied_at: str = ""):
        """
        Updates the status, applied_at, and notes columns for a specific row.
        """
        if not self.sheet and not self.connect():
            print(f"[SheetsTracker Local] Row {row_number} status updated to {status}")
            return True

        try:
            # Column 12: status, Column 13: applied_at, Column 14: notes
            self.sheet.update_cell(row_number, 12, status)
            if applied_at:
                self.sheet.update_cell(row_number, 13, applied_at)
            if notes:
                self.sheet.update_cell(row_number, 14, notes)
            return True
        except Exception as e:
            print(f"[SheetsTracker Error] Update cell failed: {e}")
            return False

    @staticmethod
    def _parse_utc_date(raw_value) -> date | None:
        text = str(raw_value or "").strip()
        if not text:
            return None
        iso_candidate = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        try:
            dt = datetime.fromisoformat(iso_candidate)
            if dt.tzinfo is not None:
                dt = dt.astimezone(timezone.utc)
            return dt.date()
        except ValueError:
            pass
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S", "%Y-%m-%d", "%Y/%m/%d"):
            try:
                return datetime.strptime(text, fmt).date()
            except ValueError:
                continue
        return None

    def get_today_applied_count(self, now_utc: datetime | None = None) -> int:
        """
        Returns the count of applications whose applied_at timestamp falls on today's UTC date.
        """
        if not self.sheet and not self.connect():
            return 0

        if now_utc is None:
            now_utc = datetime.now(timezone.utc)
        elif now_utc.tzinfo is not None:
            now_utc = now_utc.astimezone(timezone.utc)
        today_utc = now_utc.date()

        try:
            records = self.sheet.get_all_records()
            count = 0
            for r in records:
                applied_date = self._parse_utc_date(r.get("applied_at"))
                if applied_date == today_utc:
                    count += 1
            return count
        except Exception as e:
            print(f"[SheetsTracker Error] Failed counting today's applications: {e}")
            return 0

    def get_active_google_applications_count(self) -> int:
        """
        Returns the count of currently active Google applications (APPLIED / ACTIVE).
        """
        if not self.sheet and not self.connect():
            return 0

        try:
            records = self.sheet.get_all_records()
            count = 0
            for r in records:
                plat = str(r.get("platform", "")).strip().lower()
                status = str(r.get("status", "")).strip().upper()
                if plat == "google" and status in ["APPLIED", "ACTIVE", "SUBMITTED"]:
                    count += 1
            return count
        except Exception as e:
            print(f"[SheetsTracker Error] Failed counting active Google applications: {e}")
            return 0

    def get_active_google_jobs(self) -> list[dict]:
        """
        Returns all currently active Google jobs.
        """
        if not self.sheet and not self.connect():
            return []

        try:
            records = self.sheet.get_all_records()
            active = []
            for idx, r in enumerate(records, start=2):
                plat = str(r.get("platform", "")).strip().lower()
                status = str(r.get("status", "")).strip().upper()
                if plat == "google" and status in ["APPLIED", "ACTIVE", "SUBMITTED"]:
                    r["_row_number"] = idx
                    active.append(r)
            return active
        except Exception as e:
            print(f"[SheetsTracker Error] Failed reading active Google jobs: {e}")
            return []

    def get_google_backlog_jobs(self, limit: int = 3) -> list[dict]:
        """
        Returns highest-scoring Google jobs currently held in BACKLOG_RANKED or MANUAL_REVIEW.
        """
        if not self.sheet and not self.connect():
            return []

        try:
            records = self.sheet.get_all_records()
            backlog = []
            for idx, r in enumerate(records, start=2):
                plat = str(r.get("platform", "")).strip().lower()
                status = str(r.get("status", "")).strip().upper()
                if plat == "google" and status in ["BACKLOG_RANKED", "MANUAL_REVIEW"]:
                    r["_row_number"] = idx
                    try:
                        r["match_score"] = int(r.get("match_score", 0))
                    except Exception:
                        r["match_score"] = 0
                    backlog.append(r)
            backlog.sort(key=lambda x: x["match_score"], reverse=True)
            return backlog[:limit]
        except Exception as e:
            print(f"[SheetsTracker Error] Failed reading Google backlog: {e}")
            return []

