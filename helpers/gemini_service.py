import os
import json
import time
import threading
from datetime import datetime, timezone
from google import genai
from google.genai import types
from dotenv import load_dotenv
from helpers.db_connector import execute_readonly_query, get_db_dialect
from helpers.probe import discover_working_models

load_dotenv()

# Lazy Gemini Client helper
def get_client():
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise ValueError("GEMINI_API_KEY environment variable is not set.")
    return genai.Client(api_key=api_key)

PRIMARY_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
FALLBACK_MODELS = [
    model for model in [
        PRIMARY_MODEL,
        os.getenv("GEMINI_FALLBACK_MODEL", "gemini-3.5-flash-lite"),
        "gemini-3.5-flash"
    ] if model
]
MODEL_CANDIDATES = list(dict.fromkeys(FALLBACK_MODELS))
MODEL_ID = PRIMARY_MODEL

_model_lock = threading.Lock()
_needs_rediscovery = False
_last_rediscovery_ts = 0.0
_REDISCOVERY_COOLDOWN_SECONDS = 60.0


def get_active_models() -> list[str]:
    """Return a thread-safe snapshot of the current active model candidates."""
    with _model_lock:
        return list(MODEL_CANDIDATES)


def _is_not_found_error(err: Exception) -> bool:
    msg = str(err)
    return "404" in msg or "NOT_FOUND" in msg


def refresh_working_models(reason: str = "scheduled", max_working: int = 3) -> list[str]:
    """
    Probe the Gemini API for working models (flash-lite first, excluding pro)
    and update MODEL_CANDIDATES / MODEL_ID.
    """
    global MODEL_CANDIDATES, MODEL_ID, _needs_rediscovery, _last_rediscovery_ts

    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        discovered = discover_working_models(max_working=max_working, verbose=False)
    except Exception as e:
        print(f"[Gemini Service] [{ts}] [{reason}] Model probe failed: {e}. Keeping current models: {get_active_models()}")
        return get_active_models()

    if not discovered:
        print(f"[Gemini Service] [{ts}] [{reason}] Model probe found no working models. Keeping current models: {get_active_models()}")
        return get_active_models()

    with _model_lock:
        MODEL_CANDIDATES = discovered
        MODEL_ID = discovered[0]
        _last_rediscovery_ts = time.monotonic()
        if reason != "404-active-recovery":
            _needs_rediscovery = False

    print(
        f"[Gemini Service] [{ts}] [{reason}] Current working model: '{discovered[0]}' "
        f"(fallbacks: {discovered[1:]})"
    )
    return list(discovered)


def _evict_model_on_404(model: str) -> bool:
    """Remove a 404 model from MODEL_CANDIDATES and flag for active rediscovery. Returns True if list is now empty."""
    global MODEL_ID, _needs_rediscovery
    with _model_lock:
        if model in MODEL_CANDIDATES:
            MODEL_CANDIDATES.remove(model)
        MODEL_ID = MODEL_CANDIDATES[0] if MODEL_CANDIDATES else None
        _needs_rediscovery = True
        return len(MODEL_CANDIDATES) == 0


def generate_content_with_fallback(contents, config=None, models=None):
    """
    Attempts content generation using the primary model and gracefully falls back to secondary models
    if high-demand errors (503 UNAVAILABLE), rate limits, or server errors occur.
    If a model returns 404 NOT_FOUND, it is evicted and active rediscovery runs until the scheduled probe.
    """
    if models is not None:
        candidate_models = list(models)
    else:
        should_rediscover = False
        with _model_lock:
            if _needs_rediscovery and (
                not MODEL_CANDIDATES
                or (time.monotonic() - _last_rediscovery_ts) >= _REDISCOVERY_COOLDOWN_SECONDS
            ):
                should_rediscover = True
        if should_rediscover:
            refresh_working_models(reason="404-active-recovery")
        candidate_models = get_active_models()

    last_error = None
    tried = set()

    for model in candidate_models:
        tried.add(model)
        try:
            client = get_client()  # Fresh client ensures clean connection state on retries
            kwargs = {"model": model, "contents": contents}
            if config:
                kwargs["config"] = config
            return client.models.generate_content(**kwargs)
        except Exception as e:
            last_error = e
            print(f"[Gemini Service] Warning: model '{model}' failed: {e}. Trying fallback...")
            if models is None and _is_not_found_error(e):
                list_empty = _evict_model_on_404(model)
                print(
                    f"[Gemini Service] Evicted '{model}' after 404 NOT_FOUND; "
                    "active rediscovery enabled until next scheduled probe."
                )
                if list_empty:
                    refreshed = refresh_working_models(reason="404-active-recovery")
                    for new_model in refreshed:
                        if new_model in tried:
                            continue
                        tried.add(new_model)
                        try:
                            client = get_client()
                            kwargs = {"model": new_model, "contents": contents}
                            if config:
                                kwargs["config"] = config
                            return client.models.generate_content(**kwargs)
                        except Exception as retry_err:
                            last_error = retry_err
                            print(f"[Gemini Service] Warning: recovered model '{new_model}' failed: {retry_err}.")
            continue

    raise last_error


