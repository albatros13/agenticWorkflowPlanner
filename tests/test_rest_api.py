"""The agents' REST API: docs/review/REST-API-REVIEW.md and its -FIX (offline)."""
import base64
import json
import os
import shutil
import threading
import time
from pathlib import Path

import pytest

pytest.importorskip("pm4py")
pytest.importorskip("lxml")

from fastapi.testclient import TestClient  # noqa: E402

import agents.coordinator.service as coordinator_service  # noqa: E402
import agents.eflint_verifier.service as verifier_service  # noqa: E402
import agents.petri_net_generator.service as petri_service  # noqa: E402
import agents.petriflow_generator.service as petriflow_service  # noqa: E402
import agents.regulatory_docs.service as docs_service  # noqa: E402
import agents.text_to_bpmn.service as bpmn_service  # noqa: E402
import agents.text_to_eflint.service as eflint_service  # noqa: E402
from agents.contract import (AgentHandler, AgentManifest, AgentRegistry, AgentRequest, AgentResult,  # noqa: E402
                             InProcessAgent)
from agents.contract import service as contract  # noqa: E402
from agents.contract.base import HttpAgent  # noqa: E402
from agents.contract.models import Job, JobStatus  # noqa: E402
from agents.coordinator.coordinator import Coordinator  # noqa: E402
from agents.coordinator.handoff import ModelHandoff  # noqa: E402
from agents.coordinator.intent import HeuristicIntentClassifier, LLMIntentClassifier  # noqa: E402
from agents.coordinator.projects.json_store import JsonProjectStore  # noqa: E402
from agents.coordinator.state.machine import StateMachine  # noqa: E402
from agents.eflint_verifier.agent import EflintVerifierHandler  # noqa: E402
from agents.paths import AGENTS_CONFIG, PROJECT_STATES_CONFIG  # noqa: E402
from agents.petri_net_generator.agent import PetriNetGeneratorHandler  # noqa: E402
from agents.petriflow_generator.agent import PetriflowGeneratorHandler  # noqa: E402
from agents.regulatory_docs.agent import RegulatoryDocsHandler  # noqa: E402
from agents.regulatory_docs.config import VectorizationConfig  # noqa: E402
from agents.regulatory_docs.library import DocumentLibrary  # noqa: E402
from agents.text_to_bpmn.agent import TextToBpmnHandler  # noqa: E402
from agents.text_to_bpmn.pipeline.llm.base import LLMError  # noqa: E402
from agents.text_to_bpmn.pipeline.llm.mock import ScriptedLLMProvider  # noqa: E402
from agents.text_to_eflint.agent import TextToEflintHandler  # noqa: E402
from agents.text_to_eflint.generation.prompts import TASK_DRAFT  # noqa: E402

from ._bpmn_fixtures import TEXT, scripted_provider  # noqa: E402
from .petri_net_generator._samples import AND, XOR  # noqa: E402
from .regulatory_docs.conftest import InMemoryStore, offline_embedder_factory, store_factory_for  # noqa: E402
from .text_to_eflint._eflint_samples import TEXT as LAW, spec  # noqa: E402

BAD_REFS = ("nope", "%2E%2E", "a%20b")


