from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import Optional, List
import httpx
import re
import urllib.parse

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


def extract_year(data: dict) -> str:
    """Extracts publication year from Crossref metadata across all possible date fields (print, online, posted, published, issued, created)."""
    date_sources = [
        data.get("published-print"),
        data.get("published-online"),
        data.get("posted"),
        data.get("published"),
        data.get("issued"),
        data.get("created")
    ]
    for source in date_sources:
        if source and isinstance(source, dict):
            date_parts = source.get("date-parts", [[]])
            if date_parts and date_parts[0] and date_parts[0][0]:
                return str(date_parts[0][0])
    return "Unknown"


def clean_abstract(abstract_str: Optional[str]) -> Optional[str]:
    """Strips XML/JATS tags from abstracts."""
    if not abstract_str:
        return None
    cleaned = re.sub(r'</?jats:[^>]+>', '', abstract_str)
    cleaned = re.sub(r'<[^>]+>', '', cleaned)
    return cleaned.strip()


@router.post("/from-doi", response_model=PublicationCreateResponse)
async def fetch_publication_from_doi(request: DOICreateRequest):
    raw_doi = request.doi.strip()

    # Extract actual DOI pattern (10.xxxx/...) if user pasted full URL or prefix
    doi_match = re.search(r'10\.\d{4,9}/[-._;()/:A-Za-z0-9]+', raw_doi)
    doi_clean = doi_match.group(0) if doi_match else raw_doi
    doi_clean = doi_clean.rstrip('.')

    print("\n" + "=" * 40)
    print(f"📥 MICROSERVICE: RECEIVED POST: PUBLICATION FROM DOI")
    print(f"Raw DOI: '{request.doi}' -> Cleaned DOI: '{doi_clean}'")
    print("=" * 40 + "\n")

    encoded_doi = urllib.parse.quote(doi_clean, safe="/")
    crossref_url = f"https://api.crossref.org/works/{encoded_doi}"
    headers = {
        "User-Agent": "CRUKDataHub/1.0 (mailto:admin@crukdatahub.org; https://crukdatahub.org)"
    }

    async with httpx.AsyncClient(follow_redirects=True, timeout=15.0) as client:
        response = await client.get(crossref_url, headers=headers)

        if response.status_code == 200:
            data = response.json().get("message", {})
            title_list = data.get("title", [])
            title = title_list[0] if title_list else "Unknown Title"

            author_dict = data.get("author", [])
            if author_dict:
                authors = []
                for author in author_dict:
                    family = author.get('family', author.get('name', '')).strip()
                    given = author.get('given', '').strip()
                    if family and given:
                        authors.append(f"{family}, {given}")
                    elif family:
                        authors.append(family)
                    elif given:
                        authors.append(given)
            else:
                authors = []

            year = extract_year(data)

            container_list = data.get("container-title", [])
            institution_info = data.get("institution", [{}])
            inst_name = institution_info[0].get("name") if (isinstance(institution_info, list) and institution_info and isinstance(institution_info[0], dict)) else None

            journal = container_list[0] if container_list else (
                inst_name or data.get("publisher") or "bioRxiv / Preprint"
            )

            abstract = clean_abstract(data.get("abstract"))
            paper_url = data.get("URL", f"https://doi.org/{doi_clean}")
            paper_doi = data.get("DOI", doi_clean)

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

        # Fallback to Europe PMC API if Crossref primary lookup fails
        epmc_url = f"https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=DOI:{urllib.parse.quote(doi_clean)}&format=json"
        epmc_res = await client.get(epmc_url, headers=headers)
        if epmc_res.status_code == 200:
            epmc_data = epmc_res.json()
            result_list = epmc_data.get("resultList", {}).get("result", [])
            if result_list:
                item = result_list[0]
                authors = [a.get("fullName", "") for a in item.get("authorList", {}).get("author", [])]
                return PublicationCreateResponse(
                    paper_title=item.get("title", "Unknown Title").rstrip("."),
                    authors=[a for a in authors if a],
                    year_of_publication=str(item.get("pubYear", "Unknown")),
                    paper_doi=doi_clean,
                    journal_name=item.get("journalTitle") or item.get("bookTitle") or "Europe PMC / bioRxiv",
                    abstract=clean_abstract(item.get("abstractText")),
                    url=f"https://doi.org/{doi_clean}",
                    team_id=request.team_id
                )

        raise HTTPException(
            status_code=404,
            detail=f"DOI '{doi_clean}' not found on Crossref or Europe PMC. Status code: {response.status_code}"
        )