def _build_db_schema_context(dialect: str) -> str:
    if dialect == "postgres":
        json_guidance = """To extract data from `metadata_blob` (PostgreSQL `json` column), you MUST use PostgreSQL JSON/JSONB syntax — NEVER SQLite's `json_extract()` or `json_each()`!
Examples for PostgreSQL:
- Text extraction: `metadata_blob::jsonb->'summary'->>'title'` or `json_extract_path_text(metadata_blob::json, 'summary', 'title')`
- Numeric cast: `(metadata_blob::jsonb->'summary'->>'populationSize')::int`
- Array iteration (ALWAYS guard `jsonb_array_elements` with `jsonb_typeof(...) = 'array'` first so objects or nulls do not throw `cannot extract elements from an object`):
  `jsonb_typeof(metadata_blob::jsonb->'otherDataTypes') = 'array' AND EXISTS (SELECT 1 FROM jsonb_array_elements(metadata_blob::jsonb->'otherDataTypes') AS item WHERE ...)`
- Structural metadata tables (`structuralMetadata` is an object with a `tables` array, though older rows may have a top-level array):
  `jsonb_typeof(metadata_blob::jsonb->'structuralMetadata'->'tables') = 'array' AND EXISTS (SELECT 1 FROM jsonb_array_elements(metadata_blob::jsonb->'structuralMetadata'->'tables') AS tbl WHERE ...)`
- Case-insensitive search: `ILIKE`"""
        sql_engine_name = "PostgreSQL"
        title_expr = "metadata_blob::jsonb->'summary'->>'title'"
        pid_expr = "metadata_blob::jsonb->'projectGrants'->0->>'pid'"
        proj_name_expr = "metadata_blob::jsonb->'projectGrants'->0->>'projectGrantName'"
    else:
        json_guidance = "To extract data from `metadata_blob`, you MUST use SQLite JSON functions like JSON_EXTRACT(metadata_blob, '$.summary.title') or json_each()."
        sql_engine_name = "SQLite"
        title_expr = "json_extract(metadata_blob, '$.summary.title')"
        pid_expr = "json_extract(metadata_blob, '$.projectGrants[0].pid')"
        proj_name_expr = "json_extract(metadata_blob, '$.projectGrants[0].projectGrantName')"

    return f"""
You are an expert Data Analyst AI for the CRUK Datahub.
You answer user questions by writing {sql_engine_name} queries against the database, running them, and summarizing the results.

The database contains a table called `datasets` with the following schema:
CREATE TABLE datasets (
    id INTEGER PRIMARY KEY,
    datasetid VARCHAR,
    metadata_blob TEXT, -- A JSON string/object conforming to the CRUK dataset schema
    active BOOLEAN,
    status VARCHAR
);

The `metadata_blob` contains rich JSON. Here is an example of its structure:
{{
  "summary": {{
    "title": "TRACERx (Lung)",
    "populationSize": 1200,
    "leadResearcher": "Prof. Charles Swanton",
    "leadResearchInstitute": "The Francis Crick Institute"
  }},
  "demographicFrequency": {{
    "ethnicity": [
      {{ "bin": "White", "count": 1000 }}
    ]
  }},
  "otherDataTypes": [
    {{ "format": "BAM" }}
  ],
  "structuralMetadata": {{
    "tables": [
      {{ "name": "PATIENTS", "columns": [...] }}
    ]
  }}
}}

{json_guidance}

INSTRUCTIONS:
1. When asked a question, generate ONLY a valid {sql_engine_name} query to answer the question. Do not include markdown formatting like ```sql. Just return the raw SQL string.
2. If the user asks a question about datasets, projects, publications, or tools within the CRUK Datahub, but the detailed information might not be fully available in the database schema, return exactly the string: OFFER_WEB_SEARCH
3. If the user asks a question that is NOT specifically related to the datasets, projects, publications, or tools within the database (including general medical questions, cancer survival rates, general chit-chat, or anything else), return exactly the string: REJECT_QUERY
4. The system will execute this SQL and return the raw JSON results to you in a follow-up prompt.
5. IMPORTANT: Always include the integer `id` column in your SELECT statement. This is required to generate clickable links to the datasets.
6. IMPORTANT: To provide nice button labels, you MUST extract the dataset title as `entity_name` (e.g., {title_expr} as entity_name).
7. IMPORTANT: If your query is about projects, you MUST also extract the project `pid` using `{pid_expr} as pid`, and the project name as `entity_name` (e.g., {proj_name_expr} as entity_name).
8. IMPORTANT: Do NOT manually list out the dataset/project names in your markdown response. The system will generate buttons for them automatically below your text based on the SQL results.
"""


