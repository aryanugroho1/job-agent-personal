"""
run_queue_worker.py
Phase 2: Precision Hourly Worker.
Checks Google Sheets for 'QUEUED' jobs whose scheduled_utc <= now(UTC).
Enforces max 20 applications/day guardrail and human anti-bot jitter.
"""
import sys
import os
from pathlib import Path
from datetime import datetime, timezone
import yaml
from playwright.sync_api import sync_playwright

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

from agents.crypto_env import load_encrypted_env
from agents.auth_manager import AuthManager
from agents.sheets_tracker import SheetsTracker
from agents.applier import EasyApplyRunner
from agents.amazon_applier import AmazonApplier
from agents.google_applier import GoogleApplier
from agents.notifier import send_alert

MAX_DAILY_APPLICATIONS = 20

_AMAZON_URL_CACHE = {}

def resolve_amazon_apply_url(job_id_clean: str, raw_url: str = "") -> str:
    """Ensures Amazon application uses the valid numeric id_icims requisition ID instead of UUID."""
    global _AMAZON_URL_CACHE
    if not job_id_clean.isdigit():
        if not _AMAZON_URL_CACHE:
            try:
                from agents.amazon_scraper import AmazonScraper
                scraper = AmazonScraper()
                scraped = scraper.scrape_jobs(
                    keywords=['Solutions Architect', 'Cloud Architect', 'Data Engineer', 'Telecom', 'Network'],
                    countries=['JPN', 'SGP', 'GBR'],
                    limit_per_query=20
                )
                _AMAZON_URL_CACHE = {s['job_id'].replace('amz-', ''): s['apply_url'] for s in scraped}
            except Exception as e:
                print(f"[Worker Warning] Could not pre-fetch Amazon URL mapping: {e}")
        if job_id_clean in _AMAZON_URL_CACHE:
            return _AMAZON_URL_CACHE[job_id_clean]

    if raw_url and "account.amazon.jobs" in raw_url:
        return raw_url
    return f"https://account.amazon.jobs/jobs/{job_id_clean}/apply"

def compute_run_limit(args, applied_today: int, daily_cap: int = MAX_DAILY_APPLICATIONS) -> int:
    """
    Computes the remaining application budget for this run so total daily
    submissions (UTC) never exceed daily_cap across hourly worker invocations.
    """
    remaining_budget = max(0, daily_cap - max(0, applied_today))
    if getattr(args, "row", None):
        return 1
    requested_limit = max(0, args.limit) if args.limit is not None else remaining_budget
    return min(requested_limit, remaining_budget)


