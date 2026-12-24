# Z-Operator

Autonomous browser automation platform with an Obsidian Emerald control plane.

## Project Structure

```text
ZOperator/
├── frontend/      # React 19 + TypeScript + Vite + Tailwind CSS 4 UI
├── backend/       # FastAPI + SQLAlchemy + PostgreSQL + Alembic + Pytest
├── .gitignore
└── README.md
```

## Frontend

```bash
cd frontend
npm install
npm run dev
```

Production build:

```bash
cd frontend
npm run build
```

## Backend

```bash
cd backend
.\.venv\Scripts\activate
uvicorn app.main:app --reload --port 8000
```

Run backend tests:

```bash
cd backend
.\.venv\Scripts\pytest.exe -v
```

## Intelligent Browser & Form Automation Layers

- **Deterministic Playwright Engine (`backend/app/services/browser_engine.py`)**: Primary execution and DOM verification layer with adaptive locator self-healing (`backend/app/services/dom_intelligence.py`).
- **Stagehand 4.5.0 Fallback (`backend/app/services/stagehand_layer.py`)**: On-demand intelligent selector discovery (`observe()`) and accessibility-snapshot extraction (`extract()`) using local Chrome and existing Gemini configuration when Playwright's adaptive locators/extractors return no match on HTTP(S) pages.
- **Universal Form Intelligence (`backend/app/services/forms/`)**: Pluggable adapters (`GoogleFormsAdapter`, `GenericWebFormsAdapter`) for form inspection, required-field validation, Task Centre missing-answer collection, DOM verification, and human approval before submission.
