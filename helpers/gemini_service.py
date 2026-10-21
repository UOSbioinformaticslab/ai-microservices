import os
import json
from google import genai
from google.genai import types
from dotenv import load_dotenv
from helpers.db_connector import execute_readonly_query

load_dotenv()

# Lazy Gemini Client helper
def get_client():
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise ValueError("GEMINI_API_KEY environment variable is not set.")
    return genai.Client(api_key=api_key)

PRIMARY_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
FALLBACK_MODELS = [
    model for model in [
        PRIMARY_MODEL,
        os.getenv("GEMINI_FALLBACK_MODEL", "gemini-2.5-flash-lite"),
        "gemini-3.5-flash-lite",
        "gemini-3.5-flash"
    ] if model
]
MODEL_CANDIDATES = list(dict.fromkeys(FALLBACK_MODELS))
MODEL_ID = PRIMARY_MODEL

def generate_content_with_fallback(contents, config=None, models=None):
    """
    Attempts content generation using the primary model and gracefully falls back to secondary models
    if high-demand errors (503 UNAVAILABLE), rate limits, or server errors occur.
    """
    candidate_models = models or MODEL_CANDIDATES
    last_error = None

    for model in candidate_models:
        try:
            client = get_client()  # Fresh client ensures clean connection state on retries
            kwargs = {"model": model, "contents": contents}
            if config:
                kwargs["config"] = config
            return client.models.generate_content(**kwargs)
        except Exception as e:
            last_error = e
            print(f"[Gemini Service] Warning: model '{model}' failed: {e}. Trying fallback...")
            continue

    raise last_error


DB_SCHEMA_CONTEXT = """
You are an expert Data Analyst AI for the CRUK Datahub. 
You answer user questions by writing SQLite queries against the database, running them, and summarizing the results.

The database contains a table called `datasets` with the following schema:
CREATE TABLE datasets (
    id INTEGER PRIMARY KEY,
    datasetid VARCHAR,
    metadata_blob TEXT, -- A JSON string conforming to the CRUK dataset schema
    active BOOLEAN,
    status VARCHAR
);

The `metadata_blob` contains rich JSON. Here is an example of its structure:
{
  "summary": {
    "title": "TRACERx (Lung)",
    "populationSize": 1200,
    "leadResearcher": "Prof. Charles Swanton",
    "leadResearchInstitute": "The Francis Crick Institute"
  },
  "demographicFrequency": {
    "ethnicity": [
      { "bin": "White", "count": 1000 }
    ]
  },
  "otherDataTypes": [
    { "format": "BAM" }
  ],
  "structuralMetadata": [
    { "name": "PATIENTS", "columns": [...] }
  ]
}

To extract data from `metadata_blob`, you MUST use SQLite JSON functions like JSON_EXTRACT(metadata_blob, '$.summary.title') or json_each().

INSTRUCTIONS:
0. If the user asks more than one distinct question or requests multiple independent result sets (e.g. "Which datasets have X, and what is Y in dataset Z?"), return exactly the string: NON_SINGULAR_QUERY. (Note: A single question with multiple filter conditions, like "Which datasets are about lung cancer and have BAM files?", is a single question and should generate a SQL query.)
1. When asked a question, generate ONLY a valid SQLite query to answer the question. Do not include markdown formatting like ```sql. Just return the raw SQL string.
2. If the user asks a question about datasets, projects, publications, or tools within the CRUK Datahub, but the detailed information might not be fully available in the database schema, return exactly the string: OFFER_WEB_SEARCH
3. If the user asks a question that is NOT specifically related to the datasets, projects, publications, or tools within the database (including general medical questions, cancer survival rates, general chit-chat, or anything else), return exactly the string: REJECT_QUERY
4. The system will execute this SQL and return the raw JSON results to you in a follow-up prompt.
5. IMPORTANT: Always include the integer `id` column in your SELECT statement. This is required to generate clickable links to the datasets.
6. IMPORTANT: To provide nice button labels, you MUST extract the dataset title as `entity_name` (e.g., json_extract(metadata_blob, '$.summary.title') as entity_name).
7. IMPORTANT: If your query is about projects, you MUST also extract the project `pid` using `json_extract(metadata_blob, '$.projectGrants[0].pid') as pid`, and the project name as `entity_name` (e.g., json_extract(metadata_blob, '$.projectGrants[0].projectGrantName') as entity_name).
8. IMPORTANT: Do NOT manually list out the dataset/project names in your markdown response. The system will generate buttons for them automatically below your text based on the SQL results.
"""

def generate_sql_for_question(question: str, page_context: dict = None) -> str:
    context_str = DB_SCHEMA_CONTEXT
    
    if page_context:
        page = page_context.get("page")
        entity_id = page_context.get("entity_id")

        if page == "dataset_detail" and entity_id:
            context_str += f"\n\nCRITICAL CONTEXT: The user is currently viewing the specific dataset with ID/datasetid '{entity_id}'. If they ask a generic question like 'does it have X', they are referring to this specific dataset. You MUST construct your SQL to filter specifically for id={entity_id} or datasetid='{entity_id}' unless the user explicitly asks about ALL datasets."
        elif page == "project_detail" and entity_id:
            context_str += f"\n\nCRITICAL CONTEXT: The user is currently viewing the specific project with ID '{entity_id}'. If they ask a generic question, filter your SQL specifically for this project unless explicitly asked otherwise."
        elif page == "datasets_list":
            context_str += f"\n\nCRITICAL CONTEXT: The user is currently browsing the full list of datasets. Answer accordingly."

    prompt = f"{context_str}\n\nUSER QUESTION: {question}\n\nGenerate the SQLite query:"
    response = generate_content_with_fallback(contents=prompt)
    sql = response.text.strip()
    # Strip markdown if Gemini accidentally included it
    if sql.startswith("```sql"):
        sql = sql[6:]
    if sql.startswith("```"):
        sql = sql[3:]
    if sql.endswith("```"):
        sql = sql[:-3]
    return sql.strip()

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

def process_analytics_query(question: str, team_id: str = None, user_id: str = None, page_context: dict = None) -> dict:
    # 1. Generate SQL
    sql_query = generate_sql_for_question(question, page_context)
    print(f"Generated SQL: {sql_query}")
    
    if sql_query == "NON_SINGULAR_QUERY":
        return {
            "success": True,
            "answer": "Please ask one question at a time.",
            "requires_search_confirmation": False,
            "sql_used": None,
            "raw_data": []
        }

    if sql_query == "REJECT_QUERY":
        return {
            "success": True,
            "answer": "I am a specialized AI for the CRUK Datahub. I can only answer questions related to the datasets, projects, publications, and tools within our database. If you notice any symptoms that are not normal for you speak to a GP or go to https://www.nhs.uk/conditions/cancer/",
            "requires_search_confirmation": False,
            "sql_used": None,
            "raw_data": []
        }
        
    if sql_query == "OFFER_WEB_SEARCH":
        return {
            "success": True,
            "answer": "This information is not directly available within the database. Would you like me to search the internet for more details about this dataset/project?",
            "requires_search_confirmation": True,
            "sql_used": None,
            "raw_data": []
        }
        
    # 2. Execute SQL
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