@pytest.fixture(autouse=True)
def _storage(tmp_path, monkeypatch):
    for name in ("RUNS_DIR", "PETRI_NET_RUNS_DIR", "PETRIFLOW_RUNS_DIR", "EFLINT_RUNS_DIR", "EFLINT_VERIFIER_RUNS_DIR",
                 "REGDOCS_DIR"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    for name in ("AGENT_API_TOKEN", "AGENT_HOST"):
        monkeypatch.delenv(name, raising=False)


# --- the contract: background jobs, access -----------------------------------------------------
class Slow(AgentHandler):
    def __init__(self):
        self.go_on = threading.Event()

    def manifest(self):
        return AgentManifest(name="slow")

    def handle(self, request):
        assert self.go_on.wait(5)
        if request.payload.get("crash"):
            raise RuntimeError("secret detail")
        return AgentResult(agent="slow", intent=request.intent, output={"done": True})


def poll(client, job):
    deadline = time.monotonic() + 5
    while job["status"] in ("queued", "running"):
        assert time.monotonic() < deadline, job
        time.sleep(0.01)
        job = client.get(f"/agent/jobs/{job['job_id']}").json()
    return job


def test_invoke_returns_before_the_work_is_done():
    handler = Slow()
    client = TestClient(contract.make_agent_app("slow", lambda: handler))
    jobs = [client.post("/agent/invoke", json={"intent": "x", "payload": p}).json() for p in ({}, {"crash": True})]
    try:
        assert all(job["status"] in ("queued", "running") for job in jobs)
        assert all(client.get(f"/agent/jobs/{job['job_id']}").json()["result"] is None for job in jobs)
    finally:
        handler.go_on.set()
    good, bad = (poll(client, job) for job in jobs)
    assert good["status"] == "succeeded" and good["result"]["output"] == {"done": True}
    assert bad["status"] == "failed" and "secret" not in bad["error"]
    assert client.get("/agent/manifest").json()["supports_async"] is True


def test_too_many_unfinished_jobs_are_refused(monkeypatch):
    monkeypatch.setattr(contract, "MAX_UNFINISHED", 2)
    handler = Slow()
    client = TestClient(contract.make_agent_app("slow", lambda: handler))
    codes = [client.post("/agent/invoke", json={"intent": "x"}).status_code for _ in range(3)]
    handler.go_on.set()
    assert codes == [200, 200, 503]


def test_a_full_job_table_keeps_the_unfinished_jobs():
    table = contract.JobTable(max_jobs=1)
    table.add(Job(job_id="waiting"))
    for i in range(3):
        table.add(Job(job_id=f"done{i}", status=JobStatus.succeeded))
    assert table.get("waiting").status is JobStatus.queued and len(table) == 1


def test_a_token_protects_everything_but_health(monkeypatch):
    app = contract.make_agent_app("bpmn", lambda: TextToBpmnHandler())
    monkeypatch.setenv("AGENT_API_TOKEN", "s3cret")
    client = TestClient(app)
    assert client.get("/health").status_code == 200
    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "s3cret"}):
        assert client.get("/agent/manifest", headers=headers).status_code == 401
        assert client.post("/agent/invoke", json={"intent": "x"}, headers=headers).status_code == 401
    assert client.get("/openapi.json").status_code == 401
    assert client.get("/agent/manifest", headers={"Authorization": "Bearer s3cret"}).status_code == 200
    with HttpAgent("bpmn", "http://agent")._client() as http:
        assert http.headers["authorization"] == "Bearer s3cret"


def test_a_service_is_open_to_other_machines_only_with_a_token(monkeypatch):
    import uvicorn
    served = []
    monkeypatch.setattr(uvicorn, "run", lambda app, host, port: served.append((host, port)))
    app = contract.make_agent_app("x", lambda: None)
    contract.serve(app, 1)
    monkeypatch.setenv("AGENT_HOST", "0.0.0.0")
    with pytest.raises(SystemExit, match="AGENT_API_TOKEN"):
        contract.serve(app, 2)
    monkeypatch.setenv("AGENT_API_TOKEN", "s3cret")
    contract.serve(app, 3)
    assert served == [("127.0.0.1", 1), ("0.0.0.0", 3)]


# --- saved models and comparison, the same for each kind ------------------------------------------
def _generated(handler, **payload):
    """The model that the agent makes of a BPMN sample."""
    result = handler.handle(AgentRequest(intent=payload.pop("intent"), payload={"input_type": "bpmn_xml", **payload}))
    assert result.ok, result.error
    return result.output


