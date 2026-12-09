import os
from urllib.parse import quote

import requests
from pydantic import BaseModel

from jobagent.models.job import Job
from jobagent.services.keyword_detector import detect_tags


DEBUG = False


class _WorkLocation(BaseModel):
    ort: str | None = None


class _BundesagenturJob(BaseModel):
    titel: str | None = None
    beruf: str | None = None
    arbeitgeber: str | None = None
    arbeitsort: _WorkLocation | None = None
    aktuelleVeroeffentlichungsdatum: str | None = None
    externeUrl: str | None = None
    refnr: str | None = None


class _BundesagenturResponse(BaseModel):
    stellenangebote: list[_BundesagenturJob]


class BundesagenturSource:
    BASE_URL = (
        "https://rest.arbeitsagentur.de/"
        "jobboerse/jobsuche-service/pc/v4/jobs"
    )
    DETAIL_URL = "https://www.arbeitsagentur.de/jobsuche/jobdetail/"

    def __init__(
        self,
        keyword: str,
        location: str = "Deutschland",
        max_results: int = 50,
        published_since_days: int = 90,
        exclude_temporary_work: bool = True,
    ):
        self.keyword = keyword
        self.location = location
        self.max_results = max_results
        self.published_since_days = published_since_days
        self.exclude_temporary_work = exclude_temporary_work

    def load(self) -> list[Job]:
        api_key = os.getenv("BUNDESAGENTUR_API_KEY")
        if not api_key:
            raise RuntimeError(
                "BUNDESAGENTUR_API_KEY is not configured. Set the public "
                "Bundesagentur jobsuche API client identifier in the "
                "environment before loading this source."
            )

        headers = {
            "X-API-Key": api_key,
        }

        params = {
            "was": self.keyword,
            "wo": self.location,
            "page": 1,
            "size": min(self.max_results, 100),
            "veroeffentlichtseit": min(
                self.published_since_days,
                100,
            ),
            "angebotsart": 1,
        }
        if self.exclude_temporary_work:
            params["zeitarbeit"] = "false"

        response = requests.get(
            self.BASE_URL,
            headers=headers,
            params=params,
            timeout=30,
        )

        response.raise_for_status()

        data = _BundesagenturResponse.model_validate(response.json())

        jobs = []

        for item in data.stellenangebote:
            title = item.titel or item.beruf or "Ohne Titel"
            profession = item.beruf or ""
            company = item.arbeitgeber or "Unbekannt"
            work_location = item.arbeitsort.ort if item.arbeitsort else None
            published_at = item.aktuelleVeroeffentlichungsdatum or ""

            url = (item.externeUrl or "").strip()
            refnr = (item.refnr or "").strip()
            if not url.startswith(("https://", "http://")):
                url = self.DETAIL_URL + quote(refnr, safe="") if refnr else None

            description = "\n".join(
                [
                    title,
                    profession,
                    company,
                    work_location or "",
                    f"Veröffentlicht: {published_at}",
                    f"Referenznummer: {refnr}",
                ]
            )

            combined_text = " ".join(
                [
                    title,
                    profession,
                    company,
                    work_location or "",
                    description,
                ]
            )

            career_tags = detect_tags(
                combined_text
            )

            jobs.append(
                Job(
                    title=title,
                    company=company,
                    location=work_location,
                    description=description,
                    url=url,
                    source_name="Bundesagentur",
                    source_type="bundesagentur",
                    career_tags=career_tags,
                    detected_keywords=career_tags,
                )
            )

        if DEBUG:
            print(
                f"Bundesagentur: {len(jobs)} Jobs erzeugt"
            )

        return jobs
