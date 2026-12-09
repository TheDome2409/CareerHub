import json
from unittest.mock import Mock, patch

import pytest
import requests
import yaml

from jobagent.models.job import Job
from jobagent.services import job_service
from jobagent.sources.bundesagentur_source import BundesagenturSource
from jobagent.sources.source_factory import SourceFactory
from jobagent.sources.rss_source import RssSource


@pytest.fixture
def local_sources(tmp_path):
    jobs = tmp_path / "jobs.json"
    jobs.write_text(json.dumps([
        {"title": "IT Projektleiter", "url": "https://example.test/it"},
        {"title": "Schornsteinfeger", "url": "https://example.test/handwerk"},
        {"title": "Pflegefachkraft", "url": "https://example.test/pflege"},
    ]), encoding="utf-8")
    feed = tmp_path / "jobs.xml"
    feed.write_text(
        '<rss version="2.0"><channel><title>Test</title>'
        '<item><title>Pflegefachkraft</title>'
        '<link>https://example.test/pflege?utm_source=feed</link></item>'
        '<item><title>Pflegefachkraft Nachtdienst</title>'
        '<link>https://example.test/nacht</link></item></channel></rss>',
        encoding="utf-8",
    )
    config = tmp_path / "sources.yaml"
    config.write_text(yaml.safe_dump({"sources": [
        {"type": "json", "path": str(jobs)},
        {"type": "rss", "url": str(feed)},
        {"type": "remotive", "enabled": False, "query": "project manager"},
    ]}), encoding="utf-8")
    return config


@pytest.mark.parametrize(("query", "titles", "counts"), [
    ("IT Projektleiter", ["IT Projektleiter"], [1, 0]),
    ("Schornsteinfeger", ["Schornsteinfeger"], [1, 0]),
    ("Pflegefachkraft", ["Pflegefachkraft", "Pflegefachkraft Nachtdienst"], [1, 2]),
])
def test_neutral_search_ignores_example_profile_and_scores(local_sources, query, titles, counts):
    with patch.object(job_service, "load_profile", side_effect=AssertionError), patch.object(
        job_service, "load_scoring", side_effect=AssertionError
    ):
        result = job_service.search_jobs(query, sources_path=local_sources)
    assert [job.title for job in result.jobs] == titles
    assert {job.query_source for job in result.jobs} == {query}
    assert [report.matched for report in result.sources] == counts
    assert [report.name for report in result.sources] == ["JSON", "RSS"]


def test_search_overrides_default_query_and_continues_after_adapter_error(tmp_path):
    config = tmp_path / "sources.yaml"
    config.write_text(yaml.safe_dump({"sources": [
        {"type": "bundesagentur", "query": "IT Projektleiter"},
        {"type": "remotive", "query": "project manager", "category": "support"},
    ]}), encoding="utf-8")
    original_create = SourceFactory.create
    seen = []

    def create(source):
        seen.append(source)
        if source.type == "bundesagentur":
            return Mock(load=Mock(side_effect=RuntimeError("BUNDESAGENTUR_API_KEY test")))
        return Mock(load=Mock(return_value=[Job(title="Pflegefachkraft")]))

    with patch.object(SourceFactory, "create", side_effect=create):
        result = job_service.search_jobs(" Pflegefachkraft ", sources_path=config)
    assert [source.query for source in seen] == ["Pflegefachkraft", "Pflegefachkraft"]
    assert seen[0].exclude_temporary_work is False
    assert original_create(seen[0]).exclude_temporary_work is False
    assert seen[1].category == "support"
    assert result.sources[0].error == "BUNDESAGENTUR_API_KEY fehlt."
    assert result.jobs[0].source_name == "Remotive"


def test_whitespace_is_not_a_search(local_sources):
    with patch.object(SourceFactory, "create", side_effect=AssertionError):
        with pytest.raises(ValueError, match="Suchbegriff"):
            job_service.search_jobs("  ", sources_path=local_sources)


@pytest.mark.parametrize("exclude", [True, False])
def test_bundesagentur_only_sends_opted_in_temporary_work_filter(monkeypatch, exclude):
    monkeypatch.setenv("BUNDESAGENTUR_API_KEY", "fixture")
    with patch("jobagent.sources.bundesagentur_source.requests.get") as request:
        request.return_value.json.return_value = {"stellenangebote": []}
        BundesagenturSource("Pflege", exclude_temporary_work=exclude).load()
        assert ("zeitarbeit" in request.call_args.kwargs["params"]) is exclude


def test_invalid_rss_surfaces_as_error(tmp_path):
    invalid = tmp_path / "bad.xml"
    invalid.write_text("not xml", encoding="utf-8")
    with pytest.raises(ValueError, match="RSS"):
        RssSource(str(invalid)).load()