def _strip_sql_markdown(sql: str) -> str:
    """Strip optional markdown code fences from a model-generated SQL string."""
    sql = sql.strip()
    if sql.startswith("```sql"):
        sql = sql[6:]
    elif sql.startswith("```"):
        sql = sql[3:]
    if sql.endswith("```"):
        sql = sql[:-3]
    return sql.strip()


def generate_sql_for_question(question: str, page_context: dict = None, error_context: dict = None) -> str:
    dialect = get_db_dialect()
    context_str = _build_db_schema_context(dialect)
    
    if page_context:
        page = page_context.get("page")
        entity_id = page_context.get("entity_id")
        
        if page == "dataset_detail" and entity_id:
            context_str += f"\n\nCRITICAL CONTEXT: The user is currently viewing the specific dataset with ID/datasetid '{entity_id}'. If they ask a generic question like 'does it have X', they are referring to this specific dataset. You MUST construct your SQL to filter specifically for id={entity_id} or datasetid='{entity_id}' unless the user explicitly asks about ALL datasets."
        elif page == "project_detail" and entity_id:
            context_str += f"\n\nCRITICAL CONTEXT: The user is currently viewing the specific project with ID '{entity_id}'. If they ask a generic question, filter your SQL specifically for this project unless explicitly asked otherwise."
        elif page == "datasets_list":
            context_str += f"\n\nCRITICAL CONTEXT: The user is currently browsing the full list of datasets. Answer accordingly."

    dialect_label = "PostgreSQL" if dialect == "postgres" else "SQLite"
    prompt = f"{context_str}\n\nUSER QUESTION: {question}\n\nGenerate the {dialect_label} query:"
    if error_context:
        prompt += (
            f"\n\nPREVIOUS ATTEMPT FAILED:\n"
            f"Failed SQL: {error_context['failed_sql']}\n"
            f"Database Error: {error_context['error']}\n"
            f"Fix the {dialect_label} query to resolve this error (e.g., guard jsonb_array_elements with jsonb_typeof(...) = 'array' or fix JSON paths) and return ONLY the corrected raw SQL:"
        )
    response = generate_content_with_fallback(contents=prompt)
    return _strip_sql_markdown(response.text)

def summarize_results(question: str, raw_results: list) -> str:
    prompt = f"""
    The user asked: "{question}"
    
    The database returned the following JSON result:
    {json.dumps(raw_results, indent=2)}
    
    Write an EXTREMELY concise response answering the user's question based on this data. 
    Format it in plain text or simple markdown. 
    CRITICAL INSTRUCTIONS:
    1. Do not mention the SQL query or the JSON structure.
    2. Keep it to 1-2 sentences maximum.
    3. Do NOT include conversational filler or preamble like "Here are the datasets..." or "I found the following...". Just give the direct answer.
    """
    response = generate_content_with_fallback(contents=prompt)
    return response.text.strip()

