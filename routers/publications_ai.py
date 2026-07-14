from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import Optional, List
import httpx

router = APIRouter(
    prefix="/api/publications",
    tags=["Publications AI"]
)

class DOICreateRequest(BaseModel):
    doi: str
    team_id: Optional[int] = None

class PublicationCreateResponse(BaseModel):
    paper_title: str
    authors: List[str]
    year_of_publication: str
    paper_doi: str
    journal_name: str
    abstract: Optional[str] = None
    url: Optional[str] = None
    team_id: Optional[int] = None

@router.post("/from-doi", response_model=PublicationCreateResponse)
async def fetch_publication_from_doi(request: DOICreateRequest):
    print("\n" + "=" * 40)
    print(f"📥 MICROSERVICE: RECEIVED POST: PUBLICATION FROM DOI")
    print(f"DOI: {request.doi}")
    print("=" * 40 + "\n")

    # -------------------------------------------------------------------
    # Fetch from Crossref
    # -------------------------------------------------------------------
    url = f"https://api.crossref.org/works/{request.doi}"

    async with httpx.AsyncClient() as client:
        response = await client.get(url)

    if response.status_code != 200:
        raise HTTPException(status_code=404, detail="DOI not found or external API error.")

    data = response.json().get("message", {})
    print("Got data from Crossref")

    title = data.get("title", [""])[0] if data.get("title") else "Unknown Title"
    author_dict = data.get("author", [])
    if author_dict:
        authors = [f"{author.get('family', author.get('name', ''))}, {author.get('given', '')}".strip(", ") for author in author_dict]
    else:
        authors = []

    published_info = data.get("published-print") or data.get("published-online") or {}
    date_parts = published_info.get("date-parts", [[]])[0]
    year = str(date_parts[0]) if date_parts else "Unknown"

    journal = data.get("container-title", [""])[0] if data.get("container-title") else "Unknown Journal"
    abstract = data.get("abstract", None)
    paper_url = data.get("URL", f"https://doi.org/{request.doi}")
    paper_doi = data.get("DOI", request.doi)

    return PublicationCreateResponse(
        paper_title=title,
        authors=authors,
        year_of_publication=year,
        paper_doi=paper_doi,
        journal_name=journal,
        abstract=abstract,
        url=paper_url,
        team_id=request.team_id
    )