@pytest.fixture(params=["bpmn", "petri_net", "petriflow"])
def models(request, monkeypatch):
    """(service client, model A, model B, set the LLM)"""
    service, make, task, sources = {
        "bpmn": (bpmn_service, TextToBpmnHandler, "bpmn_comparison", None),
        "petri_net": (petri_service, PetriNetGeneratorHandler, "petri_net_comparison", ("generate_petri_net", "pnml")),
        "petriflow": (petriflow_service, PetriflowGeneratorHandler, "petriflow_comparison", ("generate_petriflow", "petriflow")),
    }[request.param]
    if sources:
        intent, key = sources
        a, b = (_generated(make(), intent=intent, bpmn_xml=xml)[key] for xml in (XOR, AND))
        for name in ("PETRI_NET_RUNS_DIR", "PETRIFLOW_RUNS_DIR"):
            shutil.rmtree(os.environ[name], ignore_errors=True)
    else:
        result = TextToBpmnHandler(provider=scripted_provider()).handle(
            AgentRequest(intent="engineer_process", payload={"text": TEXT}))
        a = result.output["bpmn_xml"]
        b = a.replace("Assess IPSS", "Measure the blood pressure")
        bpmn_service._handler._delete({"ref": result.artifacts_ref})

    def llm(provider):
        monkeypatch.setattr(service, "_handler", make(provider=provider))

    return TestClient(service.app), a, b, llm, task


def test_models_can_be_stored_listed_read_and_deleted(models):
    client, a, b, *_ = models
    assert client.get("/models").json() == {"models": []}
    ref = client.post("/models", json={"source": a, "name": "First"}).json()["ref"]
    other = client.post("/models", json={"source": b}).json()["ref"]
    assert {m["ref"] for m in client.get("/models").json()["models"]} == {ref, other}
    assert next(m for m in client.get("/models").json()["models"] if m["ref"] == ref)["name"] == "First"
    got = client.get(f"/models/{ref}").json()
    assert got["ref"] == ref and got["name"] == "First" and got["source"].strip() == a.strip()
    assert client.delete(f"/models/{ref}").json() == {"deleted": ref}
    assert [m["ref"] for m in client.get("/models").json()["models"]] == [other]
    for bad in (ref, *BAD_REFS):
        assert client.get(f"/models/{bad}").status_code == 404, bad
        assert client.delete(f"/models/{bad}").status_code == 404, bad
    for source in ("no model", "<a/>"):
        assert client.post("/models", json={"source": source}).status_code == 422
    assert len(client.get("/models").json()["models"]) == 1


def test_models_can_be_compared(models):
    client, a, b, *_ = models
    refs = [client.post("/models", json={"source": x}).json()["ref"] for x in (a, b)]
    stored = client.post("/models/compare", json={"refs": refs}).json()
    given = client.post("/models/compare", json={"a": a, "b": b}).json()
    assert stored["comparison"] == given["comparison"] and not stored["comparison"]["identical"]
    assert client.post("/models/compare", json={"refs": [refs[0]] * 2}).json()["comparison"]["identical"]
    assert client.post("/models/compare", json={"refs": [refs[0], "nope"]}).status_code == 404
    for body in ({}, {"a": a}, {"a": a, "b": "no model"}, {"refs": refs[:1]}):
        assert client.post("/models/compare", json=body).status_code == 422, body


def test_differences_can_be_explained(models):
    client, a, b, llm, task = models
    llm(ScriptedLLMProvider({task: {"summary": "Not alike.", "differences": []}}))
    answer = client.post("/models/compare", json={"a": a, "b": b, "explain": True})
    assert answer.status_code == 200, answer.text
    assert answer.json()["explanation"]["summary"] == "Not alike." and answer.json()["provider"] == "mock"

    class Broken(ScriptedLLMProvider):
        def generate_json(self, **kwargs):
            raise LLMError("no LLM")

    llm(Broken({}))
    assert client.post("/models/compare", json={"a": a, "b": b, "explain": True}).status_code == 503


def test_chat_cannot_reach_what_deletes():
    """The coordinator's chat offers what a manifest advertises and config/agents.json lists."""
    handlers = {"text_to_bpmn": TextToBpmnHandler(), "petri_net_generator": PetriNetGeneratorHandler(),
                "petriflow_generator": PetriflowGeneratorHandler(), "text_to_eflint": TextToEflintHandler(),
                "eflint_verifier": EflintVerifierHandler()}
    registry = AgentRegistry.from_config(AGENTS_CONFIG, handlers=handlers)
    offered = {c.intent for c in registry.capabilities()} | {
        c.intent for h in handlers.values() for c in h.manifest().capabilities}
    assert not [i for i in offered if "delete" in i]
    assert {"compare_bpmn", "compare_petri_nets", "compare_petriflow"} <= set(registry.intents())