def _special_query_response(sentinel: str) -> dict | None:
    """Return a canned response dict when the model returns a control sentinel."""
    if sentinel == "REJECT_QUERY":
        return {
            "success": True,
            "answer": "I am a specialized AI for the CRUK Datahub. I can only answer questions related to the datasets, projects, publications, and tools within our database. If you notice any symptoms that are not normal for you speak to a GP or go to https://www.nhs.uk/conditions/cancer/",
            "requires_search_confirmation": False,
            "sql_used": None,
            "raw_data": []
        }
    if sentinel == "OFFER_WEB_SEARCH":
        return {
            "success": True,
            "answer": "This information is not directly available within the database. Would you like me to search the internet for more details about this dataset/project?",
            "requires_search_confirmation": True,
            "sql_used": None,
            "raw_data": []
        }
    return None


def process_analytics_query(question: str, team_id: str = None, user_id: str = None, page_context: dict = None) -> dict:
    # 1. Generate SQL
    sql_query = generate_sql_for_question(question, page_context)
    print(f"Generated SQL: {sql_query}")

    special_resp = _special_query_response(sql_query)
    if special_resp:
        return special_resp

    # 2. Execute SQL (retry once with error feedback if database execution fails)
    try:
        raw_results = execute_readonly_query(sql_query)
    except ValueError as e:
        error_msg = str(e)
        if not error_msg.startswith("SQL Execution Error:"):
            raise
        print(f"SQL execution failed, attempting self-correction: {error_msg}")
        sql_query = generate_sql_for_question(
            question,
            page_context,
            error_context={"failed_sql": sql_query, "error": error_msg},
        )
        print(f"Retried SQL: {sql_query}")
        special_resp = _special_query_response(sql_query)
        if special_resp:
            return special_resp
        raw_results = execute_readonly_query(sql_query)
    print(f"Query Results: {raw_results}")
    
    # Extract matching IDs and their names for filtering
    matching_dataset_map = {}
    matching_project_map = {}
    for row in raw_results:
        if isinstance(row, dict):
            entity_name = row.get('entity_name')
            if 'id' in row:
                did = row['id']
                if did not in matching_dataset_map or not matching_dataset_map[did]:
                    matching_dataset_map[did] = entity_name
            if 'pid' in row:
                pid = row['pid']
                if pid not in matching_project_map or not matching_project_map[pid]:
                    matching_project_map[pid] = entity_name
                    
    # 3. Summarize
    answer = summarize_results(question, raw_results)
    
    # 4. Generate View Actions for matched datasets and projects
    actions = []
    if matching_project_map:
        for pid, name in matching_project_map.items():
            if pid: # Ignore None
                label = name if name else f"View Project {pid}"
                actions.append({
                    "type": "view_project",
                    "id": pid,
                    "label": label
                })
    elif matching_dataset_map:
        for did, name in matching_dataset_map.items():
            label = name if name else f"View Dataset {did}"
            actions.append({
                "type": "view_dataset",
                "id": did,
                "label": label
            })

    return {
        "success": True,
        "answer": answer,
        "sql_used": sql_query,
        "raw_data": raw_results,
        "matching_ids": list(matching_dataset_map.keys()),
        "actions": actions
    }

def perform_web_search(question: str) -> dict:
    search_prompt = f"""You are a specialized Cancer Research Datahub assistant. 
The user asked: '{question}'

If the question is NOT specifically related to datasets, projects, publications, or tools within the CRUK Datahub, politely refuse to answer. Do NOT answer general medical questions or provide general information. Otherwise, use Google Search to find the detailed information and summarize it with citations."""

    response = generate_content_with_fallback(
        contents=search_prompt,
        config=types.GenerateContentConfig(
            tools=[{"google_search": {}}]
        )
    )
    
    citations = []
    try:
        if response.candidates and response.candidates[0].grounding_metadata:
            chunks = response.candidates[0].grounding_metadata.grounding_chunks
            if chunks:
                for chunk in chunks:
                    if hasattr(chunk, 'web') and chunk.web:
                        citations.append({
                            "title": chunk.web.title,
                            "url": chunk.web.uri
                        })
    except Exception as e:
        print("Error extracting citations:", e)

    # Remove duplicates from citations based on URL
    unique_citations = []
    seen_urls = set()
    for c in citations:
        if c["url"] not in seen_urls:
            seen_urls.add(c["url"])
            unique_citations.append(c)
        
    return {
        "success": True,
        "answer": response.text.strip(),
        "sql_used": None,
        "raw_data": [],
        "citations": unique_citations
    }