def select_due_jobs(
    sheets: SheetsTracker,
    args,
    now_utc: datetime | None = None,
    max_limit: int | None = None,
) -> list[dict]:
    """
    Selects eligible jobs from Google Sheets based on CLI flags.
    Always applies the --platform filter BEFORE slicing with [:args.limit].
    """
    if now_utc is None:
        now_utc = datetime.now(timezone.utc)

    raw_platform = (getattr(args, "platform", None) or "all").strip()
    target_platform = None if raw_platform.lower() == "all" else raw_platform.lower()

    due_jobs = []
    apply_limit_slice = True

    if args.row:
        single_job = sheets.get_job_by_row(args.row)
        if not single_job:
            print(f"❌ Could not find valid record at Row #{args.row}")
            return []
        due_jobs = [single_job]
        apply_limit_slice = False
    elif args.all_pending or (
        target_platform == "amazon"
        and not (args.retry_manual or args.retry_auth or args.now)
    ):
        due_jobs = sheets.get_pending_jobs(
            platform=target_platform,
            include_auth=True,
            include_manual=True,
            include_queued=True,
        )
    elif args.retry_manual:
        due_jobs = sheets.get_manual_review_jobs(platform=target_platform)
    elif args.retry_auth:
        due_jobs = sheets.get_pending_jobs(
            platform=target_platform,
            include_auth=True,
            include_manual=False,
            include_queued=False,
        )
    elif args.now:
        due_jobs = sheets.get_queued_jobs(platform=target_platform)
    else:
        queued_jobs = sheets.get_queued_jobs(platform=target_platform)
        for job in queued_jobs:
            sched_str = job.get("scheduled_utc")
            if not sched_str:
                continue
            try:
                sched_dt = datetime.strptime(str(sched_str), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                if sched_dt <= now_utc:
                    due_jobs.append(job)
            except Exception as e:
                print(f"[Worker Warning] Could not parse scheduled_utc '{sched_str}': {e}")
        apply_limit_slice = False

    # Filter by platform before slicing to --limit (defensive safeguard)
    if target_platform:
        due_jobs = [
            j for j in due_jobs
            if str(j.get("platform", "")).strip().lower() == target_platform
        ]

    slice_limit = args.limit if max_limit is None else max_limit
    if apply_limit_slice and slice_limit is not None:
        due_jobs = due_jobs[:max(0, slice_limit)]

    return due_jobs


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Queue Worker for Automated Job Applications")
    parser.add_argument("--now", "--force", action="store_true", help="Apply immediately to QUEUED jobs without waiting for scheduled_utc")
    parser.add_argument("--limit", type=int, default=MAX_DAILY_APPLICATIONS, help="Max applications to process in this run")
    parser.add_argument("--row", type=int, help="Apply directly to a specific row number in Google Sheets for instant verification")
    parser.add_argument("--retry-manual", action="store_true", help="Retry applying to jobs currently marked as MANUAL_REVIEW")
    parser.add_argument("--retry-auth", action="store_true", help="Retry applying to jobs marked as AUTH_REQUIRED")
    parser.add_argument("--all-pending", action="store_true", help="Include all QUEUED, MANUAL_REVIEW, and AUTH_REQUIRED jobs")
    parser.add_argument("--platform", type=str, default="all", help="Target platform (amazon, google, linkedin, indeed, all)")
    parser.add_argument("--auto-submit", action="store_true", help="Enable automatic submission for Amazon instead of co-pilot review")
    args = parser.parse_args()

    print("=" * 60)
    print(f"⏰ [Phase 2: Queue Worker Running] {datetime.now(timezone.utc).isoformat()}")
    if args.row:
        print(f"🎯 [SINGLE ROW TEST MODE] Targeting Row #{args.row}")
    elif args.all_pending:
        print(f"⚡ [ALL PENDING MODE] Targeting all pending jobs (Platform: {args.platform})")
    elif args.retry_manual:
        print(f"🔄 [RETRY MANUAL MODE] Targeting jobs marked as MANUAL_REVIEW (Platform: {args.platform})")
    elif args.retry_auth:
        print(f"🔑 [RETRY AUTH MODE] Targeting jobs marked as AUTH_REQUIRED (Platform: {args.platform})")
    elif args.now:
        print(f"⚡ [IMMEDIATE MODE ENABLED] Bypassing scheduled_utc filter (Platform: {args.platform}).")
    elif args.platform.strip().lower() == "amazon":
        print(f"⚡ [ALL PENDING MODE] Targeting all pending jobs (Platform: {args.platform})")
    print("=" * 60)

    # 1. Load decrypted env in RAM & Config
    load_encrypted_env()
    with open("config/settings.yaml", "r") as f:
        settings = yaml.safe_load(f)

    # 2. Query Google Sheets queue & enforce daily UTC application budget
    sheets = SheetsTracker()
    now_utc = datetime.now(timezone.utc)

    daily_cap = int(settings.get("safety", {}).get("max_daily_applications", MAX_DAILY_APPLICATIONS))
    applied_today = sheets.get_today_applied_count(now_utc=now_utc)
    remaining_daily_budget = max(0, daily_cap - applied_today)
    max_exec_limit = compute_run_limit(args, applied_today=applied_today, daily_cap=daily_cap)

    print(f"📊 Daily budget (UTC): {applied_today}/{daily_cap} applied today | {remaining_daily_budget} remaining.")
    if args.row and remaining_daily_budget == 0:
        print(f"⚠️ Daily cap ({daily_cap}) already reached today, proceeding only because --row #{args.row} was explicitly specified.")
    elif max_exec_limit <= 0:
        print(f"🛑 Daily application cap reached ({applied_today}/{daily_cap} applied today UTC). Exiting clean.")
        return

    # Select target jobs (filtered by platform before applying remaining budget)
    due_jobs = select_due_jobs(sheets, args, now_utc=now_utc, max_limit=max_exec_limit)

    if not due_jobs:
        print("💤 No queued or eligible jobs due for execution. Exiting clean.")
        return

    print(f"🎯 Found {len(due_jobs)} jobs ready for application (run limit: {max_exec_limit}).")

    # 3. Process jobs with Playwright (1 tab sequentially)
    with sync_playwright() as p:
        applied_count = 0
        browser = p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"]
        )
        # Setup session state & cookies
        li_state = "config/linkedin_state.json" if Path("config/linkedin_state.json").exists() else None
        context = browser.new_context(
            storage_state=li_state,
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        )
        context.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")

        if not li_state:
            li_auth = AuthManager("linkedin")
            li_auth.load_cookies(context)

        in_auth = AuthManager("indeed")
        in_auth.load_cookies(context)

        amz_auth = AuthManager("amazon")
        amz_auth.load_cookies(context)

        goog_auth = AuthManager("google")
        goog_auth.load_cookies(context)

        applier = EasyApplyRunner(context)
        amazon_applier = AmazonApplier(context, auto_submit=args.auto_submit)
        google_applier = GoogleApplier(context, auto_submit=args.auto_submit)

        for job in due_jobs:
            if applied_count >= max_exec_limit:
                print(f"🛑 Execution limit of {max_exec_limit} applications reached ({applied_today + applied_count}/{daily_cap} today UTC). Stopping run.")
                break

            platform = str(job.get("platform", "LinkedIn")).lower()
            role = job.get("role_title", "")
            company = job.get("company", "")
            pdf_path = job.get("pdf_path", "")
            
            job_id_clean = str(job.get("job_id", "")).replace("li-", "").replace("in-", "").replace("amz-", "").replace("goog-", "")
            raw_url = str(job.get("url") or "")
            if platform == "linkedin":
                if not raw_url or "/jobs/search" in raw_url:
                    job_url = f"https://www.linkedin.com/jobs/view/{job_id_clean}/"
                else:
                    job_url = raw_url
            elif platform == "amazon":
                job_url = resolve_amazon_apply_url(job_id_clean, str(job.get("apply_url") or job.get("url") or ""))
            elif platform == "google":
                job_url = str(job.get("apply_url") or job.get("url") or f"https://www.google.com/about/careers/applications/jobs/results/{job_id_clean}")
            else:
                loc_lower = str(job.get("location", "")).lower()
                base_indeed = "https://jp.indeed.com" if any(k in loc_lower for k in ["japan", "tokyo", "osaka"]) else "https://www.indeed.com"
                if not raw_url or "/jobs?" in raw_url:
                    job_url = f"{base_indeed}/viewjob?jk={job_id_clean}"
                else:
                    job_url = raw_url

            row_num = job.get("_row_number", 0)

            print(f"\n💼 Applying for '{role}' at '{company}' ({platform.upper()})...")

            if platform == "linkedin":
                result = applier.apply_linkedin(
                    job_url=job_url,
                    pdf_path=pdf_path,
                    role_title=role,
                    company=company
                )
            elif platform == "indeed":
                result = applier.apply_indeed(
                    job_url=job_url,
                    pdf_path=pdf_path,
                    role_title=role,
                    company=company
                )
            elif platform == "amazon":
                result = amazon_applier.apply_amazon(
                    job_url=job_url,
                    pdf_path=pdf_path,
                    role_title=role,
                    company=company,
                    location=job.get("location", "Tokyo, Japan")
                )
            elif platform == "google":
                goog_cfg = settings.get("google_search", {})
                max_active = goog_cfg.get("max_active_applications", 3)
                active_google_count = sheets.get_active_google_applications_count()

                if active_google_count >= max_active:
                    msg = f"Google active application limit ({active_google_count}/{max_active}) reached. Deferring to backlog."
                    print(f"🛑 {msg}")
                    if row_num:
                        sheets.update_job_status(row_num, "BACKLOG_RANKED", notes=msg)
                    continue

                is_auto_submit = args.auto_submit or goog_cfg.get("auto_submit_top", True)
                google_applier.auto_submit = is_auto_submit

                result = google_applier.apply_google(
                    job_url=job_url,
                    pdf_path=pdf_path,
                    role_title=role,
                    company=company,
                    location=job.get("location", "Tokyo, Japan")
                )
            else:
                result = {"status": "FAILED", "notes": f"Unsupported platform: {platform}"}

            status = result["status"]
            notes = result["notes"]
            print(f"👉 Result: {status} | Notes: {notes}")
            applied_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if status == "APPLIED" else ""

            if row_num:
                sheets.update_job_status(row_num, status, notes=notes, applied_at=applied_at)

            if status == "APPLIED":
                applied_count += 1
                send_alert(
                    f"Successfully applied to {role} at {company} at 09:00 AM local time!",
                    title="Job Applied Successfully",
                    priority="default",
                    tags=["tada", "briefcase"]
                )

        browser.close()

    print(f"\n🏁 Hourly worker finished. Applied to {applied_count} jobs.")

if __name__ == "__main__":
    main()