# --- text_to_bpmn: versions and chat --------------------------------------------------------------
def test_a_bpmn_model_can_be_changed_undone_and_cloned(monkeypatch):
    provider = scripted_provider()
    monkeypatch.setattr(bpmn_service, "_handler", TextToBpmnHandler(provider=provider))
    client = TestClient(bpmn_service.app)
    ref = client.post("/agent/invoke_sync", json={"intent": "engineer_process", "payload": {"text": TEXT}}
                      ).json()["artifacts_ref"]
    draft = json.loads((Path(os.environ["RUNS_DIR"]) / ref / "ir.json").read_text())["data"]
    original = client.get(f"/models/{ref}").json()["source"]
    provider.register("bpmn_chat", {"action": "change", "reply": "Renames it.", "instructions": "Rename it."})
    provider.register("process_revision", {**draft, "name": "Renamed"})

    changed = client.post(f"/models/{ref}/chat", json={"message": "Rename it", "version": 1})
    assert changed.status_code == 200, changed.text
    assert changed.json()["version"] == 2
    now = client.get(f"/models/{ref}").json()
    assert now["source"] == changed.json()["bpmn_xml"]
    assert now["history"]["current"] == 2 and len(now["chat"]) == 2
    assert client.post(f"/models/{ref}/chat", json={"message": "Again", "version": 1}).status_code == 409

    undone = client.post(f"/models/{ref}/version", json={"version": 1}).json()
    assert undone["source"] == original and undone["history"]["redo"] == 2
    assert client.post(f"/models/{ref}/version", json={"version": 2, "base": 2}).status_code == 409
    assert client.post(f"/models/{ref}/version", json={"version": 9}).status_code == 409

    copy = client.post(f"/models/{ref}/clone", json={"name": "Copy"}).json()["ref"]
    assert copy != ref and client.get(f"/models/{copy}").json()["name"] == "Copy"
    for path in ("version", "clone", "chat"):
        assert client.post(f"/models/nope/{path}", json={"version": 1, "message": "x"}).status_code == 404

    provider.register("bpmn_chat", {"action": "answer", "reply": "Yes."})
    answer = client.post(f"/models/{ref}/chat", json={"message": "Is it?"}).json()
    assert answer["version"] is None and "bpmn_xml" not in answer


# --- eFLINT and verification ------------------------------------------------------------------------
def test_eflint_specifications_can_be_listed_read_and_deleted(monkeypatch):
    monkeypatch.setattr(eflint_service, "_handler",
                        TextToEflintHandler(provider=ScriptedLLMProvider({TASK_DRAFT: spec()})))
    client = TestClient(eflint_service.app)
    ref = client.post("/generate", json={"text": LAW, "title": "Consent"}).json()["run_id"]
    assert [m["ref"] for m in client.get("/models").json()["models"]] == [ref]
    assert client.get(f"/models/{ref}").json()["files"]["spec.eflint"]
    for bad in BAD_REFS:
        assert client.get(f"/models/{bad}").status_code == client.delete(f"/models/{bad}").status_code == 404
    assert client.delete(f"/models/{ref}").json() == {"deleted": ref}
    assert client.get("/models").json() == {"models": []}


