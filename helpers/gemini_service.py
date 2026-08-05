import os
import json
from google import genai
from google.genai import types
from dotenv import load_dotenv
from helpers.db_connector import execute_readonly_query

load_dotenv()

# Initialize Gemini Client
client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))
MODEL_ID = 'gemini-3.5-flash'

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
1. When asked a question, generate ONLY a valid SQLite query to answer the question. Do not include markdown formatting like ```sql. Just return the raw SQL string.
2. If the user asks a valid domain question (e.g., cancer research, clinical trials, medical guidelines) that is completely outside the scope of this database schema, return exactly the string: OFFER_WEB_SEARCH
3. If the user asks a completely off-topic question (e.g., food recipes, general chit-chat, unrelated topics), return exactly the string: REJECT_QUERY
4. The system will execute this SQL and return the raw JSON results to you in a follow-up prompt.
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
    response = client.models.generate_content(
        model=MODEL_ID,
        contents=prompt
    )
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
    
    Write a concise, helpful, and natural response answering the user's question based on this data. 
    Format it in plain text or simple markdown. Do not mention the SQL query or the JSON structure to the user, just give them the answer.
    """
    response = client.models.generate_content(
        model=MODEL_ID,
        contents=prompt
    )
    return response.text.strip()

def process_analytics_query(question: str, team_id: str = None, user_id: str = None, page_context: dict = None) -> dict:
    # 1. Generate SQL
    sql_query = generate_sql_for_question(question, page_context)
    print(f"Generated SQL: {sql_query}")
    
    if sql_query == "REJECT_QUERY":
        return {
            "success": True,
            "answer": "I am a specialized AI for the CRUK Datahub. I can only answer questions related to cancer research, clinical trials, datasets, and our platform.",
            "requires_search_confirmation": False,
            "sql_used": None,
            "raw_data": []
        }
        
    if sql_query == "OFFER_WEB_SEARCH":
        return {
            "success": True,
            "answer": "This information is not available within the database. Would you like me to search the internet for cancer research information?",
            "requires_search_confirmation": True,
            "sql_used": None,
            "raw_data": []
        }
        
    # 2. Execute SQL
    raw_results = execute_readonly_query(sql_query)
    print(f"Query Results: {raw_results}")
    
    # Extract matching IDs for filtering
    matching_ids = []
    for row in raw_results:
        if isinstance(row, dict) and 'datasetid' in row:
            matching_ids.append(row['datasetid'])
    matching_ids = list(set(matching_ids))
    
    # 3. Summarize
    answer = summarize_results(question, raw_results)
    
    # 4. Permissions check for Actions
    actions = []
    if team_id and matching_ids:
        # Mock ownership check: normally we'd check if `team_id` owns these datasets in the DB.
        # For demonstration of the feature, we assume the user has write access to the matched datasets.
        for did in matching_ids:
            actions.append({
                "type": "edit_dataset",
                "id": did,
                "label": f"Amend Dataset {did}"
            })

    return {
        "success": True,
        "answer": answer,
        "sql_used": sql_query,
        "raw_data": raw_results,
        "matching_ids": matching_ids,
        "actions": actions
    }

def perform_web_search(question: str) -> dict:
    search_prompt = f"""You are a specialized Cancer Research Datahub assistant. 
The user asked: '{question}'

If the question is completely unrelated to cancer research, datasets, medical data, or clinical trials, politely refuse to answer. Otherwise, use Google Search to find the answer and summarize it with citations."""

    response = client.models.generate_content(
        model=MODEL_ID,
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
