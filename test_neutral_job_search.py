import json
from unittest.mock import Mock, patch

import pytest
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
