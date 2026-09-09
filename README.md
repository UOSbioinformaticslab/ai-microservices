# CRUK Datahub AI Microservice

This is a standalone, lightweight FastAPI microservice running on `http://localhost:8001` to handle Artificial Intelligence and third-party data processing tasks for the CRUK Datahub. 

> **Note:** This repository is private/optional. If you do not have access to it or do not have a Gemini API key, the core CRUK Datahub platform (`CRUK_datahub_landing_page`, `basic_backend`, `middle layer`, and `semantic-schema`) will run fully and seamlessly without it.

---

## 🚀 System Setup & Quick Start

### System Architecture Overview

The CRUK Metadata Catalogue consists of five inter-connected repositories:

1. **Frontend Landing Page** (`CRUK_datahub_landing_page`) — [`git@github.com:UOSbioinformaticslab/CRUK_datahub_landing_page.git`](https://github.com/UOSbioinformaticslab/CRUK_datahub_landing_page)
   * **Role**: React/Vite user interface running on `http://localhost:5173`. Provides dataset browsing, search, metadata upload forms, custodian management, and live schema documentation views.
2. **Basic Backend** (`basic/basic_backend`) — [`git@github.com:UOSbioinformaticslab/basic_backend.git`](https://github.com/UOSbioinformaticslab/basic_backend)
   * **Role**: Core FastAPI database backend running on `http://localhost:8000`. Manages Users, Teams, Datasets (JSON metadata blobs & draft states), Projects, Publications, Tools, and Team Invitations.
3. **Middle Layer Proxy** (`middle`) — [`git@github.com:UOSbioinformaticslab/cruk-middle-layer.git`](https://github.com/UOSbioinformaticslab/cruk-middle-layer)
   * **Role**: Administrative FastAPI service running on `http://localhost:8002`. Manages new Data Custodian team request applications (`TeamRequest`) and centralized system error logging (`ErrorLog`).
4. **CRUK Semantic Schema Viewer & Package** (`semantic-schema/cruk-semantic-schema`) — [`git@github.com:UOSbioinformaticslab/cruk-semantic-schema.git`](https://github.com/UOSbioinformaticslab/cruk-semantic-schema)
   * **Role**: React component library & standalone interactive UI for rendering the CRUK 1.0.0 semantic schema overlay dynamically fetched from HDRUK schemata.
5. **AI Microservices** (`ai/ai-microservices`) — *Optional / Private Repository* — [`git@github.com:UOSbioinformaticslab/ai-microservices.git`](https://github.com/UOSbioinformaticslab/ai-microservices) — *(You are here)*
   * **Role**: FastAPI AI microservice running on `http://localhost:8001`. Powered by Google Gemini API for intelligent metadata extraction, automated tagging, and semantic search assistance.

---

## Features

1. **Dataset Metadata Extraction**: Automatically parses uploaded documents (PDF, DOCX, PPTX, TXT, Excel) and uses Google's Gemini AI to extract structured metadata matching the Datahub schema.
2. **DOI Publication Lookup**: Fetches structured publication data directly from the Crossref API.
3. **Conversational Analytics (Chatbot)**: Provides a natural language interface for users to query datasets and projects in the database.
4. **AI Tool Discovery**: Uses Gemini AI and the GitHub REST API to automatically discover analytical tools, software, and repositories matching a dataset synopsis.

---

## Environment Setup (`.env` Configuration)

Before running the AI microservice, configure a `.env` file in this directory:

1. **Automatic Setup**: Running `./start_all.sh` will automatically create `.env` from `.env.example` if missing.
2. **Manual Setup**: Copy `.env.example` to `.env`:
   ```bash
   cp .env.example .env
   ```
3. **Variable Breakdown**:
   * `GEMINI_API_KEY`: Your Google Gemini API Key required for AI metadata extraction and conversational analytics.
   * *Note*: If `GEMINI_API_KEY` is left blank or unconfigured, the `./start_all.sh` script will gracefully skip starting Port 8001 without breaking the rest of the application.

Example `.env` configuration:

```env
# Optional - Leave blank if you do not have a Gemini API key
GEMINI_API_KEY="your-google-gemini-api-key"
```

---

## Running the Server Locally

To start the local development server on port 8001:

```bash
uvicorn main:app --reload --port 8001
```

To start the complete system together:

```bash
# From workspace root or CRUK_datahub_landing_page
./start_all.sh
```

View interactive API documentation at: [http://localhost:8001/docs](http://localhost:8001/docs)
