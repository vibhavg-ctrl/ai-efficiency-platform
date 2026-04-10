"""
AI Efficiency Intelligence Platform — Backend v3
Local-only dashboard | No data leaves your device

Tracks AI tool usage (Cursor, Claude, ChatGPT) across engineering teams
and cross-references against delivery metrics (GitHub, Jira).
"""

import json, os, csv, io, asyncio, time, re, calendar
from datetime import datetime, timedelta
from dataclasses import dataclass, field, asdict
from typing import Optional, Dict, Any, List
from fastapi import FastAPI, HTTPException, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

try:
    import httpx
    HTTPX_AVAILABLE = True
except ImportError:
    HTTPX_AVAILABLE = False

app = FastAPI(title="AI Efficiency Intelligence Platform", version="0.3.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=True, allow_methods=["*"], allow_headers=["*"])

# ── CONFIG ─────────────────────────────────────────────────────────────────────
# Replace DUMMY values with real credentials to enable live data sync.
# Or use the Settings page in the dashboard to enter keys at runtime
# (keys stay in memory only, never written to disk).
CONFIG = {
    "claude":  {"api_key": "sk-ant-DUMMY", "org_id": "org-DUMMY", "base_url": "https://api.anthropic.com", "enabled": False},
    "cursor":  {"api_key": "cursor-DUMMY", "team_id": "team-DUMMY", "base_url": "https://api.cursor.com", "enabled": False},
    "github":  {"token": "ghp_DUMMY", "org": "your-github-org", "base_url": "https://api.github.com", "enabled": False},
    "jira":    {"base_url": "https://your-org.atlassian.net", "email": "admin@yourcompany.com", "api_token": "JIRA-DUMMY", "enabled": False},
}

# ── SEAT COSTS (INR/month) ─────────────────────────────────────────────────────
# Update these to match your actual subscription costs.
# Example below uses approximate market rates as of 2025.
SEAT_COSTS = {"Cursor": 3500.0, "Claude": 1800.0, "ChatGPT": 2000.0}
CURSOR_LINES_PER_OUTPUT_TOKEN = 0.75   # conservative: 1 output token ≈ 0.75 lines

# ── SYNC STATE ─────────────────────────────────────────────────────────────────
SYNC_STATE: Dict[str, Any] = {
    "running": False, "last_run": None, "progress": 0, "steps": [], "errors": [],
    "live_cursor_data": {}, "live_claude_data": {}, "live_github_data": {}, "live_jira_data": {},
}

# ── CODE METRICS DATACLASS ─────────────────────────────────────────────────────
@dataclass
class CodeMetricsSnapshot:
    user_id: str
    month: str
    ai_lines_written: int = 0
    github_committed: int = 0
    rectification_lines: int = 0
    rectification_commits: List[str] = field(default_factory=list)
    carryover_in: int = 0
    carryover_out: int = 0
    effective_new_commits: int = 0
    effective_ai_available: int = 0
    ai_attributed_lines: int = 0
    ai_utilization_rate: float = 0.0
    backfill_rate: float = 0.0
    data_source: str = "demo"
    heuristics_applied: List[str] = field(default_factory=list)

# ── TEMPORAL CODE METRICS STORE ────────────────────────────────────────────────
MONTHLY_CODE_METRICS: Dict[tuple, CodeMetricsSnapshot] = {}

# ── DEMO CODE METRICS ─────────────────────────────────────────────────────────
# Illustrates the carryover logic: Feb 7k AI lines / 5k committed → 2k carryover
DEMO_CODE_METRICS_RAW = [
    {"user_id": "EMP001", "month": "2026-02", "ai_lines_written": 7000, "github_committed": 5000,
     "rectification_lines": 0, "data_source": "demo", "heuristics_applied": []},
    {"user_id": "EMP001", "month": "2026-03", "ai_lines_written": 5500, "github_committed": 8000,
     "rectification_lines": 1500, "data_source": "demo", "heuristics_applied": ["keyword_match", "pr_reference_back"]},
    {"user_id": "EMP002", "month": "2026-02", "ai_lines_written": 4200, "github_committed": 4800,
     "rectification_lines": 0, "data_source": "demo", "heuristics_applied": []},
    {"user_id": "EMP002", "month": "2026-03", "ai_lines_written": 3800, "github_committed": 5200,
     "rectification_lines": 600, "data_source": "demo", "heuristics_applied": ["keyword_match"]},
    {"user_id": "EMP003", "month": "2026-02", "ai_lines_written": 6100, "github_committed": 4500,
     "rectification_lines": 0, "data_source": "demo", "heuristics_applied": []},
    {"user_id": "EMP003", "month": "2026-03", "ai_lines_written": 4800, "github_committed": 7200,
     "rectification_lines": 900, "data_source": "demo", "heuristics_applied": ["keyword_match", "pr_reference_back"]},
    {"user_id": "EMP004", "month": "2026-02", "ai_lines_written": 3500, "github_committed": 3800,
     "rectification_lines": 0, "data_source": "demo", "heuristics_applied": []},
    {"user_id": "EMP004", "month": "2026-03", "ai_lines_written": 5100, "github_committed": 4200,
     "rectification_lines": 400, "data_source": "demo", "heuristics_applied": ["keyword_match"]},
    {"user_id": "EMP005", "month": "2026-02", "ai_lines_written": 8200, "github_committed": 6500,
     "rectification_lines": 0, "data_source": "demo", "heuristics_applied": []},
    {"user_id": "EMP005", "month": "2026-03", "ai_lines_written": 6000, "github_committed": 9100,
     "rectification_lines": 1200, "data_source": "demo", "heuristics_applied": ["keyword_match", "pr_reference_back"]},
]

def _compute_derived_fields(snap: CodeMetricsSnapshot, carryover_in: int = 0) -> None:
    snap.carryover_in = carryover_in
    snap.effective_new_commits = max(0, snap.github_committed - snap.rectification_lines)
    snap.effective_ai_available = snap.ai_lines_written + carryover_in
    snap.ai_attributed_lines = min(snap.effective_new_commits, snap.effective_ai_available)
    snap.ai_utilization_rate = (
        round(snap.ai_attributed_lines / snap.effective_ai_available, 4)
        if snap.effective_ai_available > 0 else 0.0
    )
    snap.backfill_rate = (
        round(snap.rectification_lines / snap.github_committed, 4)
        if snap.github_committed > 0 else 0.0
    )
    snap.carryover_out = max(0, snap.effective_ai_available - snap.effective_new_commits)

def initialize_demo_metrics() -> None:
    from collections import defaultdict
    by_user: Dict[str, list] = defaultdict(list)
    for raw in DEMO_CODE_METRICS_RAW:
        by_user[raw["user_id"]].append(raw)
    for uid, records in by_user.items():
        running_carryover = 0
        for raw in sorted(records, key=lambda r: r["month"]):
            snap = CodeMetricsSnapshot(
                user_id=raw["user_id"], month=raw["month"],
                ai_lines_written=raw["ai_lines_written"],
                github_committed=raw["github_committed"],
                rectification_lines=raw["rectification_lines"],
                data_source=raw["data_source"],
                heuristics_applied=list(raw["heuristics_applied"]),
            )
            _compute_derived_fields(snap, carryover_in=running_carryover)
            running_carryover = snap.carryover_out
            MONTHLY_CODE_METRICS[(uid, raw["month"])] = snap

initialize_demo_metrics()

# ── DEMO SEED DATA ─────────────────────────────────────────────────────────────
# Replace this with your real team roster, or connect live APIs via the
# Settings page. Employee IDs, names, teams, and emails are all fictional.
#
# Structure:
#   id          - your internal employee/user ID
#   name        - display name
#   title       - job title
#   location    - city/office
#   team        - team name (used for grouping in the dashboard)
#   tools       - list of AI tools they have seats for: "Cursor", "Claude", "ChatGPT"
#   cost_per_mo - total monthly seat cost in your local currency
#   cursor_email - email used for Cursor login (required to match token usage data)

USERS = [
    # ── Backend Team ──────────────────────────────────────────────────────────
    {"id": "EMP001", "name": "Alex Rivera",      "title": "Tech Lead",          "location": "HQ",      "team": "Backend",  "tools": ["Cursor", "Claude"], "cost_per_mo": 5300.0, "cursor_email": "alex.r@yourco.com"},
    {"id": "EMP002", "name": "Jordan Kim",       "title": "SDE-2",              "location": "HQ",      "team": "Backend",  "tools": ["Cursor"],           "cost_per_mo": 3500.0, "cursor_email": "jordan.k@yourco.com"},
    {"id": "EMP003", "name": "Morgan Patel",     "title": "SDE-2",              "location": "Remote",  "team": "Backend",  "tools": ["Cursor"],           "cost_per_mo": 3500.0, "cursor_email": "morgan.p@yourco.com"},
    {"id": "EMP004", "name": "Taylor Chen",      "title": "SDE-1",              "location": "HQ",      "team": "Backend",  "tools": ["Cursor"],           "cost_per_mo": 3500.0, "cursor_email": "taylor.c@yourco.com"},
    {"id": "EMP005", "name": "Casey Nguyen",     "title": "SDE-2",              "location": "Remote",  "team": "Backend",  "tools": ["Cursor"],           "cost_per_mo": 3500.0, "cursor_email": "casey.n@yourco.com"},
    {"id": "EMP006", "name": "Drew Okafor",      "title": "SDE-1",              "location": "HQ",      "team": "Backend",  "tools": ["Cursor"],           "cost_per_mo": 3500.0, "cursor_email": "drew.o@yourco.com"},
    # ── Frontend Team ─────────────────────────────────────────────────────────
    {"id": "EMP010", "name": "Jamie Walsh",      "title": "Tech Lead",          "location": "HQ",      "team": "Frontend", "tools": ["Cursor", "Claude"], "cost_per_mo": 5300.0, "cursor_email": "jamie.w@yourco.com"},
    {"id": "EMP011", "name": "Riley Santos",     "title": "SDE-2",              "location": "HQ",      "team": "Frontend", "tools": ["Cursor"],           "cost_per_mo": 3500.0, "cursor_email": "riley.s@yourco.com"},
    {"id": "EMP012", "name": "Avery Brooks",     "title": "SDE-1",              "location": "Remote",  "team": "Frontend", "tools": ["Cursor"],           "cost_per_mo": 3500.0, "cursor_email": "avery.b@yourco.com"},
    {"id": "EMP013", "name": "Quinn Larsen",     "title": "SDE-1",              "location": "HQ",      "team": "Frontend", "tools": ["Cursor"],           "cost_per_mo": 3500.0, "cursor_email": "quinn.l@yourco.com"},
    # ── Platform / Infra ──────────────────────────────────────────────────────
    {"id": "EMP020", "name": "Sam Johansson",    "title": "Platform Architect", "location": "HQ",      "team": "Platform", "tools": ["Cursor", "Claude"], "cost_per_mo": 5300.0, "cursor_email": "sam.j@yourco.com"},
    {"id": "EMP021", "name": "Blake Torres",     "title": "SRE",                "location": "Remote",  "team": "Platform", "tools": ["Claude"],           "cost_per_mo": 1800.0, "cursor_email": None},
    {"id": "EMP022", "name": "Skyler Novak",     "title": "SRE",                "location": "HQ",      "team": "Platform", "tools": ["Claude"],           "cost_per_mo": 1800.0, "cursor_email": None},
    # ── QA Team ───────────────────────────────────────────────────────────────
    {"id": "EMP030", "name": "Reese Adeyemi",    "title": "QA Manager",         "location": "HQ",      "team": "QA",       "tools": ["Claude"],           "cost_per_mo": 1800.0, "cursor_email": None},
    {"id": "EMP031", "name": "Finley Yamamoto",  "title": "QAE-2",              "location": "HQ",      "team": "QA",       "tools": ["Claude"],           "cost_per_mo": 1800.0, "cursor_email": None},
    {"id": "EMP032", "name": "Rowan Diallo",     "title": "QAE-1",              "location": "Remote",  "team": "QA",       "tools": ["Claude"],           "cost_per_mo": 1800.0, "cursor_email": None},
    {"id": "EMP033", "name": "Parker Mwangi",    "title": "QAE-1",              "location": "HQ",      "team": "QA",       "tools": ["Claude"],           "cost_per_mo": 1800.0, "cursor_email": None},
    # ── Data & ML ─────────────────────────────────────────────────────────────
    {"id": "EMP040", "name": "Sage Kowalski",    "title": "ML Engineer",        "location": "HQ",      "team": "Data & ML","tools": ["Cursor", "Claude"], "cost_per_mo": 5300.0, "cursor_email": "sage.k@yourco.com"},
    {"id": "EMP041", "name": "Emery Hassan",     "title": "Data Engineer",      "location": "Remote",  "team": "Data & ML","tools": ["Claude"],           "cost_per_mo": 1800.0, "cursor_email": None},
    {"id": "EMP042", "name": "Phoenix Ito",      "title": "Data Engineer",      "location": "HQ",      "team": "Data & ML","tools": ["Claude"],           "cost_per_mo": 1800.0, "cursor_email": None},
    # ── Product ───────────────────────────────────────────────────────────────
    {"id": "EMP050", "name": "Harlow Osei",      "title": "VP Engineering",     "location": "HQ",      "team": "Leadership","tools": ["ChatGPT"],         "cost_per_mo": 2000.0, "cursor_email": None},
    {"id": "EMP051", "name": "Bellamy Cruz",     "title": "Engineering Manager","location": "HQ",      "team": "Leadership","tools": ["ChatGPT"],         "cost_per_mo": 2000.0, "cursor_email": None},
]

# ── DEMO CURSOR TOKEN DATA ─────────────────────────────────────────────────────
# Keyed by cursor_email. Replace with real data from your Cursor admin dashboard,
# or connect the live Cursor API in Settings.
CURSOR_TOKEN_DATA = {
    "alex.r@yourco.com":    {"sessions": 312, "input_tokens": 15500000, "cache_read": 350000000, "output_tokens": 2700000, "total_tokens": 384000000, "cost_usd": 228.0, "cost_inr": 20000.0, "free_sessions": 70, "included_sessions": 124, "ondemand_sessions": 112, "avg_tokens_session": 1230769, "daily_avg_tokens": 12387000, "top_model": "claude-sonnet-thinking", "usage_level": "HIGH", "pct_team": 0.0870},
    "jordan.k@yourco.com":  {"sessions": 458, "input_tokens": 20100000, "cache_read": 267000000, "output_tokens": 1760000, "total_tokens": 289000000, "cost_usd": 84.0,  "cost_inr": 7400.0,  "free_sessions": 68, "included_sessions": 376, "ondemand_sessions": 0,   "avg_tokens_session": 630000,  "daily_avg_tokens": 9320000,  "top_model": "auto",                    "usage_level": "HIGH", "pct_team": 0.0655},
    "morgan.p@yourco.com":  {"sessions": 302, "input_tokens": 39000000, "cache_read": 238000000, "output_tokens": 1610000, "total_tokens": 283000000, "cost_usd": 192.0, "cost_inr": 16900.0, "free_sessions": 26, "included_sessions": 132, "ondemand_sessions": 142, "avg_tokens_session": 937000,  "daily_avg_tokens": 9130000,  "top_model": "auto",                    "usage_level": "HIGH", "pct_team": 0.0641},
    "taylor.c@yourco.com":  {"sessions": 238, "input_tokens": 20500000, "cache_read": 255000000, "output_tokens": 1960000, "total_tokens": 280000000, "cost_usd": 81.0,  "cost_inr": 7130.0,  "free_sessions": 74, "included_sessions": 163, "ondemand_sessions": 0,   "avg_tokens_session": 1176470, "daily_avg_tokens": 9032000,  "top_model": "auto",                    "usage_level": "HIGH", "pct_team": 0.0634},
    "casey.n@yourco.com":   {"sessions": 393, "input_tokens": 25600000, "cache_read": 245000000, "output_tokens": 1270000, "total_tokens": 272000000, "cost_usd": 79.0,  "cost_inr": 6952.0,  "free_sessions": 82, "included_sessions": 306, "ondemand_sessions": 0,   "avg_tokens_session": 692000,  "daily_avg_tokens": 8774000,  "top_model": "auto",                    "usage_level": "HIGH", "pct_team": 0.0616},
    "drew.o@yourco.com":    {"sessions": 356, "input_tokens": 103000000,"cache_read": 122000000, "output_tokens": 1080000, "total_tokens": 227000000, "cost_usd": 79.0,  "cost_inr": 6952.0,  "free_sessions": 90, "included_sessions": 259, "ondemand_sessions": 0,   "avg_tokens_session": 637640,  "daily_avg_tokens": 7323000,  "top_model": "auto",                    "usage_level": "HIGH", "pct_team": 0.0515},
    "jamie.w@yourco.com":   {"sessions": 280, "input_tokens": 18000000, "cache_read": 210000000, "output_tokens": 1500000, "total_tokens": 230000000, "cost_usd": 90.0,  "cost_inr": 7920.0,  "free_sessions": 50, "included_sessions": 200, "ondemand_sessions": 30,  "avg_tokens_session": 821428,  "daily_avg_tokens": 7419000,  "top_model": "claude-sonnet-thinking", "usage_level": "HIGH", "pct_team": 0.0521},
    "riley.s@yourco.com":   {"sessions": 210, "input_tokens": 12000000, "cache_read": 180000000, "output_tokens": 1200000, "total_tokens": 193000000, "cost_usd": 60.0,  "cost_inr": 5280.0,  "free_sessions": 40, "included_sessions": 170, "ondemand_sessions": 0,   "avg_tokens_session": 919047,  "daily_avg_tokens": 6225000,  "top_model": "auto",                    "usage_level": "HIGH", "pct_team": 0.0437},
    "avery.b@yourco.com":   {"sessions": 180, "input_tokens": 9000000,  "cache_read": 140000000, "output_tokens": 900000,  "total_tokens": 150000000, "cost_usd": 45.0,  "cost_inr": 3960.0,  "free_sessions": 30, "included_sessions": 150, "ondemand_sessions": 0,   "avg_tokens_session": 833333,  "daily_avg_tokens": 4838000,  "top_model": "auto",                    "usage_level": "Normal","pct_team": 0.0340},
    "quinn.l@yourco.com":   {"sessions": 150, "input_tokens": 7500000,  "cache_read": 110000000, "output_tokens": 750000,  "total_tokens": 118000000, "cost_usd": 35.0,  "cost_inr": 3080.0,  "free_sessions": 20, "included_sessions": 130, "ondemand_sessions": 0,   "avg_tokens_session": 786666,  "daily_avg_tokens": 3806000,  "top_model": "auto",                    "usage_level": "Normal","pct_team": 0.0267},
    "sam.j@yourco.com":     {"sessions": 220, "input_tokens": 11000000, "cache_read": 160000000, "output_tokens": 1100000, "total_tokens": 172000000, "cost_usd": 55.0,  "cost_inr": 4840.0,  "free_sessions": 35, "included_sessions": 185, "ondemand_sessions": 0,   "avg_tokens_session": 781818,  "daily_avg_tokens": 5548000,  "top_model": "auto",                    "usage_level": "HIGH", "pct_team": 0.0390},
    "sage.k@yourco.com":    {"sessions": 195, "input_tokens": 10000000, "cache_read": 130000000, "output_tokens": 980000,  "total_tokens": 141000000, "cost_usd": 48.0,  "cost_inr": 4224.0,  "free_sessions": 28, "included_sessions": 167, "ondemand_sessions": 0,   "avg_tokens_session": 723076,  "daily_avg_tokens": 4548000,  "top_model": "auto",                    "usage_level": "Normal","pct_team": 0.0320},
}

# ── HELPERS ────────────────────────────────────────────────────────────────────

def is_dummy(key: str) -> bool:
    return not key or "DUMMY" in str(key) or len(str(key)) < 8

def get_cursor_data(user: dict) -> Optional[dict]:
    email = user.get("cursor_email")
    if not email: return None
    live = SYNC_STATE["live_cursor_data"].get(email)
    return live if live else CURSOR_TOKEN_DATA.get(email)

def user_cost(user: dict) -> dict:
    seat = user["cost_per_mo"]
    cd = get_cursor_data(user)
    token = cd["cost_inr"] if cd else 0.0
    return {"seat_cost": round(seat, 2), "token_cost": round(token, 2), "total_cost": round(seat + token, 2)}

def _prior_month(month: str) -> str:
    year, mo = int(month.split("-")[0]), int(month.split("-")[1])
    if mo == 1:
        return f"{year-1}-12"
    return f"{year}-{mo-1:02d}"

RECTIFICATION_KEYWORDS = re.compile(
    r'\b(fix|bug|patch|hotfix|revert|correct|rectif|amend)\b', re.IGNORECASE
)
PR_REF_PATTERN = re.compile(r'(fixes|closes|refs|resolves)\s+#(\d+)', re.IGNORECASE)

def _detect_rectifications(commits_this_month: List[dict], prior_month_pr_numbers: set,
                            cutoff_days: int = 90):
    rect_lines = 0
    flagged_shas: List[str] = []
    heuristics_applied: set = set()
    cutoff_date = datetime.utcnow() - timedelta(days=cutoff_days)
    for commit in commits_this_month:
        msg = commit.get("message", "")
        commit_date_str = commit.get("date")
        additions = commit.get("additions", 0)
        is_rect = False
        if RECTIFICATION_KEYWORDS.search(msg):
            is_rect = True
            heuristics_applied.add("keyword_match")
        for match in PR_REF_PATTERN.finditer(msg):
            pr_num = int(match.group(2))
            if pr_num in prior_month_pr_numbers:
                is_rect = True
                heuristics_applied.add("pr_reference_back")
        if is_rect and commit_date_str:
            try:
                cdt = datetime.fromisoformat(commit_date_str.replace("Z", ""))
                if cdt < cutoff_date:
                    is_rect = False
            except Exception:
                pass
        if is_rect:
            rect_lines += additions
            flagged_shas.append(commit.get("sha", ""))
    return rect_lines, flagged_shas, list(heuristics_applied)

def compute_temporal_attribution(user_id: str, months_list: List[str]) -> List[dict]:
    results = []
    running_carryover = 0
    for month in sorted(months_list):
        snap = MONTHLY_CODE_METRICS.get((user_id, month))
        if snap is None:
            continue
        _compute_derived_fields(snap, carryover_in=running_carryover)
        running_carryover = snap.carryover_out
        results.append(asdict(snap))
    return results

def _merge_code_metrics_live(github_data: dict, cursor_data: dict, month: str) -> None:
    email_to_user = {u["cursor_email"]: u["id"] for u in USERS if u.get("cursor_email")}
    email_to_login = {u["cursor_email"]: u["cursor_email"].split("@")[0] for u in USERS if u.get("cursor_email")}
    login_to_uid = {v: email_to_user[k] for k, v in email_to_login.items() if k in email_to_user}

    for email, cdata in cursor_data.items():
        user_id = email_to_user.get(email)
        if not user_id:
            continue
        login = email.split("@")[0]
        gh_entry = github_data.get(login, {})
        prev_snap = MONTHLY_CODE_METRICS.get((user_id, _prior_month(month)))
        carryover_in = prev_snap.carryover_out if prev_snap else 0
        ai_lines = int(cdata.get("output_tokens", 0) * CURSOR_LINES_PER_OUTPUT_TOKEN)
        snap = CodeMetricsSnapshot(
            user_id=user_id, month=month,
            ai_lines_written=ai_lines,
            github_committed=gh_entry.get("github_committed", 0),
            rectification_lines=gh_entry.get("rectification_lines", 0),
            rectification_commits=gh_entry.get("flagged_shas", []),
            heuristics_applied=gh_entry.get("heuristics_applied", []),
            data_source="live",
        )
        _compute_derived_fields(snap, carryover_in=carryover_in)
        MONTHLY_CODE_METRICS[(user_id, month)] = snap

# ── LIVE API CONNECTORS ────────────────────────────────────────────────────────

async def fetch_cursor_live(month: str = "2026-03") -> dict:
    cfg = CONFIG["cursor"]
    if not cfg["enabled"] or is_dummy(cfg["api_key"]) or not HTTPX_AVAILABLE:
        return {"status": "skipped", "reason": "not configured or httpx unavailable"}
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            headers = {"Authorization": f"Bearer {cfg['api_key']}"}
            url = f"{cfg['base_url']}/v1/teams/{cfg['team_id']}/usage?month={month}"
            r = await client.get(url, headers=headers)
            if r.status_code == 200:
                data = r.json()
                results = {}
                for member in data.get("members", []):
                    email = member.get("email", "")
                    results[email] = {
                        "sessions": member.get("sessions", 0),
                        "input_tokens": member.get("input_tokens", 0),
                        "cache_read": member.get("cache_read_tokens", 0),
                        "output_tokens": member.get("output_tokens", 0),
                        "total_tokens": member.get("total_tokens", 0),
                        "cost_usd": member.get("cost_usd", 0.0),
                        "cost_inr": round(member.get("cost_usd", 0.0) * 93.91, 2),
                        "free_sessions": member.get("free_sessions", 0),
                        "included_sessions": member.get("included_sessions", 0),
                        "ondemand_sessions": member.get("ondemand_sessions", 0),
                        "avg_tokens_session": member.get("avg_tokens_per_session", 0),
                        "daily_avg_tokens": member.get("daily_avg_tokens", 0),
                        "top_model": member.get("top_model", "auto"),
                        "usage_level": "HIGH" if member.get("total_tokens", 0) > 100_000_000 else "Normal",
                        "pct_team": member.get("pct_team_tokens", 0.0),
                        "source": "live",
                    }
                return {"status": "ok", "users": len(results), "data": results}
            return {"status": "error", "code": r.status_code, "detail": r.text[:200]}
    except Exception as e:
        return {"status": "error", "detail": str(e)}

async def fetch_claude_live() -> dict:
    cfg = CONFIG["claude"]
    if not cfg["enabled"] or is_dummy(cfg["api_key"]) or not HTTPX_AVAILABLE:
        return {"status": "skipped", "reason": "not configured"}
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            headers = {"x-api-key": cfg["api_key"], "anthropic-version": "2023-06-01", "anthropic-beta": "usage-data-2025-01-01"}
            rm = await client.get(f"{cfg['base_url']}/v1/organizations/{cfg['org_id']}/members", headers=headers)
            if rm.status_code != 200:
                return {"status": "error", "code": rm.status_code, "detail": rm.text[:200]}
            members = rm.json().get("data", [])
            ru = await client.get(f"{cfg['base_url']}/v1/organizations/{cfg['org_id']}/usage", headers=headers,
                                  params={"start_time": "2026-03-01", "end_time": "2026-03-31"})
            usage_by_user: Dict[str, Any] = {}
            if ru.status_code == 200:
                for row in ru.json().get("data", []):
                    uid = row.get("user_id", "")
                    if uid not in usage_by_user:
                        usage_by_user[uid] = {"input_tokens": 0, "output_tokens": 0, "cache_read": 0, "cost_usd": 0.0}
                    usage_by_user[uid]["input_tokens"] += row.get("input_tokens", 0)
                    usage_by_user[uid]["output_tokens"] += row.get("output_tokens", 0)
                    usage_by_user[uid]["cache_read"] += row.get("cache_read_input_tokens", 0)
                    usage_by_user[uid]["cost_usd"] += row.get("cost_usd", 0.0)
            results = {}
            for m in members:
                uid = m.get("id", ""); email = m.get("email", ""); u = usage_by_user.get(uid, {})
                results[email] = {
                    "user_id": uid, "display_name": m.get("name", email), "role": m.get("role", "member"),
                    "input_tokens": u.get("input_tokens", 0), "output_tokens": u.get("output_tokens", 0),
                    "cache_read": u.get("cache_read", 0),
                    "total_tokens": u.get("input_tokens", 0) + u.get("output_tokens", 0) + u.get("cache_read", 0),
                    "cost_usd": round(u.get("cost_usd", 0.0), 2),
                    "cost_inr": round(u.get("cost_usd", 0.0) * 93.91, 2),
                    "source": "live",
                }
        return {"status": "ok", "users": len(results), "data": results}
    except Exception as e:
        return {"status": "error", "detail": str(e)}

async def fetch_github_live(user_logins: List[str]) -> dict:
    cfg = CONFIG["github"]
    if not cfg["enabled"] or is_dummy(cfg["token"]) or not HTTPX_AVAILABLE:
        return {"status": "skipped", "reason": "not configured"}
    results = {}
    headers = {"Authorization": f"Bearer {cfg['token']}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    since = "2026-03-01T00:00:00Z"; until = "2026-03-31T23:59:59Z"
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            for login in user_logins[:20]:
                rp = await client.get(f"{cfg['base_url']}/search/issues?q=author:{login}+type:pr+org:{cfg['org']}+merged:{since}..{until}", headers=headers)
                rc = await client.get(f"{cfg['base_url']}/search/commits?q=author:{login}+org:{cfg['org']}+author-date:{since}..{until}", headers=headers)
                results[login] = {
                    "prs_merged": rp.json().get("total_count", 0) if rp.status_code == 200 else 0,
                    "commits": rc.json().get("total_count", 0) if rc.status_code == 200 else 0,
                    "source": "live",
                }
        return {"status": "ok", "users": len(results), "data": results}
    except Exception as e:
        return {"status": "error", "detail": str(e)}

async def _fetch_pr_numbers_for_month(client, login: str, cfg: dict, month: str, headers: dict) -> set:
    year, mo = int(month.split("-")[0]), int(month.split("-")[1])
    last_day = calendar.monthrange(year, mo)[1]
    since = f"{month}-01"; until = f"{month}-{last_day:02d}"
    try:
        rp = await client.get(
            f"{cfg['base_url']}/search/issues",
            params={"q": f"author:{login}+type:pr+org:{cfg['org']}+created:{since}..{until}"},
            headers=headers
        )
        if rp.status_code == 200:
            return {item.get("number") for item in rp.json().get("items", [])}
    except Exception:
        pass
    return set()

async def fetch_github_detailed_live(user_logins: List[str], month: str) -> dict:
    cfg = CONFIG["github"]
    if not cfg["enabled"] or is_dummy(cfg["token"]) or not HTTPX_AVAILABLE:
        return {"status": "skipped", "reason": "not configured"}
    year, mo = int(month.split("-")[0]), int(month.split("-")[1])
    last_day = calendar.monthrange(year, mo)[1]
    since = f"{month}-01T00:00:00Z"; until = f"{month}-{last_day:02d}T23:59:59Z"
    headers = {
        "Authorization": f"Bearer {cfg['token']}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    results: Dict[str, Any] = {}
    try:
        async with httpx.AsyncClient(timeout=45) as client:
            prior = _prior_month(month)
            for login in user_logins[:20]:
                rc = await client.get(
                    f"{cfg['base_url']}/search/commits",
                    params={"q": f"author:{login}+org:{cfg['org']}+author-date:{since[:10]}..{until[:10]}"},
                    headers={**headers, "Accept": "application/vnd.github.cloak-preview+json"},
                )
                if rc.status_code != 200:
                    results[login] = {"error": rc.status_code}
                    continue
                commits_raw = rc.json().get("items", [])
                commits_detailed: List[dict] = []
                for c in commits_raw[:40]:
                    sha = c.get("sha", "")
                    repo_url = c.get("repository", {}).get("url", "")
                    if not repo_url or not sha:
                        continue
                    rd = await client.get(f"{repo_url}/commits/{sha}", headers=headers)
                    if rd.status_code == 200:
                        cd_json = rd.json()
                        stats = cd_json.get("stats", {})
                        commits_detailed.append({
                            "sha": sha,
                            "message": cd_json.get("commit", {}).get("message", ""),
                            "date": cd_json.get("commit", {}).get("author", {}).get("date", ""),
                            "additions": stats.get("additions", 0),
                            "deletions": stats.get("deletions", 0),
                        })
                prior_prs = await _fetch_pr_numbers_for_month(client, login, cfg, prior, headers)
                rect_lines, flagged_shas, heuristics = _detect_rectifications(commits_detailed, prior_prs)
                total_additions = sum(c["additions"] for c in commits_detailed)
                results[login] = {
                    "github_committed": total_additions,
                    "rectification_lines": rect_lines,
                    "flagged_shas": flagged_shas,
                    "heuristics_applied": heuristics,
                    "commits_analyzed": len(commits_detailed),
                    "source": "live",
                }
        return {"status": "ok", "users": len(results), "data": results, "month": month}
    except Exception as e:
        return {"status": "error", "detail": str(e)}

async def fetch_jira_live() -> dict:
    cfg = CONFIG["jira"]
    if not cfg["enabled"] or is_dummy(cfg["api_token"]) or not HTTPX_AVAILABLE:
        return {"status": "skipped", "reason": "not configured"}
    import base64
    creds = base64.b64encode(f"{cfg['email']}:{cfg['api_token']}".encode()).decode()
    headers = {"Authorization": f"Basic {creds}", "Accept": "application/json"}
    results: Dict[str, Any] = {}
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            rb = await client.get(f"{cfg['base_url']}/rest/agile/1.0/board", headers=headers)
            if rb.status_code != 200:
                return {"status": "error", "code": rb.status_code}
            for board in rb.json().get("values", [])[:5]:
                rs = await client.get(f"{cfg['base_url']}/rest/agile/1.0/board/{board['id']}/sprint?state=closed", headers=headers)
                if rs.status_code != 200: continue
                for sprint in rs.json().get("values", []):
                    if "2026-03" not in sprint.get("endDate", ""): continue
                    ri = await client.get(f"{cfg['base_url']}/rest/agile/1.0/sprint/{sprint['id']}/issue?maxResults=200", headers=headers)
                    if ri.status_code != 200: continue
                    for issue in ri.json().get("issues", []):
                        assignee = issue["fields"].get("assignee")
                        if not assignee: continue
                        email = assignee.get("emailAddress", "")
                        sp = issue["fields"].get("story_points") or issue["fields"].get("customfield_10016") or 0
                        status = issue["fields"]["status"]["statusCategory"]["name"]
                        if email not in results:
                            results[email] = {"tickets_done": 0, "story_points": 0, "tickets_total": 0}
                        results[email]["tickets_total"] += 1
                        if status == "Done":
                            results[email]["tickets_done"] += 1
                            results[email]["story_points"] += (sp or 0)
        for e in results: results[e]["source"] = "live"
        return {"status": "ok", "users": len(results), "data": results}
    except Exception as e:
        return {"status": "error", "detail": str(e)}

# ── SYNC TASK ──────────────────────────────────────────────────────────────────

async def run_sync():
    SYNC_STATE.update({"running": True, "progress": 0, "steps": [], "errors": []})
    steps = [
        ("Cursor token usage", fetch_cursor_live(), "live_cursor_data"),
        ("Claude team usage", fetch_claude_live(), "live_claude_data"),
        ("GitHub metrics", fetch_github_live([]), "live_github_data"),
        ("Jira metrics", fetch_jira_live(), "live_jira_data"),
    ]
    for i, (label, coro, key) in enumerate(steps):
        SYNC_STATE["steps"].append({"label": label, "status": "running", "detail": ""})
        try:
            result = await coro
            if result.get("status") == "ok":
                SYNC_STATE[key] = result.get("data", {})
                SYNC_STATE["steps"][-1].update({"status": "done", "detail": f"{result.get('users', 0)} users synced"})
            elif result.get("status") == "skipped":
                SYNC_STATE["steps"][-1].update({"status": "skipped", "detail": result.get("reason", "not configured")})
            else:
                SYNC_STATE["steps"][-1].update({"status": "error", "detail": result.get("detail", "unknown")})
                SYNC_STATE["errors"].append(f"{label}: {result.get('detail', '')}")
        except Exception as e:
            SYNC_STATE["steps"][-1].update({"status": "error", "detail": str(e)})
            SYNC_STATE["errors"].append(f"{label}: {e}")
        SYNC_STATE["progress"] = int(((i + 1) / len(steps)) * 100)
    SYNC_STATE["steps"].append({"label": "Code Intelligence", "status": "running", "detail": ""})
    try:
        current_month = datetime.now().strftime("%Y-%m")
        gh_raw = SYNC_STATE.get("live_github_data", {})
        cu_raw = SYNC_STATE.get("live_cursor_data", {})
        _merge_code_metrics_live(gh_raw, cu_raw, current_month)
        SYNC_STATE["steps"][-1].update({"status": "done", "detail": f"{len(MONTHLY_CODE_METRICS)} snapshots"})
    except Exception as e:
        SYNC_STATE["steps"][-1].update({"status": "error", "detail": str(e)})
        SYNC_STATE["errors"].append(f"Code Intelligence: {e}")
    SYNC_STATE.update({"running": False, "last_run": datetime.now().isoformat()})

# ── ROUTES ─────────────────────────────────────────────────────────────────────

@app.get("/api/health")
def health():
    return {"status": "running", "version": "0.3.0", "httpx_available": HTTPX_AVAILABLE,
            "integrations": {k: v["enabled"] for k, v in CONFIG.items()},
            "last_sync": SYNC_STATE["last_run"]}

@app.get("/api/config")
def get_cfg():
    out = {}
    for k, v in CONFIG.items():
        fields = {}
        for fk, fv in v.items():
            if fk == "enabled": continue
            if fk in ("api_key", "api_token", "token"):
                filled = bool(fv) and not is_dummy(fv)
                fields[fk] = {"filled": filled, "masked": ("***" + str(fv)[-4:]) if (fv and not is_dummy(fv) and len(str(fv)) > 4) else ""}
            else:
                fields[fk] = {"filled": bool(fv) and not is_dummy(str(fv)), "value": fv if not is_dummy(str(fv)) else ""}
        out[k] = {"enabled": v["enabled"], "fields": fields}
    return out

@app.post("/api/sync")
async def trigger_sync(background_tasks: BackgroundTasks):
    if SYNC_STATE["running"]: return {"status": "already_running"}
    background_tasks.add_task(run_sync)
    return {"status": "started"}

@app.get("/api/sync/status")
def sync_status():
    return {k: SYNC_STATE[k] for k in ["running", "progress", "last_run", "steps", "errors"]}

@app.get("/api/users")
def api_users(team: Optional[str] = None, month: Optional[str] = None):
    return [u for u in USERS if u["team"] == team] if team else USERS

@app.get("/api/teams")
def api_teams(month: Optional[str] = None):
    teams: Dict[str, Any] = {}
    for u in USERS:
        t = u["team"]
        if t not in teams: teams[t] = {"name": t, "headcount": 0, "cursor_users": 0, "claude_users": 0, "chatgpt_users": 0, "total_seat_cost": 0}
        teams[t]["headcount"] += 1; teams[t]["total_seat_cost"] += u["cost_per_mo"]
        if "Cursor" in u["tools"]: teams[t]["cursor_users"] += 1
        if "Claude" in u["tools"]: teams[t]["claude_users"] += 1
        if "ChatGPT" in u["tools"]: teams[t]["chatgpt_users"] += 1
    return list(teams.values())

@app.get("/api/user/{user_id}")
def api_user(user_id: str, month: Optional[str] = None):
    user = next((u for u in USERS if u["id"] == user_id), None)
    if not user: raise HTTPException(404, "User not found")
    cd = get_cursor_data(user)
    return {**user, "cursor_usage": cd, "cost_breakdown": user_cost(user), "data_source": "live" if (cd and cd.get("source") == "live") else "seeded"}

@app.get("/api/team/{team_name}")
def api_team(team_name: str, month: Optional[str] = None):
    tu = [u for u in USERS if u["team"] == team_name]
    if not tu: raise HTTPException(404, "Team not found")
    members = []; ts = tt = tses = ttok = 0
    for u in tu:
        cd = get_cursor_data(u); c = user_cost(u); ts += c["seat_cost"]; tt += c["token_cost"]
        m = {"id": u["id"], "name": u["name"], "title": u["title"], "location": u["location"], "tools": u["tools"],
             "seat_cost": c["seat_cost"], "token_cost": c["token_cost"], "total_cost": c["total_cost"],
             "cursor_sessions": 0, "cursor_total_tokens": 0, "cursor_cost_inr": 0, "cursor_usage_level": None,
             "cursor_top_model": None, "cursor_daily_avg": 0, "cursor_ondemand": 0}
        if cd:
            m.update({"cursor_sessions": cd["sessions"], "cursor_total_tokens": cd["total_tokens"],
                      "cursor_cost_inr": cd["cost_inr"], "cursor_usage_level": cd["usage_level"],
                      "cursor_top_model": cd["top_model"], "cursor_daily_avg": cd["daily_avg_tokens"],
                      "cursor_ondemand": cd["ondemand_sessions"]})
            tses += cd["sessions"]; ttok += cd["total_tokens"]
        members.append(m)
    members.sort(key=lambda x: x["total_cost"], reverse=True)
    return {"team": team_name, "headcount": len(tu), "total_seat_cost": round(ts, 2), "total_token_cost": round(tt, 2),
            "total_cost": round(ts + tt, 2), "total_cursor_sessions": tses, "total_tokens_consumed": ttok,
            "cursor_users": sum(1 for u in tu if "Cursor" in u["tools"]),
            "claude_users": sum(1 for u in tu if "Claude" in u["tools"]),
            "chatgpt_users": sum(1 for u in tu if "ChatGPT" in u["tools"]),
            "members": members}

@app.get("/api/overview")
def api_overview(month: Optional[str] = None):
    ts = sum(u["cost_per_mo"] for u in USERS); tt = sum(user_cost(u)["token_cost"] for u in USERS)
    tses = sum(d["sessions"] for d in CURSOR_TOKEN_DATA.values())
    ttok = sum(d["total_tokens"] for d in CURSOR_TOKEN_DATA.values())
    teams: Dict[str, Any] = {}
    for u in USERS:
        t = u["team"]
        if t not in teams: teams[t] = {"name": t, "headcount": 0, "cursor_users": 0, "claude_users": 0, "chatgpt_users": 0, "seat_cost": 0, "token_cost": 0, "cursor_sessions": 0, "total_tokens": 0}
        teams[t]["headcount"] += 1; teams[t]["seat_cost"] += u["cost_per_mo"]
        cd = get_cursor_data(u)
        if cd: teams[t]["token_cost"] += cd["cost_inr"]; teams[t]["cursor_sessions"] += cd["sessions"]; teams[t]["total_tokens"] += cd["total_tokens"]
        if "Cursor" in u["tools"]: teams[t]["cursor_users"] += 1
        if "Claude" in u["tools"]: teams[t]["claude_users"] += 1
        if "ChatGPT" in u["tools"]: teams[t]["chatgpt_users"] += 1
    for v in teams.values(): v["total_cost"] = round(v["seat_cost"] + v["token_cost"], 2); v["seat_cost"] = round(v["seat_cost"], 2); v["token_cost"] = round(v["token_cost"], 2)
    tl = sorted(teams.values(), key=lambda x: x["total_cost"], reverse=True)
    cr = []
    for u in USERS:
        cd = get_cursor_data(u)
        if cd: cr.append({"id": u["id"], "name": u["name"], "team": u["team"], "sessions": cd["sessions"], "total_tokens": cd["total_tokens"], "cost_inr": cd["cost_inr"], "usage_level": cd["usage_level"], "top_model": cd["top_model"]})
    cr.sort(key=lambda x: x["total_tokens"], reverse=True)
    period_label = month if month else "March 2026"
    return {"period": period_label, "total_users": len(USERS),
            "cursor_seats": sum(1 for u in USERS if "Cursor" in u["tools"]),
            "claude_seats": sum(1 for u in USERS if "Claude" in u["tools"]),
            "chatgpt_seats": sum(1 for u in USERS if "ChatGPT" in u["tools"]),
            "total_seat_cost": round(ts, 2), "total_token_cost": round(tt, 2), "total_cost": round(ts + tt, 2),
            "total_cursor_sessions": tses, "total_tokens_consumed": ttok,
            "teams": tl, "top_cursor_users": cr[:10], "bottom_cursor_users": cr[-5:] if len(cr) > 5 else cr,
            "live_data": bool(SYNC_STATE["live_cursor_data"] or SYNC_STATE["live_claude_data"])}

@app.get("/api/cost-breakdown")
def api_costs(month: Optional[str] = None):
    rows = []
    for u in USERS:
        c = user_cost(u); cd = get_cursor_data(u)
        rows.append({"id": u["id"], "name": u["name"], "team": u["team"], "title": u["title"], "location": u["location"],
                     "tools": u["tools"], "seat_cost": c["seat_cost"], "token_cost": c["token_cost"], "total_cost": c["total_cost"],
                     "cursor_sessions": cd["sessions"] if cd else 0, "cursor_tokens": cd["total_tokens"] if cd else 0,
                     "cursor_model": cd["top_model"] if cd else None, "cursor_ondemand": cd["ondemand_sessions"] if cd else 0,
                     "data_source": "live" if (cd and cd.get("source") == "live") else "seeded"})
    rows.sort(key=lambda x: x["total_cost"], reverse=True)
    return rows

@app.get("/api/export")
def api_export(month: Optional[str] = None):
    period = month or "mar2026"
    rows = []
    for u in USERS:
        c = user_cost(u); cd = get_cursor_data(u)
        rows.append({"Emp ID": u["id"], "Name": u["name"], "Team": u["team"], "Title": u["title"], "Location": u["location"],
                     "Tools": ", ".join(u["tools"]), "Seat Cost": c["seat_cost"], "Token Cost": c["token_cost"],
                     "Total Cost": c["total_cost"], "Cursor Sessions": cd["sessions"] if cd else "",
                     "Cursor Total Tokens": cd["total_tokens"] if cd else "", "Cursor Cost": cd["cost_inr"] if cd else "",
                     "Cursor Top Model": cd["top_model"] if cd else "", "Cursor Usage Level": cd["usage_level"] if cd else "",
                     "Data Source": "live" if (cd and cd.get("source") == "live") else "seeded"})
    out = io.StringIO(); w = csv.DictWriter(out, fieldnames=rows[0].keys()); w.writeheader(); w.writerows(rows); out.seek(0)
    fname = f"ai_efficiency_{period.replace('-', '')}.csv"
    return StreamingResponse(iter([out.getvalue()]), media_type="text/csv", headers={"Content-Disposition": f"attachment; filename={fname}"})

class IntegrationUpdate(BaseModel):
    service: str; api_key: Optional[str] = None; api_token: Optional[str] = None; org_id: Optional[str] = None
    team_id: Optional[str] = None; base_url: Optional[str] = None; email: Optional[str] = None
    org: Optional[str] = None; token: Optional[str] = None; enabled: bool = True

@app.post("/api/config/update")
def update_cfg(u: IntegrationUpdate):
    if u.service not in CONFIG: raise HTTPException(400, f"Unknown: {u.service}")
    c = CONFIG[u.service]
    for f in ["api_key", "api_token", "org_id", "team_id", "base_url", "email", "org", "token"]:
        v = getattr(u, f, None)
        if v: c[f] = v
    c["enabled"] = u.enabled
    return {"status": "updated", "service": u.service, "enabled": c["enabled"]}

@app.get("/api/code-intelligence")
def api_code_intelligence(user_id: Optional[str] = None, months: Optional[str] = None):
    available_months = sorted({m for (_, m) in MONTHLY_CODE_METRICS.keys()})
    target_months = months.split(",") if months else (available_months[-2:] if len(available_months) >= 2 else available_months)
    target_users = [u for u in USERS if "Cursor" in u["tools"]]
    if user_id:
        target_users = [u for u in target_users if u["id"] == user_id]
    results = []
    for user in target_users:
        uid = user["id"]
        user_months = compute_temporal_attribution(uid, target_months)
        if not user_months:
            continue
        latest = user_months[-1]
        results.append({
            "user_id": uid, "name": user["name"], "team": user["team"], "title": user["title"],
            "months": user_months,
            "summary": {
                "avg_utilization_rate": round(sum(m["ai_utilization_rate"] for m in user_months) / len(user_months), 4),
                "total_ai_lines": sum(m["ai_lines_written"] for m in user_months),
                "total_committed": sum(m["github_committed"] for m in user_months),
                "total_rectifications": sum(m["rectification_lines"] for m in user_months),
                "current_carryover_buffer": latest.get("carryover_out", 0),
                "avg_backfill_rate": round(sum(m["backfill_rate"] for m in user_months) / len(user_months), 4),
            }
        })
    all_snaps = [m for r in results for m in r["months"]]
    org_summary = {
        "org_avg_utilization": round(sum(s["ai_utilization_rate"] for s in all_snaps) / len(all_snaps), 4) if all_snaps else 0,
        "total_carryover_buffer": sum(r["summary"]["current_carryover_buffer"] for r in results),
        "org_avg_backfill_rate": round(sum(s["backfill_rate"] for s in all_snaps) / len(all_snaps), 4) if all_snaps else 0,
        "users_analyzed": len(results),
        "months_analyzed": target_months,
    }
    data_sources = list({s["data_source"] for s in all_snaps}) if all_snaps else ["demo"]
    return {"org_summary": org_summary, "users": results, "data_source": data_sources[0] if len(data_sources) == 1 else "mixed"}

@app.get("/api/code-intelligence/month/{month}")
def api_code_intelligence_month(month: str):
    rows = []
    for user in USERS:
        if "Cursor" not in user["tools"]:
            continue
        snap = MONTHLY_CODE_METRICS.get((user["id"], month))
        if not snap:
            continue
        row = asdict(snap)
        row.update({"name": user["name"], "team": user["team"], "title": user["title"]})
        rows.append(row)
    rows.sort(key=lambda x: x["ai_utilization_rate"], reverse=True)
    if not rows:
        return {"month": month, "users": [], "org_summary": {}, "available_months": sorted({m for (_, m) in MONTHLY_CODE_METRICS.keys()})}
    org_summary = {
        "avg_utilization": round(sum(r["ai_utilization_rate"] for r in rows) / len(rows), 4),
        "total_ai_lines": sum(r["ai_lines_written"] for r in rows),
        "total_committed": sum(r["github_committed"] for r in rows),
        "total_rectifications": sum(r["rectification_lines"] for r in rows),
        "total_carryover_out": sum(r["carryover_out"] for r in rows),
        "users_with_data": len(rows),
    }
    return {"month": month, "org_summary": org_summary, "users": rows,
            "available_months": sorted({m for (_, m) in MONTHLY_CODE_METRICS.keys()})}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8900, reload=True)