def test_verifications_of_a_project_stay_with_it(tmp_path, monkeypatch):
    monkeypatch.setattr(verifier_service, "_handler", EflintVerifierHandler(runs_dir=tmp_path / "v"))
    for run, project in (("free", None), ("mine", "p")):
        (tmp_path / "v" / run).mkdir(parents=True)
        (tmp_path / "v" / run / "report.json").write_text(
            '{"project_id": %s, "verdict": "ok"}' % (f'"{project}"' if project else "null"))
    client = TestClient(verifier_service.app)
    assert [r["run_id"] for r in client.get("/verifications").json()["runs"]] == ["free"]
    assert client.get("/verifications/free").json()["report"]["verdict"] == "ok"
    for bad in ("mine", *BAD_REFS):
        assert client.get(f"/verifications/{bad}").status_code == client.delete(f"/verifications/{bad}").status_code == 404

    def invoke(intent, project, **payload):
        return client.post("/agent/invoke_sync", json={"intent": intent, "project_id": project, "payload": payload}).json()

    assert invoke("show_verification", "p", run_id="mine")["status"] == "succeeded"
    assert invoke("delete_verification", "other", run_id="mine")["status"] == "failed"
    assert invoke("delete_verification", "p", run_id="free")["status"] == "failed"
    assert invoke("delete_verification", "p", run_id="mine")["output"] == {"deleted": "mine"}
    assert client.delete("/verifications/free").json() == {"deleted": "free"}


# --- regulatory documents ---------------------------------------------------------------------------
@pytest.fixture
def docs(tmp_path, monkeypatch):
    handler = RegulatoryDocsHandler(
        library=DocumentLibrary(tmp_path / "library"), embedder_factory=offline_embedder_factory,
        store_factory=store_factory_for(InMemoryStore()), allow_paths=False,
        config=VectorizationConfig.model_validate({"default_profile": "offline", "profiles": {"offline": {
            "embedding": {"provider": "hash", "dimension": 16}, "qdrant": {"cluster": "memory", "collection": "regs"}}}}))
    monkeypatch.setattr(docs_service, "_handler", handler)
    return TestClient(docs_service.app)


def test_documents_can_be_uploaded_searched_and_deleted(docs):
    law = "# Privacy\n\n## Scope\nThis applies to all controllers.\n"
    doc = docs.post("/documents", json={"content_base64": base64.b64encode(law.encode()).decode(),
                                        "filename": "../../privacy.md"}).json()["document"]
    assert doc["title"] == "privacy.md"
    assert docs.post("/documents", json={"text": "# Other\n\nText.\n", "title": "Other"}).status_code == 200
    assert docs.get("/documents").json()["count"] == 2
    assert docs.get("/documents", params={"query": "privacy"}).json()["count"] == 1
    path = f"/documents/{doc['doc_id']}"
    assert docs.post(f"{path}/vectorize", json={}).status_code == 200
    assert docs.get(f"{path}/vectors").json()["vectors"] > 0
    assert docs.get("/vectorized").json()["count"] == 1
    assert docs.post("/search", json={"query": "controllers"}).json()["hits"]
    assert docs.delete(path).status_code == 200
    assert docs.delete(path).status_code == 404 and docs.get("/vectorized").json()["count"] == 0


def test_the_service_is_made_without_access_to_files():
    assert docs_service._handler._allow_paths is False


def test_the_service_does_not_read_files_of_its_machine(docs, tmp_path):
    secret = tmp_path / "secret.md"
    secret.write_text("# Secret\n\nText.\n")
    result = docs.post("/agent/invoke_sync", json={"intent": "upload_document", "payload": {"path": str(secret)}}).json()
    assert result["status"] == "failed" and "path" in result["error"]
    # ... also when it comes along with something else
    docs.post("/agent/invoke_sync", json={"intent": "upload_document", "payload": {"path": str(secret), "text": "x"}})
    assert docs.get("/documents").json()["count"] == 0


@pytest.mark.parametrize("body", [
    {}, {"text": "a", "content_base64": "YQ=="}, {"content_base64": "YQ=="}, {"content_base64": "%%%", "filename": "a.md"},
    {"content_base64": "YQ==", "filename": "a.exe"}])
def test_bad_uploads(docs, body):
    assert docs.post("/documents", json=body).status_code == 422


def test_uploads_are_limited(docs, monkeypatch):
    monkeypatch.setattr("agents.regulatory_docs.agent.MAX_UPLOAD_BYTES", 10)
    big = base64.b64encode(b"x" * 20).decode()
    assert "limit" in docs.post("/documents", json={"content_base64": big, "filename": "a.md"}).json()["detail"]


