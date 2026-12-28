# CodeChronicle

Historical Canadian Building Code Search — find the exact in-force code wording for buildings constructed or renovated at specific dates, with full amending-regulation provenance.

## Quick Start

```bash
# Clone and enter directory
cd CodeChronicle

# Create virtual environment
python -m venv venv
venv\Scripts\activate  # Windows
# source venv/bin/activate  # Linux/Mac

# Install dependencies
pip install -e ".[dev]"

# Create .env from template
copy .env.example .env
# Edit .env with your API keys and DATABASE_URL

# Start local PostgreSQL (optional, via Docker)
docker-compose up -d

# Run migrations
python manage.py migrate

# Build Tailwind CSS (v4.3.0 standalone CLI)
./tailwindcss -i static/css/input.css -o static/css/tailwind.css --minify

# Create superuser & run development server
python manage.py createsuperuser
python manage.py runserver
```

## Project Structure

Packages are layered in dependency order (each imports downward only):

```text
CodeChronicle/
├── code_chronicle/     # Django project settings (base, development, production)
├── shared/             # Low-level utilities (dates, IP, email, HTML, cache locks)
├── data/               # Fixed reference data (keywords, synonyms, limits, applicability)
├── core/               # Django models, migrations, admin
├── accounts/           # Access gating, teams, pricing, allauth adapters
├── telemetry/          # Engagement events, insights, reading ledger
├── corpus/             # Permalinks, SEO, subtrees, citations, lineage, verification, printing
├── search/             # Search service, BM25F engine, LLM query parser, formatters
├── web/                # URLs, middleware, frontend views, Django Ninja API (/api/*)
├── static/             # CSS (Tailwind v4 input.css, landing.css, elaws.css), JS, vendored scripts
├── templates/          # Django templates and HTMX partials
└── tests/              # Pytest suite (mirrored per package)
```

## Environment Variables

See `.env.example` for required configuration (`DATABASE_URL`, `ANTHROPIC_API_KEY`, `CLAUDE_MODEL`, etc.).

## License

MIT
