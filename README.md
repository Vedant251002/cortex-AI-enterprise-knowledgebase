# Cortex: AI Enterprise Knowledge Assistant

**Ask your company's documents a question in plain English, and get an answer with its source, while each person only sees what they are allowed to see.**

![Chat with cited answers](docs/screenshots/02-chat-analyst.png)

## In plain English

Staff waste hours hunting through shared drives for the right policy, report or procedure, and generic AI chatbots either cannot see private files or show them to the wrong people.

Cortex works like a private search assistant for a company:

1. **Upload documents** such as HR policies, finance reports, contracts and technical guides (PDF, Word, text or scanned images).
2. **Ask questions in everyday language**, for example "How many days a week can I work from home?"
3. **Get a short answer with the source** it came from, so anyone can check it.
4. **Access follows each person's role.** A finance analyst can ask about finance reports; a junior employee asking the same question is told there is no information, because those documents are never shown to them.
5. **Managers see everything that happened.** Every sign-in, upload and question is recorded, and a dashboard shows how much the assistant is used and what it costs.

**Who it is for:** companies, law and accounting firms, schools and hospitals that hold many internal documents and need answers fast without leaking confidential files.

## See it in action

![Asking questions as different users](docs/screenshots/demo.gif)

| Same question, junior employee: no access to finance files | Document library |
|---|---|
| ![Restricted answer](docs/screenshots/03-chat-viewer-restricted.png) | ![Documents](docs/screenshots/04-documents.png) |

| Activity log | Usage and cost dashboard |
|---|---|
| ![Audit trail](docs/screenshots/05-audit.png) | ![Usage analytics](docs/screenshots/06-usage.png) |

## Try it without Azure (demo mode)

Cortex normally runs on seven Azure services. To try it with no Azure account at all:

```bash
# backend
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload            # no .env needed: starts in demo mode

# frontend (second terminal)
cd frontend
npm install
npm run dev                              # http://localhost:5173
```

With no Azure OpenAI endpoint configured, the backend starts in demo mode (or set `DEMO_MODE=true`). Storage, search, document reading and the AI model are replaced by in-memory stand-ins in `backend/app/core/demo.py`, and the text files in `sample-documents/` are loaded at startup together with two weeks of sample usage. Answers are quoted sentences from the matching documents, each with its source number, so they never invent facts. Sign-in roles, access rules, the activity log and the usage dashboard work exactly as in the full version. Data resets when the server restarts, and scanned images need Azure for text recognition.

The screenshots above were taken in demo mode.

---

## What is this?

Cortex is a full-stack Retrieval-Augmented Generation (RAG) application that lets employees
upload internal documents — policies, financial reports, engineering specs, HR material — and
ask natural-language questions against them. Every answer is grounded in, and cited to, the
actual source content, so users get trustworthy answers instead of hallucinated ones.

## Why this project

Enterprises sit on large volumes of internal knowledge scattered across PDFs, Word docs, and
scanned files that employees can't easily search or ask questions of. Generic AI chatbots either
don't have access to this private data or, if given naive access, ignore who's allowed to see
what. Cortex solves both problems at once: it makes internal knowledge conversational, while
enforcing role-based access so people only ever get answers grounded in documents they're
actually authorized to see — with every action logged for accountability.

## What it delivers

- **Conversational search over private documents** — upload a file and chat with it in plain
  English, with every answer citing the exact source passages it came from.
- **Role-based access control (RBAC)** — three roles (`admin`, `analyst`, `viewer`), each scoped
  to specific document categories, enforced independently at the API layer, the search/retrieval
  layer, and the UI — so restricted content never even reaches the AI model for an unauthorized
  user.
- **Append-only audit trail** — every login, upload, deletion, chat query, access denial, and
  admin action is permanently logged for compliance and traceability.
- **Per-user usage & cost tracking** — token consumption is tracked per user, per day, with
  configurable cost-per-token rates and daily quotas, so AI spend stays visible and controllable.
- **Production-oriented engineering** — built end-to-end on Azure (OpenAI, AI Search, Document
  Intelligence, Blob Storage, Cosmos DB, Content Safety, Key Vault), containerized with Docker,
  covered by an automated test suite, and wired into a CI pipeline.

## Tech Stack

| Layer | Technology |
|---|---|
| Backend | FastAPI (async), Pydantic v2, Python |
| Frontend | React 18, TypeScript, Vite, Tailwind CSS |
| AI | Azure OpenAI (chat + embeddings), Azure AI Search (hybrid retrieval) |
| Document processing | Azure AI Document Intelligence (OCR + layout extraction) |
| Data | Azure Blob Storage, Azure Cosmos DB |
| Safety & Ops | Azure AI Content Safety, Azure Key Vault, Application Insights |

For a full technical deep-dive — architecture diagram, RBAC/audit/usage internals, Azure
provisioning steps, API reference, setup instructions, and known limitations — see
[`docs/architecture.md`](docs/architecture.md).
