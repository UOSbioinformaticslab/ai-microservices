import os
import json
from google import genai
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
2. The system will execute this SQL and return the raw JSON results to you in a follow-up prompt.
"""

def generate_sql_for_question(question: str) -> str:
    prompt = f"{DB_SCHEMA_CONTEXT}\n\nUSER QUESTION: {question}\n\nGenerate the SQLite query:"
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

def process_analytics_query(question: str) -> dict:
    # 1. Generate SQL
    sql_query = generate_sql_for_question(question)
    print(f"Generated SQL: {sql_query}")
    
    # 2. Execute SQL
    raw_results = execute_readonly_query(sql_query)
    print(f"Query Results: {raw_results}")
    
    # 3. Summarize
    answer = summarize_results(question, raw_results)
    return {
        "success": True,
        "answer": answer,
        "sql_used": sql_query,
        "raw_data": raw_results
    }
