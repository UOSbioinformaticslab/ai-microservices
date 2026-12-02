from fastapi import APIRouter, HTTPException, Body, Request
from typing import Optional, List
import os
import json
import httpx
from pydantic import BaseModel
from google import genai
from google.genai import types
from ai_schemas import ToolsDiscoveryResponse
from helpers.db_connector import check_is_sandbox
import base64

router = APIRouter(
    prefix="/api/tools",
    tags=["AI Tool Discovery"]
)

class DiscoverRequest(BaseModel):
    dataset_name: str
    dataset_abstract: str
    team_id: Optional[int] = None

@router.post("/discover")
async def discover_tools(request: DiscoverRequest, raw_req: Request):
    if check_is_sandbox(team_id=request.team_id, header_flag=raw_req.headers.get("x-is-sandbox")):
        raise HTTPException(status_code=403, detail="AI Tool Discovery is disabled in Sandbox mode to conserve LLM resources.")

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise HTTPException(status_code=500, detail="GEMINI_API_KEY environment variable is not set.")

    # Initialize Gemini client
    client = genai.Client(api_key=api_key)

    prompt = f"""
    You are an expert bioinformatics AI assistant. Your task is to find GitHub repositories containing open-source software, tools, or analysis scripts that are used with, or related to, the following dataset.

    Dataset Name: {request.dataset_name}
    Dataset Abstract/Purpose: {request.dataset_abstract}

    Please provide links to github code that is associated with this dataset. 
    Only return valid, public github.com URLs. 
    OUTPUT INSTRUCTIONS: You must output ONLY a valid JSON array of strings containing the URLs. Do not include any other text.
    Example: ["https://github.com/example/repo"]
    If you cannot find any specific tools, you may return an empty list or infer well-known tools that perfectly match the abstract.
    """

    try:
        response = client.models.generate_content(
            model='gemini-2.5-flash',
            contents=prompt,
            config=types.GenerateContentConfig(
                tools=[{'google_search': {}}]
            ),
        )
        
        # Extract JSON array from response using regex
        import re
        match = re.search(r'\[.*\]', response.text, re.DOTALL)
        if match:
            github_urls = json.loads(match.group(0))
        else:
            github_urls = []
            
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Gemini API error: {str(e)}")

    discovered_tools = []
    
    # Process each GitHub URL using the GitHub REST API
    async with httpx.AsyncClient() as http_client:
        for url in github_urls:
            url = url.rstrip("/")
            parts = url.split("/")
            if len(parts) >= 5 and "github.com" in url:
                owner = parts[-2]
                repo = parts[-1]
                
                try:
                    # Fetch basic metadata
                    repo_api_url = f"https://api.github.com/repos/{owner}/{repo}"
                    repo_res = await http_client.get(repo_api_url, timeout=5.0)
                    
                    if repo_res.status_code == 200:
                        repo_data = repo_res.json()
                        
                        # Fetch languages for tech stack
                        languages_url = repo_data.get('languages_url')
                        tech_stack = ""
                        if languages_url:
                            lang_res = await http_client.get(languages_url, timeout=5.0)
                            if lang_res.status_code == 200:
                                langs = lang_res.json()
                                tech_stack = ", ".join(langs.keys())
                            
                        # Fetch README for results/insights
                        readme_res = await http_client.get(f"https://api.github.com/repos/{owner}/{repo}/readme", timeout=5.0)
                        results_insights = ""
                        if readme_res.status_code == 200:
                            readme_data = readme_res.json()
                            if 'content' in readme_data:
                                # decode base64 content
                                import base64
                                try:
                                    content = base64.b64decode(readme_data['content']).decode('utf-8')
                                    # Take first 3 paragraphs (roughly)
                                    paragraphs = [p for p in content.split('\\n\\n') if p.strip() and not p.startswith('#') and not p.startswith('[')]
                                    results_insights = "\\n\\n".join(paragraphs[:3])
                                except:
                                    pass
                                    
                        discovered_tools.append({
                            "name": repo_data.get('name', repo),
                            "url": url,
                            "description": repo_data.get('description', ''),
                            "associated_authors": owner,
                            "license": repo_data.get('license', {}).get('spdx_id', '') if repo_data.get('license') else '',
                            "tech_stack": tech_stack,
                            "results_insights": results_insights
                        })
                    else:
                        # If we get 403 or 404, just append the basic URL
                        discovered_tools.append({
                            "name": repo,
                            "url": url,
                            "description": "",
                            "associated_authors": owner,
                            "license": "",
                            "tech_stack": "",
                            "results_insights": ""
                        })
                except Exception as e:
                    # Network timeout or other error, fallback to basic info
                    discovered_tools.append({
                        "name": repo,
                        "url": url,
                        "description": "",
                        "associated_authors": owner,
                        "license": "",
                        "tech_stack": "",
                        "results_insights": ""
                    })

    return discovered_tools
