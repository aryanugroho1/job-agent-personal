import types
import unittest
from datetime import datetime, timezone

from agents.sheets_tracker import SheetsTracker
from run_queue_worker import select_due_jobs


class FakeWorksheet:
    def __init__(self, records: list[dict]):
        self._records = records

    def get_all_records(self) -> list[dict]:
        # Return fresh copies so _row_number mutations don't leak across calls
        return [dict(r) for r in self._records]

    def row_values(self, row_number: int) -> list[str]:
        if row_number == 1:
            return ["platform", "job_id", "status", "scheduled_utc"]
        idx = row_number - 2
        if 0 <= idx < len(self._records):
            rec = self._records[idx]
            return [
                str(rec.get("platform", "")),
                str(rec.get("job_id", "")),
                str(rec.get("status", "")),
                str(rec.get("scheduled_utc", "")),
            ]
        return []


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


class TestQueueSelection(unittest.TestCase):
    def test_now_filters_platform_before_limit(self):
        # 25 LinkedIn QUEUED rows followed by 5 Google QUEUED rows
        records = [
            {"platform": "LinkedIn", "job_id": f"li-{i}", "status": "QUEUED"}
            for i in range(25)
        ] + [
            {"platform": "Google", "job_id": f"goog-{i}", "status": "QUEUED"}
            for i in range(5)
        ]
        tracker = make_tracker(records)

        due = select_due_jobs(tracker, make_args(now=True, platform="google", limit=20))
        self.assertEqual([j["job_id"] for j in due], [f"goog-{i}" for i in range(5)])
        self.assertEqual([j["_row_number"] for j in due], [27, 28, 29, 30, 31])

    def test_now_respects_limit_after_platform_filter(self):
        records = [
            {"platform": "LinkedIn", "job_id": f"li-{i}", "status": "QUEUED"}
            for i in range(25)
        ] + [
            {"platform": "Google", "job_id": f"goog-{i}", "status": "QUEUED"}
            for i in range(5)
        ]
        tracker = make_tracker(records)

        due = select_due_jobs(tracker, make_args(now=True, platform="google", limit=3))
        self.assertEqual([j["job_id"] for j in due], ["goog-0", "goog-1", "goog-2"])

    def test_retry_manual_filters_platform_before_limit(self):
        records = [
            {"platform": "LinkedIn", "job_id": f"li-{i}", "status": "MANUAL_REVIEW"}
            for i in range(25)
        ] + [
            {"platform": "Google", "job_id": f"goog-{i}", "status": "MANUAL_REVIEW"}
            for i in range(4)
        ]
        tracker = make_tracker(records)

        due = select_due_jobs(tracker, make_args(retry_manual=True, platform="google", limit=20))
        self.assertEqual([j["job_id"] for j in due], [f"goog-{i}" for i in range(4)])

    def test_retry_auth_filters_platform_before_limit(self):
        records = [
            {"platform": "LinkedIn", "job_id": f"li-{i}", "status": "AUTH_REQUIRED"}
            for i in range(25)
        ] + [
            {"platform": "Google", "job_id": f"goog-{i}", "status": "AUTH_REQUIRED"}
            for i in range(4)
        ]
        tracker = make_tracker(records)

        due = select_due_jobs(tracker, make_args(retry_auth=True, platform="google", limit=2))
        self.assertEqual([j["job_id"] for j in due], ["goog-0", "goog-1"])

    def test_defensive_filter_when_tracker_returns_unfiltered_rows(self):
        class UnfilteredTracker:
            def get_queued_jobs(self, platform=None):
                return [
                    {"platform": "LinkedIn", "job_id": f"li-{i}", "status": "QUEUED"}
                    for i in range(25)
                ] + [
                    {"platform": "Google", "job_id": f"goog-{i}", "status": "QUEUED"}
                    for i in range(3)
                ]

        due = select_due_jobs(UnfilteredTracker(), make_args(now=True, platform="google", limit=2))
        self.assertEqual([j["job_id"] for j in due], ["goog-0", "goog-1"])

    def test_whitespace_and_case_normalization(self):
        records = [
            {"platform": " Google ", "job_id": "goog-1", "status": " QUEUED "},
            {"platform": "LINKEDIN", "job_id": "li-1", "status": "QUEUED"},
        ]
        tracker = make_tracker(records)

        due = select_due_jobs(tracker, make_args(now=True, platform=" GOOGLE ", limit=5))
        self.assertEqual([j["job_id"] for j in due], ["goog-1"])

        all_due = select_due_jobs(tracker, make_args(now=True, platform="ALL", limit=5))
        self.assertEqual([j["job_id"] for j in all_due], ["goog-1", "li-1"])

    def test_amazon_explicit_modes_not_overridden_by_all_pending(self):
        records = [
            {"platform": "Amazon", "job_id": "amz-q", "status": "QUEUED"},
            {"platform": "Amazon", "job_id": "amz-m", "status": "MANUAL_REVIEW"},
            {"platform": "Amazon", "job_id": "amz-a", "status": "AUTH_REQUIRED"},
        ]
        tracker = make_tracker(records)

        # Default --platform amazon still includes all pending statuses
        default_amz = select_due_jobs(tracker, make_args(platform="amazon", limit=10))
        self.assertEqual([j["job_id"] for j in default_amz], ["amz-q", "amz-m", "amz-a"])

        # Explicit --now / --retry-manual / --retry-auth are honored for Amazon too
        now_amz = select_due_jobs(tracker, make_args(now=True, platform="amazon", limit=10))
        self.assertEqual([j["job_id"] for j in now_amz], ["amz-q"])

        manual_amz = select_due_jobs(tracker, make_args(retry_manual=True, platform="amazon", limit=10))
        self.assertEqual([j["job_id"] for j in manual_amz], ["amz-m"])

        auth_amz = select_due_jobs(tracker, make_args(retry_auth=True, platform="amazon", limit=10))
        self.assertEqual([j["job_id"] for j in auth_amz], ["amz-a"])

    def test_scheduled_mode_filters_by_platform_and_due_time(self):
        now = datetime(2026, 12, 6, 10, 0, 0, tzinfo=timezone.utc)
        records = [
            {"platform": "LinkedIn", "job_id": "li-due", "status": "QUEUED", "scheduled_utc": "2026-12-06 09:00:00"},
            {"platform": "Google", "job_id": "goog-due", "status": "QUEUED", "scheduled_utc": "2026-12-06 09:30:00"},
            {"platform": "Google", "job_id": "goog-future", "status": "QUEUED", "scheduled_utc": "2026-12-06 11:00:00"},
            {"platform": "Google", "job_id": "goog-bad", "status": "QUEUED", "scheduled_utc": "not-a-date"},
        ]
        tracker = make_tracker(records)

        due = select_due_jobs(tracker, make_args(platform="google"), now_utc=now)
        self.assertEqual([j["job_id"] for j in due], ["goog-due"])

    def test_single_row_and_zero_or_negative_limit(self):
        records = [
            {"platform": "Google", "job_id": "goog-1", "status": "QUEUED", "scheduled_utc": ""},
            {"platform": "LinkedIn", "job_id": "li-2", "status": "QUEUED", "scheduled_utc": ""},
        ]
        tracker = make_tracker(records)

        single = select_due_jobs(tracker, make_args(row=2, limit=0))
        self.assertEqual([j["job_id"] for j in single], ["goog-1"])

        missing = select_due_jobs(tracker, make_args(row=99))
        self.assertEqual(missing, [])

        zero_lim = select_due_jobs(tracker, make_args(now=True, platform="google", limit=0))
        self.assertEqual(zero_lim, [])

        neg_lim = select_due_jobs(tracker, make_args(now=True, platform="google", limit=-5))
        self.assertEqual(neg_lim, [])


if __name__ == "__main__":
    unittest.main()
