import re

import requests
from pydantic import BaseModel

from jobagent.models.job import Job
from jobagent.services.keyword_detector import detect_tags


class _RemotiveJob(BaseModel):
    title: str | None = None
    company_name: str | None = None
    description: str | None = None
    candidate_required_location: str | None = None
    job_type: str | None = None
    url: str | None = None
    category: str | None = None


class _RemotiveResponse(BaseModel):
    jobs: list[_RemotiveJob]


class RemotiveSource:
    BASE_URL = "https://remotive.com/api/remote-jobs"

    def __init__(
        self,
        search: str | None = None,
        category: str | None = None,
        max_results: int = 50,
    ):
        self.search = search
        self.category = category
        self.max_results = max_results

    def load(self) -> list[Job]:
        requested_limit = self.max_results
        params = {
            "limit": max(
                self.max_results,
                100,
            ),
        }

        if self.search:
            params["search"] = self.search

        if self.category:
            params["category"] = self.category

        response = requests.get(
            self.BASE_URL,
            params=params,
            timeout=30,
        )
        response.raise_for_status()

        data = _RemotiveResponse.model_validate(response.json())
        jobs = []

        for item in data.jobs:
            title = item.title or "Ohne Titel"
            company = item.company_name
            description = item.description or ""
            location = item.candidate_required_location
            job_type = item.job_type
            url = item.url

            clean_description = re.sub(
                r"<[^>]+>",
                " ",
                description,
            )
            combined_text = " ".join(
                [
                    title,
                    company or "",
                    clean_description,
                    item.category or "",
                ]
            )

            if not self._matches_search(
                combined_text
            ):
                continue

            career_tags = detect_tags(combined_text)

            jobs.append(
                Job(
                    title=title,
                    company=company,
                    location=location,
                    work_model="remote",
                    description=clean_description,
                    url=url,
                    source_name="Remotive",
                    source_type="remotive",
                    employment_models=(
                        [job_type]
                        if job_type
                        else []
                    ),
                    career_tags=career_tags,
                    detected_keywords=career_tags,
                )
            )

            if len(jobs) >= requested_limit:
                break

        return jobs

    def _matches_search(self, text: str) -> bool:
        if not self.search:
            return True

        normalized_text = text.lower()
        terms = [
            term
            for term in re.split(
                r"\s+",
                self.search.lower(),
            )
            if term
        ]

        return all(
            term in normalized_text
            for term in terms
        )
