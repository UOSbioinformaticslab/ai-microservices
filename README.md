# CRUK Datahub AI Microservice

This is a standalone, lightweight FastAPI microservice designed to handle Artificial Intelligence and third-party data fetching tasks for the CRUK Datahub. 

By operating as an independent "middle layer," it ensures that the primary database and backend remain decoupled from proprietary AI algorithms and heavy document-parsing dependencies.

## Features
1. **Dataset Metadata Extraction**: Automatically parses uploaded documents (PDF, DOCX, PPTX, TXT, Excel) and uses Google's Gemini AI to extract structured metadata that matches the Datahub schema.
2. **DOI Publication Lookup**: Fetches structured publication data directly from the Crossref API (and prepares the payload for AI processing).
3. **Conversational Analytics (Chatbot)**: Provides a natural language interface for users to query datasets and projects in the database. 
   - Uses Gemini AI to construct SQLite queries.
   - Secures the endpoint using `slowapi` rate-limiting (5 requests/minute).
   - Validates Cloudflare Turnstile tokens to prevent automated bot abuse and manage API costs.

> **Note:** This microservice does *not* connect to the PostgreSQL database for extraction. However, the Conversational Analytics endpoint connects to a read-only SQLite database instance to answer user queries.

## Prerequisites

- Python 3.9+
- A Google Gemini API Key

## Local Setup & Installation

1. **Navigate to the microservice directory:**
   ```bash
   cd ai-microservice
   ```

2. **Create a virtual environment (Recommended):**
   ```bash
   python3 -m venv venv
   source venv/bin/activate  # On Mac/Linux
   ```

3. **Install the dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

4. **Set your Environment Variables:**
   You must provide a Gemini API key for the extraction endpoint to work. You can either export this in your terminal or create a `.env` file in this directory.
   ```bash
   export GEMINI_API_KEY="your-api-key-here"
   ```

## Running the Server Locally

To start the local development server, run:
```bash
uvicorn main:app --reload --port 8001
```

*We use **Port 8001** to ensure it does not conflict with the main backend which typically runs on Port 8000.*

Once running, you can view the interactive API documentation at:
[http://localhost:8001/docs](http://localhost:8001/docs)

## API Endpoints

- **`GET /`** - Health check.
- **`POST /api/extract-metadata`** - Accepts a `file` and optional `current_form_data`. Returns structured JSON matching the Datahub Dataset schema.
- **`POST /api/publications/from-doi`** - Accepts a JSON body `{"doi": "10.xxx"}` and returns a structured JSON payload for a publication.
