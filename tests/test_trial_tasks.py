import asyncio
from uuid import uuid4

from fastapi.testclient import TestClient

from benchmark import test_page as dashboard
from benchmark.trial import live_link_allowed
from benchmark.trial_tasks import LIVE_TASKS, TASKS
from petite_browser.mcp_server import PetiteAPI, _server


def test_v3_interaction_presets_are_served_from_synthetic_fixtures():
    client = TestClient(dashboard.app)
    presets = client.get("/api/tasks").json()["tasks"]
    interactions = {task["id"]: task for task in presets if task["suite"] == "V3 interactions"}
    assert interactions.keys() == TASKS.keys()
    for task_id, task in interactions.items():
        path = TASKS[task_id]["path"]
        assert task["trial"] is True and task["url"] == f"{dashboard.TRIAL_URL}/{path}"
        assert "<form" in client.get(f"/trial/{path}").text
    assert client.get("/trial/unknown").status_code == 404


def test_v3_interaction_preset_cannot_use_another_host_or_provider(monkeypatch):
    submitted = []
    monkeypatch.setattr(dashboard._workers, "submit", lambda *args: submitted.append(args))
    client = TestClient(dashboard.app)
    payload = {
        "url": "https://example.test/override", "prompt": "try to override the preset",
        "openrouter_api_key": "fake", "trial": True, "trial_id": "trial-fitment-dialog",
        "petite": False, "jina": True, "web_search": True, "hyperbrowser": True,
    }
    response = client.post("/api/run", json=payload)
    response.raise_for_status()
    job_id = response.json()["job_id"]
    try:
        request = submitted[0][2]
        assert request.url == f"{dashboard.TRIAL_URL}/fitment"
        assert request.prompt == TASKS["trial-fitment-dialog"]["prompt"]
        assert request.petite and not (request.jina or request.web_search or request.hyperbrowser)
        payload["trial_id"] = uuid4().hex
        assert client.post("/api/run", json=payload).status_code == 422
    finally:
        dashboard._jobs.pop(job_id, None)


def test_v2_mcp_cannot_perform_the_required_form_and_dialog_actions():
    async def names(version):
        server = _server(PetiteAPI("http://127.0.0.1:8000", api_version=version))
        return {tool.name for tool in await server.list_tools()}

    required = {"fill_form", "browser_action", "overlay"}
    assert not (required & asyncio.run(names("v2")))
    assert required <= asyncio.run(names("v3"))


def test_live_presets_are_separate_and_calculator_navigation_is_scoped():
    client = TestClient(dashboard.app)
    presets = {task["id"]: task for task in client.get("/api/tasks").json()["tasks"] if task["suite"] == "Live V3"}
    assert presets.keys() == LIVE_TASKS.keys()
    calculator = LIVE_TASKS["live-redundancy-calculator"]
    url, prefix = calculator["url"], calculator["follow_prefix"]
    assert live_link_allowed(url, url + "/y", prefix)
    assert not live_link_allowed(url, url + "/y/%2e%2e/%2e%2e", prefix)
    assert not live_link_allowed(url, "https://example.test" + prefix, prefix)
    assert not live_link_allowed(url, url + "/y-not-the-calculator", prefix)
    assert not live_link_allowed(url, url, None)
