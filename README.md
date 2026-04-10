# AI Efficiency Intelligence Platform

A local-only dashboard for tracking AI tool adoption and efficiency across engineering teams. Cross-references **AI usage** (Cursor, Claude, ChatGPT) against **delivery metrics** (GitHub, Jira) to answer the question: *are we actually getting value from our AI spend?*

![Dashboard Preview](https://img.shields.io/badge/status-active-brightgreen) ![Python](https://img.shields.io/badge/python-3.9+-blue) ![License](https://img.shields.io/badge/license-MIT-green)

---

## The Problem This Solves

Seat cost tracking tells you *who has access* and *what it costs*. It does **not** tell you whether the money is well spent. This platform closes that loop by cross-referencing AI tool usage against actual engineering output.

---

## Quick Start

```bash
git clone https://github.com/YOUR_USERNAME/ai-efficiency-platform.git
cd ai-efficiency-platform
bash start.sh
```

Opens at `http://127.0.0.1:8901` | API at `http://127.0.0.1:8900`

Runs entirely on `127.0.0.1`. No data leaves your machine.

---

## What It Measures

### Data Sources

| Source | What It Provides | Status |
|--------|-----------------|--------|
| **Cursor Team** | Lines generated, lines accepted, sessions, token usage | Demo data (connect via Settings) |
| **Claude Team** | Conversations, messages, token counts, token cost | Demo data (connect via Settings) |
| **GitHub** | Commits, PRs, lines added/removed, review time, reverts | Demo data (connect via Settings) |
| **Jira** | Tickets, story points, cycle time, sprint velocity | Demo data (connect via Settings) |
| **Seat Costs** | Fixed monthly cost per tool per user | Configurable in `app.py` |

### Key Metrics

| Metric | Formula | What It Tells You |
|--------|---------|-------------------|
| **AI Utilization Rate** | AI-attributed committed lines / AI lines written | Are generated lines making it into the codebase? |
| **Backfill Rate** | Rectification lines / total committed | How much committed code is fixing prior-month AI output? |
| **Carryover Buffer** | AI lines written - lines committed (carries forward) | Accumulated AI work not yet shipped |
| **Delivery Leverage** | Story points / AI cost (per Rs.1000) | Output per rupee of AI spend |
| **Cost per Ticket** | Total AI cost / Jira tickets completed | What does each deliverable cost in AI? |
| **AI Dependency Ratio** | AI-attributed lines / total GitHub lines | How much of shipped code is AI-generated? |

### Code Intelligence: Carryover Logic

A key insight in this platform: AI-written code that isn't committed in month N doesn't disappear. It **carries over** as a buffer into month N+1.

```
Month N:
  AI lines written: 7,000
  GitHub committed: 5,000
  → Carryover out: 2,000

Month N+1:
  AI lines written: 5,500
  Carryover in:     2,000
  Effective AI available: 7,500
  GitHub committed: 8,000 (of which 1,500 are rectifications)
  Effective new commits: 6,500
  AI attributed: min(6,500, 7,500) = 6,500
  Utilization rate: 6,500 / 7,500 = 86.7%
```

Rectification detection uses two heuristics:
- **Keyword match**: commit messages containing `fix`, `bug`, `patch`, `hotfix`, `revert`, `correct`, `rectif`, `amend`
- **PR back-reference**: commit references a PR number from the prior month (`fixes #123`, `closes #456`)

---

## Architecture

```
ai-efficiency-platform/
├── start.sh                 # One-command launcher
├── backend/
│   ├── app.py               # FastAPI backend (all logic here)
│   └── requirements.txt
├── frontend/
│   └── index.html           # React SPA dashboard (single file, no build step)
├── data/                    # Future: local data cache
└── exports/                 # Exported CSV files land here
```

**Backend** — Python FastAPI on port 8900  
**Frontend** — Single HTML file (React + inline CSS), served on port 8901

---

## Dashboard Views

| View | What You See |
|------|-------------|
| **Overview** | Org-wide AI spend, sessions, top/bottom users by token usage |
| **Team Drilldown** | Per-team metrics, member table with cost and usage breakdown |
| **User Profile** | Full per-user view: Cursor sessions, token usage, cost |
| **Cost Analysis** | Seat cost vs token cost, per-user spend table |
| **Code Intelligence** | AI utilization rate, carryover buffer, backfill rate |
| **Settings** | API key configuration, live/demo toggle |

---

## Connecting Real Data

### Step 1: Add your team roster

Edit the `USERS` list in `backend/app.py`. Each entry needs:

```python
{
    "id":           "EMP001",               # your internal ID
    "name":         "Alex Rivera",           # display name
    "title":        "SDE-2",                # job title
    "location":     "HQ",                   # city/office
    "team":         "Backend",              # team name
    "tools":        ["Cursor", "Claude"],   # seats they hold
    "cost_per_mo":  5300.0,                 # total monthly cost in your currency
    "cursor_email": "alex.r@yourco.com",    # Cursor login email (for token matching)
}
```

### Step 2: Update seat costs

```python
SEAT_COSTS = {
    "Cursor":  3500.0,   # your Cursor seat cost per month
    "Claude":  1800.0,   # your Claude seat cost per month
    "ChatGPT": 2000.0,   # your ChatGPT seat cost per month
}
```

### Step 3: Connect live APIs (optional)

Use the **Settings** page in the dashboard to enter API keys at runtime (keys stay in memory only, never written to disk).

Or edit `CONFIG` in `app.py` directly:

```python
CONFIG = {
    "claude":  {"api_key": "sk-ant-YOUR-KEY", "org_id": "org-YOUR-ORG", "enabled": True},
    "cursor":  {"api_key": "YOUR-CURSOR-KEY", "team_id": "YOUR-TEAM-ID", "enabled": True},
    "github":  {"token": "ghp_YOUR-TOKEN", "org": "your-github-org", "enabled": True},
    "jira":    {"base_url": "https://your-org.atlassian.net", "email": "you@yourco.com", "api_token": "YOUR-TOKEN", "enabled": True},
}
```

### Step 4: Add historical token data

Paste your Cursor admin usage export into the `CURSOR_TOKEN_DATA` dict in `app.py`, keyed by email address.

---

## API Reference

Base URL: `http://127.0.0.1:8900/api`  
Interactive docs: `http://127.0.0.1:8900/docs`

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/health` | GET | Service status |
| `/config` | GET | Integration status (keys masked) |
| `/users` | GET | All users. Optional `?team=Backend` |
| `/teams` | GET | Team summaries |
| `/user/{id}` | GET | Single user with cost breakdown |
| `/team/{name}` | GET | Team with member details |
| `/overview` | GET | Org-wide dashboard data |
| `/cost-breakdown` | GET | Per-user seat + token cost |
| `/code-intelligence` | GET | AI utilization + carryover data |
| `/code-intelligence/month/{YYYY-MM}` | GET | Monthly snapshot for all users |
| `/export` | GET | Download CSV of all data |
| `/sync` | POST | Trigger live data sync |
| `/sync/status` | GET | Poll sync progress |
| `/config/update` | POST | Update API keys |

All GET endpoints accept `?month=YYYY-MM`.

---

## Security

- Runs on `127.0.0.1` only. Not accessible from other machines on your network.
- No telemetry, no external calls (when using demo data).
- API keys entered via the Settings UI are in-memory only during runtime.
- Export CSVs save to your local filesystem only.

---

## Requirements

- Python 3.9+
- macOS or Linux (Windows: use WSL)
- No database, no Docker, no build step

---

## Planned Enhancements

- SQLite-backed time-series storage for historical trend analysis
- Automated data pull via cron/scheduled tasks
- Alerting when a user's utilization rate drops below threshold
- Sprint-over-sprint velocity comparison
- Excel export with formatting
- User management page (add/remove users without editing code)
- Docker support

---

## Contributing

Pull requests are welcome. For major changes, please open an issue first.

1. Fork the repo
2. Create your feature branch (`git checkout -b feature/my-feature`)
3. Commit your changes (`git commit -m 'Add my feature'`)
4. Push to the branch (`git push origin feature/my-feature`)
5. Open a Pull Request

---

## License

MIT — see [LICENSE](LICENSE)