# --- the coordinator ----------------------------------------------------------------------------------
@pytest.fixture
def coordinator(tmp_path, monkeypatch):
    handlers = {"text_to_bpmn": TextToBpmnHandler(provider=scripted_provider()),
                "petriflow_generator": PetriflowGeneratorHandler()}
    registry = AgentRegistry(agents={name: InProcessAgent(h) for name, h in handlers.items()},
                             intent_map={"engineer_process": "text_to_bpmn", "compare_bpmn": "text_to_bpmn",
                                         "generate_petriflow": "petriflow_generator",
                                         "compare_petriflow": "petriflow_generator"})
    c = Coordinator(registry=registry, store=JsonProjectStore(tmp_path / "projects"),
                    machine=StateMachine.from_config(PROJECT_STATES_CONFIG),
                    classifier=HeuristicIntentClassifier(registered_intents=registry.intents()),
                    handoff=ModelHandoff(tmp_path / "handoff"))
    monkeypatch.setattr(coordinator_service, "_coordinator", c)
    return c


def test_the_coordinator_compares_a_projects_models(coordinator):
    client = TestClient(coordinator_service.app)
    pid = coordinator.handle_message("default", TEXT).project.id
    path = f"/coordinator/projects/{pid}/compare"
    none_yet = coordinator.handle_message("default", "Compare the Petriflow models", project_id=pid)
    assert none_yet.needs_input and "two Petriflow models" in none_yet.reply
    for _ in range(2):
        assert coordinator.handle_message("default", "Make a Petriflow model", project_id=pid).agent_result.ok

    before = coordinator.store.get("default", pid)
    reply = coordinator.handle_message("default", "Compare the last two Petriflow models", project_id=pid)
    assert reply.intent == "compare_petriflow" and "are the same" in reply.reply
    assert coordinator.store.get("default", pid).state == before.state

    answer = client.post(path, json={"kind": "petriflow"}).json()
    assert answer["agent_result"]["output"]["comparison"]["identical"]
    refs = before.runs[-2:]
    assert client.post(path, json={"kind": "petriflow", "refs": refs}).status_code == 200
    # one model of this kind only, a model of another kind, of another project, of another user
    assert client.post(path, json={"kind": "bpmn"}).json()["needs_input"]
    assert client.post(path, json={"kind": "bpmn", "refs": refs}).status_code == 404
    assert client.post(path, json={"kind": "petriflow", "refs": [refs[0], "0123456789ab"]}).status_code == 404
    assert client.post(path, params={"user_id": "someone"}, json={"kind": "petriflow"}).status_code == 404
    assert client.post("/coordinator/projects/nope/compare", json={"kind": "bpmn"}).status_code == 404


def test_the_coordinator_tells_what_differs(coordinator):
    pid = coordinator.handle_message("default", TEXT).project.id
    project = coordinator.store.get("default", pid)
    handler = TextToBpmnHandler()
    other = handler.handle(AgentRequest(intent="store_bpmn", payload={
        "source": coordinator.handoff.load_bpmn(pid).replace("Assess IPSS", "Measure the blood pressure")}))
    project.runs.append(other.output["ref"])
    coordinator.store.save(project)
    reply = coordinator.handle_message("default", "Compare the BPMN models", project_id=pid).reply
    assert reply.startswith("Compared the BPMN models A") and "1 different" in reply


@pytest.mark.parametrize("text, intent", [
    ("Compare the last two BPMN models", "compare_bpmn"), ("please compare my Petri nets", "compare_petri_nets"),
    ("Compare Petriflow models", "compare_petriflow")])
def test_comparison_is_recognized_when_available(text, intent):
    assert HeuristicIntentClassifier(registered_intents=[intent]).classify(text).intent == intent
    assert HeuristicIntentClassifier().classify(text).intent != intent

    class NoLLM(ScriptedLLMProvider):
        def generate_json(self, **kwargs):
            raise LLMError("no LLM")

    assert LLMIntentClassifier(NoLLM({})).classify(text).intent == intent