@pytest.mark.parametrize("failure", ["http", "unreadable"])
def test_profile_matching_keeps_other_results_after_rss_failure(tmp_path, monkeypatch, caplog, failure):
    jobs = tmp_path / "jobs.json"
    jobs.write_text(json.dumps([{"title": "IT Projektleiter"}]), encoding="utf-8")
    config = tmp_path / "sources.yaml"
    config.write_text(yaml.safe_dump({"sources": [
        {"type": "rss", "url": "https://example.test/unavailable"},
        {"type": "json", "path": str(jobs)},
    ]}), encoding="utf-8")
    monkeypatch.setattr(job_service, "_sources_config_path", lambda: config)
    with patch("jobagent.sources.rss_source.requests.get") as request:
        if failure == "http":
            request.return_value.raise_for_status.side_effect = requests.HTTPError("503")
        else:
            request.return_value.content = b"not xml"
            request.return_value.url = "https://example.test/unavailable"
        result = job_service.load_and_rank_jobs(min_score=0, search_queries=[])
    assert [entry["job"].title for entry in result] == ["IT Projektleiter"]
    assert "RSS source could not be loaded" in caplog.text


@pytest.mark.parametrize(("provider", "payload"), [
    ("remotive", {"jobs": None}),
    ("remotive", {"jobs": [{"description": {"text": "invalid"}}]}),
    ("bundesagentur", []),
    ("bundesagentur", {"stellenangebote": [{"arbeitsort": "Hannover"}]}),
])
def test_invalid_provider_payload_keeps_other_results(tmp_path, monkeypatch, provider, payload):
    jobs = tmp_path / "jobs.json"
    jobs.write_text(json.dumps([{"title": "Pflegefachkraft"}]), encoding="utf-8")
    config = tmp_path / "sources.yaml"
    config.write_text(yaml.safe_dump({"sources": [
        {"type": provider}, {"type": "json", "path": str(jobs)},
    ]}), encoding="utf-8")
    monkeypatch.setenv("BUNDESAGENTUR_API_KEY", "fixture")
    with patch(f"jobagent.sources.{provider}_source.requests.get") as request:
        request.return_value.json.return_value = payload
        result = job_service.search_jobs("Pflege", sources_path=config)
    assert result.sources[0].error == "Quelle konnte nicht geladen werden."
    assert result.sources[1].matched == 1
    assert [job.title for job in result.jobs] == ["Pflegefachkraft"]


@pytest.mark.parametrize(("external_url", "reference", "location", "expected"), [
    (None, "10000-1234567890-S", {"ort": "Hannover"},
     "https://www.arbeitsagentur.de/jobsuche/jobdetail/10000-1234567890-S"),
    ("https://example.test/stelle", "10000-1234567890-S", {"ort": "Hannover"},
     "https://example.test/stelle"),
    (None, None, None, None),
])
def test_bundesagentur_maps_location_and_links(monkeypatch, external_url, reference, location, expected):
    monkeypatch.setenv("BUNDESAGENTUR_API_KEY", "fixture")
    with patch("jobagent.sources.bundesagentur_source.requests.get") as request:
        request.return_value.json.return_value = {"stellenangebote": [{
            "titel": "Pflegefachkraft",
            "arbeitsort": location,
            "externeUrl": external_url,
            "refnr": reference,
        }]}
        job = BundesagenturSource("Pflege").load()[0]
    assert job.location == (location["ort"] if location else None)
    assert job.work_model is None
    assert job.url == expected


def test_streamlit_neutral_search_reports_invalid_sources_yaml(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    config = tmp_path / "sources.yaml"
    config.write_text("sources: [", encoding="utf-8")
    monkeypatch.setattr(job_service, "_sources_config_path", lambda: config)
    app = AppTest.from_string(
        "from jobagent.ui.jobs_tab import render_jobs_tab\n"
        "render_jobs_tab('Mensch', 0, 25, [])",
        default_timeout=20,
    ).run()
    app.radio[0].set_value("Freie Jobsuche").run()
    app.text_input[0].set_value("Pflegefachkraft")
    app.button[0].click().run()
    assert not app.exception
    assert [error.value for error in app.error] == [
        "Die Jobquellen-Konfiguration konnte nicht geladen werden.",
    ]


def test_streamlit_neutral_search_does_not_require_profile(local_sources, monkeypatch):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setattr(job_service, "_sources_config_path", lambda: local_sources)
    app = AppTest.from_string(
        "from jobagent.ui.jobs_tab import render_jobs_tab\n"
        "render_jobs_tab('Mensch', 100, 25, ['it-only'])"
    ).run()
    app.radio[0].set_value("Freie Jobsuche").run()
    app.text_input[0].set_value("Pflegefachkraft")
    app.button[0].click().run()
    assert not app.exception
    assert not app.warning
    assert any("2 von 2" in text.value for text in app.markdown)
    assert any(text.value == "Pflegefachkraft Nachtdienst" for text in app.markdown)
