# AgentOps AI — VS Code me chalane ke steps

Zip extract karke folder VS Code me kholo. Do terminals chahiye (backend + frontend).

## 1. Backend (Windows PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
$env:PYTHONPATH = "backend"
uvicorn app.main:app --reload --port 8000
```

macOS/Linux: `. .venv/bin/activate && cp .env.example .env && PYTHONPATH=backend uvicorn app.main:app --reload --port 8000`

- API docs: http://localhost:8000/docs · health: `/healthz` · readiness: `/readyz` · metrics: `/metrics`
- Default DB SQLite hai (tables auto-create). Sab provider keys khaali ho to deterministic **mock** provider chalta hai.

## 2. Frontend (dusra terminal)

```powershell
cd frontend
npm install
npm run dev        # http://localhost:5173 (API ko 8000 pe proxy karta hai)
```

Production-style (ek hi port): `npm run build` karo, phir backend `frontend/dist` ko serve karega.

## 3. Live provider ke saath chalana

`.env` me `OPENAI_API_KEY` / `GROQ_API_KEY` / `ANTHROPIC_API_KEY` / `GEMINI_API_KEY` dalo (ya UI me Settings → Providers).
Phir Models page pe us provider ka model add karo (provider, model_name, tier, price per 1M tokens). Bina price wale model "unpriced" flag hote hain — cost guess nahi kiya jata.
**Note:** provider adapters sirf mocked HTTP se test hue hain; asli API pe pehli baar tum chala rahe ho, isliye koi error aaye to `Observability → LLM calls` me dikhega.

## 4. Postgres + Redis + Celery (Docker)

```powershell
copy .env.example .env      # SECRET_KEY ko >=32 char random value do
docker compose up --build   # api + worker + beat + postgres + redis
docker compose --profile observability up   # + prometheus + grafana
```

Migrations: `alembic upgrade head` (entrypoint khud chalata hai). Postgres RLS optional hai: migration 0002 + `ENABLE_RLS=true` + non-owner DB role.

## 5. Tests / lint

```powershell
$env:PYTHONPATH = "backend"; pytest -q ; ruff check backend tests
cd frontend; npx tsc --noEmit; npm run build
```
