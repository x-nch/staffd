"""CRM store, LangChain tools, and API routes for deals/companies/contacts."""

import json
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from staffd.api import create_app
from staffd.crm import CrmStore
from staffd.tools import crm as crm_tools


def _store(tmp_path: Path) -> CrmStore:
    return CrmStore(tmp_path / "crm.db")


def _config_dir(tmp_path: Path) -> Path:
    src = Path(__file__).parents[1] / "config"
    dst = tmp_path / "config"
    dst.mkdir()
    for name in ("models.yaml", "permissions.yaml"):
        (dst / name).write_text((src / name).read_text())
    staff = yaml.safe_load((src / "staff.yaml").read_text())
    staff["workspace"] = str(tmp_path / "workspace")
    (dst / "staff.yaml").write_text(yaml.safe_dump(staff))
    return dst


def _app(tmp_path: Path) -> TestClient:
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    return TestClient(app)


# --- CrmStore ---

def test_create_company(tmp_path):
    store = _store(tmp_path)
    company = store.create_company("Acme Corp", domain="acme.com", notes="a customer")
    assert company["id"] and len(company["id"]) == 12
    assert company["name"] == "Acme Corp"
    assert company["domain"] == "acme.com"
    assert company["notes"] == "a customer"
    assert company["created_at"].endswith("Z")
    assert company["updated_at"] == company["created_at"]

    companies = store.list_companies()
    assert len(companies) == 1
    assert companies[0]["id"] == company["id"]


def test_create_company_rejects_empty_name(tmp_path):
    store = _store(tmp_path)
    with pytest.raises(ValueError):
        store.create_company("")
    with pytest.raises(ValueError):
        store.create_company("   ")


def test_create_contact_and_list_filtered_by_company(tmp_path):
    store = _store(tmp_path)
    acme = store.create_company("Acme", domain="acme.com")
    globex = store.create_company("Globex", domain="globex.com")

    ada = store.create_contact(
        "Ada", email="ada@acme.com", company_id=acme["id"], title="Engineer",
        linkedin_url="https://linkedin.com/in/ada", notes="lead",
    )
    assert ada["company_id"] == acme["id"]
    assert ada["title"] == "Engineer"

    store.create_contact("Bob", email="bob@globex.com", company_id=globex["id"])

    acme_contacts = store.list_contacts(company_id=acme["id"])
    assert [c["name"] for c in acme_contacts] == ["Ada"]
    all_contacts = store.list_contacts()
    assert len(all_contacts) == 2


def test_create_deal_get_and_list_filters(tmp_path):
    store = _store(tmp_path)
    acme = store.create_company("Acme", domain="acme.com")
    contact = store.create_contact("Ada", company_id=acme["id"])

    deal = store.create_deal(
        "Migration", company_id=acme["id"], contact_id=contact["id"],
        stage="negotiation", value_usd=5000.0, notes="phase one",
    )
    assert deal["stage"] == "negotiation"
    assert deal["status"] == "open"
    assert deal["value_usd"] == 5000.0
    assert deal["company_id"] == acme["id"]
    assert deal["contact_id"] == contact["id"]

    got = store.get_deal(deal["id"])
    assert got is not None and got["title"] == "Migration"
    assert store.get_deal("missing") is None

    open_deals = store.list_deals(status="open")
    assert len(open_deals) == 1
    negotiation = store.list_deals(stage="negotiation")
    assert len(negotiation) == 1
    assert store.list_deals(status="won") == []


def test_update_deal_stage_change_appends_activity(tmp_path):
    store = _store(tmp_path)
    deal = store.create_deal("Migration")
    did = deal["id"]

    updated = store.update_deal(did, stage="negotiation")
    assert updated["stage"] == "negotiation"
    assert updated["id"] == did

    acts = store.list_activities(deal_id=did)
    assert len(acts) == 1
    assert acts[0]["kind"] == "stage_change"
    assert acts[0]["summary"] == "new -> negotiation"
    assert acts[0]["deal_id"] == did

    updated = store.update_deal(did, status="won", value_usd=7500.0, notes="closed")
    assert updated["status"] == "won"
    assert updated["value_usd"] == 7500.0
    assert updated["notes"] == "closed"

    acts = store.list_activities(deal_id=did)
    kinds = [a["kind"] for a in acts]
    assert "stage_change" in kinds and "status_change" in kinds
    assert any(a["summary"] == "open -> won" for a in acts)

    # value/notes only: no activity
    store.update_deal(did, value_usd=100.0, notes="n")
    assert len(store.list_activities(deal_id=did)) == 2

    assert store.update_deal("nope-such-deal", stage="new") is None


