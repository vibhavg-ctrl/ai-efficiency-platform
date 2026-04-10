# Contributing

Thank you for your interest in contributing to AI Efficiency Intelligence Platform!

## Development Setup

```bash
git clone https://github.com/YOUR_USERNAME/ai-efficiency-platform.git
cd ai-efficiency-platform
pip install fastapi uvicorn pydantic httpx
bash start.sh
```

## Project Structure

- `backend/app.py` — All backend logic: data models, API routes, live connectors
- `frontend/index.html` — Single-file React dashboard (no build step)
- `start.sh` — Launcher script

## Making Changes

### Backend
The backend is a single FastAPI file. Key sections (marked with `# ──` comments):
- `CONFIG` — API key configuration
- `USERS` / `CURSOR_TOKEN_DATA` — Demo seed data
- `DEMO_CODE_METRICS_RAW` — Code intelligence demo data
- Live connector functions: `fetch_cursor_live`, `fetch_claude_live`, `fetch_github_detailed_live`, `fetch_jira_live`
- Route handlers starting with `@app.get` / `@app.post`

### Frontend
The frontend is vanilla React loaded via CDN (no build step). Edit `frontend/index.html` directly. The file is self-contained — CSS, JS, and HTML all in one file.

## Code Style

- Python: follow PEP 8, use type hints where practical
- Keep functions focused — prefer small, named helpers over inline logic
- Comment non-obvious sections, especially the carryover/rectification math

## Pull Request Process

1. Fork the repo and create a branch from `main`
2. Make your changes
3. Test locally with `bash start.sh`
4. Open a PR with a clear description of what changed and why

## Sensitive Data

Never commit real employee names, emails, API keys, or usage data. The demo seed data in `app.py` uses fictional names and generic email addresses. Keep it that way.

## Reporting Issues

Use the GitHub Issues tab. Bug reports should include your OS, Python version, and steps to reproduce.
