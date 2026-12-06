import types
import unittest
from datetime import datetime, timezone

from agents.sheets_tracker import SheetsTracker
from run_queue_worker import compute_run_limit, select_due_jobs


class FakeWorksheet:
    def __init__(self, records: list[dict]):
        self._records = records

    def get_all_records(self) -> list[dict]:
        return [dict(r) for r in self._records]


def make_tracker(records: list[dict]) -> SheetsTracker:
    tracker = SheetsTracker()
    tracker.sheet = FakeWorksheet(records)
    return tracker


def make_args(
    *,
    now: bool = False,
    limit: int = 20,
    row: int | None = None,
    retry_manual: bool = False,
    retry_auth: bool = False,
    all_pending: bool = False,
    platform: str = "all",
):
    return types.SimpleNamespace(
        now=now,
        limit=limit,
        row=row,
        retry_manual=retry_manual,
        retry_auth=retry_auth,
        all_pending=all_pending,
        platform=platform,
    )


class TestDailyApplicationLimit(unittest.TestCase):
    def test_get_today_applied_count_formats_and_utc_boundaries(self):
        now = datetime(2026, 12, 6, 14, 0, 0, tzinfo=timezone.utc)
        records = [
            # Counts (today UTC)
            {"status": "APPLIED", "applied_at": "2026-12-06 00:00:01"},
            {"status": "ACTIVE", "applied_at": "2026-12-06 9:05:00"},
            {"status": "APPLIED", "applied_at": "2026-12-06T12:30:00Z"},
            {"status": "SUBMITTED", "applied_at": "2026/12/06 08:15:00"},
            {"status": "APPLIED", "applied_at": "2026-12-05T20:00:00-05:00"},  # = 2026-12-06 01:00 UTC
            # Does NOT count
            {"status": "APPLIED", "applied_at": "2026-12-05 23:59:59"},  # yesterday UTC
            {"status": "APPLIED", "applied_at": "2026-12-06T23:30:00-05:00"},  # = 2026-12-07 04:30 UTC
            {"status": "QUEUED", "applied_at": ""},
            {"status": "MANUAL_REVIEW", "applied_at": "not-a-timestamp"},
        ]
        tracker = make_tracker(records)
        self.assertEqual(tracker.get_today_applied_count(now_utc=now), 5)

    def test_compute_run_limit_enforces_remaining_daily_budget(self):
        self.assertEqual(compute_run_limit(make_args(limit=20), applied_today=0, daily_cap=20), 20)
        self.assertEqual(compute_run_limit(make_args(limit=20), applied_today=14, daily_cap=20), 6)
        self.assertEqual(compute_run_limit(make_args(limit=3), applied_today=14, daily_cap=20), 3)
        self.assertEqual(compute_run_limit(make_args(limit=50), applied_today=14, daily_cap=20), 6)
        self.assertEqual(compute_run_limit(make_args(limit=20), applied_today=20, daily_cap=20), 0)
        self.assertEqual(compute_run_limit(make_args(limit=20), applied_today=25, daily_cap=20), 0)
        self.assertEqual(compute_run_limit(make_args(limit=20), applied_today=7, daily_cap=10), 3)

    def test_single_row_mode_allowed_for_manual_verification(self):
        self.assertEqual(compute_run_limit(make_args(row=42, limit=20), applied_today=20, daily_cap=20), 1)

    def test_hourly_backlog_respects_remaining_daily_budget(self):
        now = datetime(2026, 12, 6, 15, 0, 0, tzinfo=timezone.utc)
        # 17 already applied earlier today + 10 queued jobs waiting
        records = [
            {"platform": "LinkedIn", "job_id": f"done-{i}", "status": "APPLIED", "applied_at": "2026-12-06 08:00:00"}
            for i in range(17)
        ] + [
            {"platform": "LinkedIn", "job_id": f"q-{i}", "status": "QUEUED", "applied_at": ""}
            for i in range(10)
        ]
        tracker = make_tracker(records)

        applied_today = tracker.get_today_applied_count(now_utc=now)
        self.assertEqual(applied_today, 17)

        args = make_args(now=True, limit=20)
        run_limit = compute_run_limit(args, applied_today=applied_today, daily_cap=20)
        self.assertEqual(run_limit, 3)

        due = select_due_jobs(tracker, args, now_utc=now, max_limit=run_limit)
        self.assertEqual([j["job_id"] for j in due], ["q-0", "q-1", "q-2"])


if __name__ == "__main__":
    unittest.main()