def test_log_activity_and_list_activities(tmp_path):
    store = _store(tmp_path)
    deal = store.create_deal("D")
    did = deal["id"]

    a = store.log_activity("call", "spoke to the CEO", deal_id=did)
    assert a["kind"] == "call"
    assert a["summary"] == "spoke to the CEO"
    assert a["deal_id"] == did

    store.log_activity("email", "sent intro", company_id="some-company")
    acts = store.list_activities(limit=50)
    assert len(acts) == 2
    assert acts[0]["id"] == a["id"] or acts[1]["id"] == a["id"]

    deal_acts = store.list_activities(deal_id=did)
    assert len(deal_acts) == 1
    assert deal_acts[0]["kind"] == "call"

    with pytest.raises(ValueError):
        store.log_activity("", "summary")
    with pytest.raises(ValueError):
        store.log_activity("call", "")


def test_add_signal_and_list_signals(tmp_path):
    store = _store(tmp_path)
    acme = store.create_company("Acme", domain="acme.com")
    deal = store.create_deal("D", company_id=acme["id"])

    sig = store.add_signal(
        "hiring", "hiring engineers", source="linkedin",
        company_id=acme["id"], deal_id=deal["id"],
    )
    assert sig["kind"] == "hiring"
    assert sig["detail"] == "hiring engineers"
    assert sig["source"] == "linkedin"
    assert sig["company_id"] == acme["id"]
    assert sig["deal_id"] == deal["id"]

    signals = store.list_signals(company_id=acme["id"])
    assert len(signals) == 1
    assert signals[0]["id"] == sig["id"]
    assert len(store.list_signals(limit=50)) == 1

    with pytest.raises(ValueError):
        store.add_signal("x", "")


def test_persistence_across_store_instances(tmp_path):
    path = tmp_path / "crm.db"
    store = CrmStore(path)
    company = store.create_company("PersistCo", domain="p.co")
    deal = store.create_deal("Persist deal", company_id=company["id"])

    again = CrmStore(path)
    assert again.get_deal(deal["id"])["title"] == "Persist deal"
    assert [c["name"] for c in again.list_companies()] == ["PersistCo"]
    assert again.list_deals()[0]["id"] == deal["id"]
    assert again.list_activities(deal_id=deal["id"]) == []


# --- tools ---

def test_tools_round_trip(tmp_path):
    crm_tools.configure_crm(tmp_path / "crm.db")

    company = json.loads(crm_tools.crm_create_company.invoke(
        {"name": "ToolCo", "domain": "tool.co", "notes": "n"}
    ))
    assert company["name"] == "ToolCo"
    cid = company["id"]

    contact = json.loads(crm_tools.crm_create_contact.invoke(
        {"name": "Ada", "company_id": cid, "title": "Lead"}
    ))
    assert contact["company_id"] == cid

    deal = json.loads(crm_tools.crm_create_deal.invoke(
        {"title": "Tool deal", "company_id": cid, "value_usd": 99.5}
    ))
    assert deal["title"] == "Tool deal"
    assert deal["value_usd"] == 99.5
    did = deal["id"]

    updated = json.loads(crm_tools.crm_update_deal.invoke(
        {"deal_id": did, "stage": "negotiation"}
    ))
    assert updated["stage"] == "negotiation"

    got = json.loads(crm_tools.crm_get_deal.invoke({"deal_id": did}))
    assert got["id"] == did

    listed = json.loads(crm_tools.crm_list_deals.invoke({}))
    assert len(listed) == 1

    activities = json.loads(crm_tools.crm_list_activities.invoke({"deal_id": did}))
    assert len(activities) == 1
    assert activities[0]["kind"] == "stage_change"
    assert activities[0]["summary"] == "new -> negotiation"

    missing = json.loads(crm_tools.crm_update_deal.invoke({"deal_id": "missing"}))
    assert missing == {"error": "deal not found"}
    missing_get = json.loads(crm_tools.crm_get_deal.invoke({"deal_id": "missing"}))
    assert missing_get == {"error": "deal not found"}


# --- API ---

def test_crm_api_round_trip(monkeypatch, tmp_path):
    monkeypatch.setenv("STAFFD_API_TOKEN", "s3cret")
    client = _app(tmp_path)
    headers = {"Authorization": "Bearer s3cret"}

    r = client.post(
        "/crm/deals",
        json={"title": "API deal", "company_id": None, "value_usd": 1000.0},
        headers=headers,
    )
    assert r.status_code == 201
    deal = r.json()["deal"]
    did = deal["id"]
    assert deal["stage"] == "new"
    assert deal["status"] == "open"
    assert deal["value_usd"] == 1000.0

    r = client.get("/crm/deals", headers=headers)
    assert r.status_code == 200
    assert len(r.json()["deals"]) == 1

    r = client.get(f"/crm/deals/{did}", headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["deal"]["id"] == did
    assert body["deal"]["title"] == "API deal"
    assert "activities" in body

    r = client.get("/crm/deals/nope", headers=headers)
    assert r.status_code == 404
    assert r.json() == {"detail": "deal not found"}


def test_crm_api_401_without_token(monkeypatch, tmp_path):
    monkeypatch.setenv("STAFFD_API_TOKEN", "s3cret")
    client = _app(tmp_path)
    assert client.post("/crm/deals", json={"title": "x"}).status_code == 401
    assert client.get("/crm/deals").status_code == 401
    assert client.get("/crm/deals/x").status_code == 401
