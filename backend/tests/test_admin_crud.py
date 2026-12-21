"""Comprehensive CRUD tests for Admin, Meetings, Minutes, Action Items, Settings & Dashboard."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.entities import MinutesVersion
from app.seed.seed_data import seed_demo_data


def test_root_and_health(client: TestClient) -> None:
    r_root = client.get("/")
    assert r_root.status_code == 200
    root_data = r_root.json()
    assert "admin" in root_data["loaded_routers"]

    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    health = r_health.json()
    assert health["status"] == "ok"
    assert health["database"] == "connected"
    assert "admin" in health["loaded_routers"]
    assert health["port"] == 18080
    assert health["frontend_port"] == 15173
    assert health["llm_mode"] in ("offline_fallback", "configured")
    assert health["environment"]


def test_seed_idempotency_and_dashboard(seeded_client: TestClient, db_session: Session) -> None:
    # Calling seed again must be idempotent
    res_second = seed_demo_data(db_session)
    assert res_second["seeded"] is False

    r_dash = seeded_client.get("/api/admin/dashboard")
    assert r_dash.status_code == 200
    dash = r_dash.json()
    assert dash["organizations_count"] >= 5
    assert dash["rooms_count"] >= 6
    assert dash["participants_count"] >= 12
    assert dash["templates_count"] >= 6
    assert dash["meetings_count"] >= 6
    assert dash["minutes_count"] >= 6
    assert dash["action_items_count"] >= 12
    assert dash["knowledge_documents_count"] >= 10
    assert dash["glossary_terms_count"] >= 30
    assert len(dash["recent_meetings"]) >= 5
    assert isinstance(dash["meetings_by_scene"], dict)
    assert isinstance(dash["action_items_by_status"], dict)


def test_admin_analytics_and_demo_reset(seeded_client: TestClient) -> None:
    # 1. Verify /api/admin/analytics structure & data
    r_ana = seeded_client.get("/api/admin/analytics")
    assert r_ana.status_code == 200, r_ana.text
    ana = r_ana.json()
    assert len(ana["meetings_by_scene"]) >= 3
    assert sum(x["count"] for x in ana["meetings_by_scene"]) >= 6
    assert len(ana["meetings_by_status"]) >= 1
    assert len(ana["action_items_by_status"]) >= 1
    assert len(ana["action_items_by_priority"]) >= 1
    assert len(ana["room_utilization"]) >= 6
    assert len(ana["org_activity"]) >= 5
    assert isinstance(ana["agent_runs_by_type"], list)
    assert ana["total_transcript_segments"] >= 20
    assert ana["total_audio_duration_sec"] > 0
    assert ana["meetings_with_audio_count"] >= 2
    assert ana["bilingual_translated_segments"] >= 20
    assert ana["knowledge_doc_count"] >= 10
    assert ana["glossary_count"] >= 30

    # 2. Mutate DB with transient test data, then reset via /api/admin/demo/reset
    tmp_org = seeded_client.post(
        "/api/admin/organizations",
        json={"name": "临时测试组织", "code": "TMP-RESET-ORG"},
    )
    assert tmp_org.status_code == 201
    tmp_meeting = seeded_client.post(
        "/api/meetings",
        json={"title": "将被重置清理的临时会议"},
    )
    assert tmp_meeting.status_code == 201

    r_reset = seeded_client.post("/api/admin/demo/reset")
    assert r_reset.status_code == 200, r_reset.text
    reset_data = r_reset.json()
    assert reset_data["reset"] is True
    assert reset_data["summary"]["meetings"] >= 6

    # Confirm transient data removed and seeded data intact
    orgs_after = seeded_client.get("/api/admin/organizations", params={"q": "TMP-RESET-ORG"}).json()
    assert orgs_after == []
    meetings_after = seeded_client.get("/api/meetings").json()
    assert len(meetings_after) == 6
    assert not any(m["title"] == "将被重置清理的临时会议" for m in meetings_after)

    # Confirm pre-seeded WAV audio files exist and play cleanly after reset
    with_audio = [m for m in meetings_after if m.get("audio_file_path")]
    assert len(with_audio) >= 2
    for m in with_audio:
        audio_r = seeded_client.get(f"/api/meetings/{m['id']}/audio")
        assert audio_r.status_code == 200
        assert "audio/wav" in audio_r.headers.get("content-type", "")
        assert audio_r.content[:4] == b"RIFF"


def test_organizations_crud(client: TestClient) -> None:
    # Create parent org
    r_create = client.post(
        "/api/admin/organizations",
        json={
            "name": "测试总部",
            "code": "TEST-HQ",
            "description": "测试组织描述",
        },
    )
    assert r_create.status_code == 201
    org = r_create.json()
    org_id = org["id"]
    assert org["name"] == "测试总部"
    assert org["code"] == "TEST-HQ"

    # Duplicate code rejected
    r_dup = client.post(
        "/api/admin/organizations",
        json={"name": "重复组织", "code": "TEST-HQ"},
    )
    assert r_dup.status_code == 400

    # Create child org
    r_child = client.post(
        "/api/admin/organizations",
        json={"name": "算法部", "code": "TEST-AI", "parent_id": org_id},
    )
    assert r_child.status_code == 201
    child_id = r_child.json()["id"]

    # List & search
    r_list = client.get("/api/admin/organizations", params={"q": "算法"})
    assert r_list.status_code == 200
    assert len(r_list.json()) == 1
    assert r_list.json()[0]["id"] == child_id

    # Get by ID
    r_get = client.get(f"/api/admin/organizations/{org_id}")
    assert r_get.status_code == 200
    assert r_get.json()["code"] == "TEST-HQ"

    # Self-parent rejected
    r_self = client.put(
        f"/api/admin/organizations/{org_id}",
        json={"parent_id": org_id},
    )
    assert r_self.status_code == 400

    # Update
    r_upd = client.put(
        f"/api/admin/organizations/{org_id}",
        json={"name": "测试集团总部", "description": "已更新描述"},
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["name"] == "测试集团总部"

    # Delete
    r_del = client.delete(f"/api/admin/organizations/{child_id}")
    assert r_del.status_code == 200
    assert r_del.json()["deleted"] is True

    # Missing returns 404
    assert client.get(f"/api/admin/organizations/{child_id}").status_code == 404


def test_meeting_rooms_crud(client: TestClient) -> None:
    org_id = client.post(
        "/api/admin/organizations",
        json={"name": "研发中心", "code": "RD-01"},
    ).json()["id"]

    r_create = client.post(
        "/api/admin/rooms",
        json={
            "name": "星辰会议室 801",
            "location": "B座 8层",
            "capacity": 16,
            "equipment": "4K大屏,全向麦",
            "status": "available",
            "organization_id": org_id,
        },
    )
    assert r_create.status_code == 201
    room = r_create.json()
    room_id = room["id"]
    assert room["organization_name"] == "研发中心"
    assert room["capacity"] == 16

    # Filter by status and organization_id and q
    r_list = client.get(
        "/api/admin/rooms",
        params={"q": "星辰", "status": "available", "organization_id": org_id},
    )
    assert r_list.status_code == 200
    assert len(r_list.json()) == 1

    # Get & Update
    assert client.get(f"/api/admin/rooms/{room_id}").status_code == 200
    r_upd = client.put(
        f"/api/admin/rooms/{room_id}",
        json={"status": "occupied", "capacity": 24},
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["status"] == "occupied"
    assert r_upd.json()["capacity"] == 24

    # Delete & 404
    assert client.delete(f"/api/admin/rooms/{room_id}").status_code == 200
    assert client.get(f"/api/admin/rooms/{room_id}").status_code == 404


def test_participants_crud(client: TestClient) -> None:
    org_id = client.post(
        "/api/admin/organizations",
        json={"name": "产品部", "code": "PROD-01"},
    ).json()["id"]

    r_create = client.post(
        "/api/admin/participants",
        json={
            "name": "张明宇",
            "email": "mingyu.zhang@example.com",
            "role_title": "资深架构师",
            "department": "核心平台部",
            "aliases": "明宇,Mingyu,张工",
            "expertise": "RAG,FastAPI,分布式系统",
            "organization_id": org_id,
        },
    )
    assert r_create.status_code == 201
    p = r_create.json()
    pid = p["id"]
    assert p["organization_name"] == "产品部"

    # Search by alias & department
    r_list = client.get(
        "/api/admin/participants",
        params={"q": "Mingyu", "department": "核心平台", "organization_id": org_id},
    )
    assert r_list.status_code == 200
    assert len(r_list.json()) == 1
    assert r_list.json()[0]["id"] == pid

    # Get & Update
    assert client.get(f"/api/admin/participants/{pid}").status_code == 200
    r_upd = client.put(
        f"/api/admin/participants/{pid}",
        json={"role_title": "首席架构师"},
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["role_title"] == "首席架构师"

    # Delete & 404
    assert client.delete(f"/api/admin/participants/{pid}").status_code == 200
    assert client.get(f"/api/admin/participants/{pid}").status_code == 404


def test_meetings_crud_and_participants_management(client: TestClient) -> None:
    org_id = client.post(
        "/api/admin/organizations",
        json={"name": "AI实验室", "code": "AI-LAB"},
    ).json()["id"]
    room_id = client.post(
        "/api/admin/rooms",
        json={"name": "创新室 201", "organization_id": org_id},
    ).json()["id"]
    p1 = client.post(
        "/api/admin/participants",
        json={"name": "李华", "email": "lihua@example.com", "organization_id": org_id},
    ).json()["id"]
    p2 = client.post(
        "/api/admin/participants",
        json={"name": "王敏", "email": "wangmin@example.com", "organization_id": org_id},
    ).json()["id"]

    # Create meeting
    r_create = client.post(
        "/api/meetings",
        json={
            "title": "Q4 智能会议架构评审会",
            "scene_type": "meeting",
            "status": "in_progress",
            "language": "zh",
            "target_language": "en",
            "organization_id": org_id,
            "room_id": room_id,
            "host_id": p1,
            "participant_ids": [p1, p2],
        },
    )
    assert r_create.status_code == 201
    m = r_create.json()
    mid = m["id"]
    assert m["organization_name"] == "AI实验室"
    assert m["room_name"] == "创新室 201"
    assert m["host_name"] == "李华"
    assert len(m["participants"]) == 2

    # List with filters
    r_list = client.get(
        "/api/meetings",
        params={"q": "架构评审", "scene_type": "meeting", "status": "in_progress", "room_id": room_id},
    )
    assert r_list.status_code == 200
    assert len(r_list.json()) == 1

    # Detail aggregation
    r_detail = client.get(f"/api/meetings/{mid}")
    assert r_detail.status_code == 200
    detail = r_detail.json()
    assert detail["organization"]["id"] == org_id
    assert detail["room"]["id"] == room_id
    assert detail["host"]["id"] == p1
    assert isinstance(detail["transcripts"], list)
    assert isinstance(detail["action_items"], list)
    assert isinstance(detail["agent_runs"], list)
    assert isinstance(detail["email_drafts"], list)

    # Update meeting
    r_upd = client.put(
        f"/api/meetings/{mid}",
        json={"status": "completed", "title": "Q4 智能会议架构终审会"},
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["status"] == "completed"
    assert r_upd.json()["title"] == "Q4 智能会议架构终审会"

    # Update participant role & remove participant
    r_add_p = client.post(
        f"/api/meetings/{mid}/participants",
        json={"participant_id": p2, "attendance_role": "presenter"},
    )
    assert r_add_p.status_code == 200
    roles = {x["participant_id"]: x["attendance_role"] for x in r_add_p.json()["participants"]}
    assert roles[p2] == "presenter"

    r_rm_p = client.delete(f"/api/meetings/{mid}/participants/{p2}")
    assert r_rm_p.status_code == 200
    assert r_rm_p.json()["deleted"] is True

    # Delete meeting
    assert client.delete(f"/api/meetings/{mid}").status_code == 200
    assert client.get(f"/api/meetings/{mid}").status_code == 404


def test_admin_minutes_crud_and_versioning(client: TestClient, db_session: Session) -> None:
    mid = client.post(
        "/api/meetings",
        json={"title": "版本控制测试会", "scene_type": "meeting"},
    ).json()["id"]

    # Create minutes
    r_create = client.post(
        "/api/admin/minutes",
        json={
            "meeting_id": mid,
            "title": "版本控制测试会纪要",
            "summary": "初始摘要内容",
            "sections_json": [{"title": "议题一", "bullets": ["讨论架构"]}],
            "decisions_json": ["同意采用 SQLite + SQLAlchemy 2.0"],
            "risks_json": ["外网不可用时需离线降级"],
            "markdown_content": "# 版本控制测试会纪要\n\n初始内容",
            "status": "draft",
            "change_note": "首次生成",
            "created_by": "tester",
        },
    )
    assert r_create.status_code == 201
    doc = r_create.json()
    doc_id = doc["id"]
    assert doc["current_version"] == 1
    assert doc["meeting_title"] == "版本控制测试会"
    assert len(doc["sections"]) == 1
    assert len(doc["decisions"]) == 1
    assert len(doc["risks"]) == 1

    # Duplicate minutes for same meeting rejected
    r_dup = client.post(
        "/api/admin/minutes",
        json={"meeting_id": mid, "title": "重复纪要"},
    )
    assert r_dup.status_code == 400

    # Filter list
    r_list = client.get("/api/admin/minutes", params={"q": "版本控制", "status": "draft", "meeting_id": mid})
    assert r_list.status_code == 200
    assert len(r_list.json()) == 1

    # Content edit creates version 2
    r_upd = client.put(
        f"/api/admin/minutes/{doc_id}",
        json={
            "summary": "人工修订后的摘要",
            "markdown_content": "# 版本控制测试会纪要\n\n人工修订内容",
            "status": "reviewed",
            "change_note": "人工校对摘要",
            "created_by": "admin",
        },
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["current_version"] == 2
    assert r_upd.json()["status"] == "reviewed"

    versions = (
        db_session.query(MinutesVersion)
        .filter(MinutesVersion.minutes_id == doc_id)
        .order_by(MinutesVersion.version_number.asc())
        .all()
    )
    assert [v.version_number for v in versions] == [1, 2]
    assert versions[1].change_note == "人工校对摘要"

    # Status-only update should not bump version
    r_status = client.put(f"/api/admin/minutes/{doc_id}", json={"status": "published"})
    assert r_status.status_code == 200
    assert r_status.json()["status"] == "published"
    assert r_status.json()["current_version"] == 2

    # Delete
    assert client.delete(f"/api/admin/minutes/{doc_id}").status_code == 200
    assert client.get(f"/api/admin/minutes/{doc_id}").status_code == 404


def test_action_items_crud_and_batch_confirm(client: TestClient) -> None:
    p = client.post(
        "/api/admin/participants",
        json={"name": "周明轩", "email": "zhou@example.com"},
    ).json()
    mid = client.post(
        "/api/meetings",
        json={"title": "待办测试会议"},
    ).json()["id"]

    # Create two items (first auto-matches assignee_id by assignee_name)
    r1 = client.post(
        "/api/action-items",
        json={
            "meeting_id": mid,
            "title": "完成接口联调",
            "description": "核对全部字段",
            "assignee_name": "周明轩",
            "due_date": "2026-12-01",
            "priority": "high",
            "status": "pending_confirm",
            "source_timestamp": 42.5,
        },
    )
    assert r1.status_code == 201
    item1 = r1.json()
    assert item1["assignee_id"] == p["id"]
    assert item1["meeting_title"] == "待办测试会议"

    r2 = client.post(
        "/api/action-items",
        json={
            "meeting_id": mid,
            "title": "补充压力测试报告",
            "assignee_name": "陈思琪",
            "priority": "urgent",
            "status": "pending_confirm",
        },
    )
    assert r2.status_code == 201
    item2 = r2.json()

    # Filter queries
    r_filt = client.get(
        "/api/action-items",
        params={"meeting_id": mid, "priority": "high", "assignee_name": "周明轩", "q": "联调"},
    )
    assert r_filt.status_code == 200
    assert len(r_filt.json()) == 1

    # Single update
    r_upd = client.put(
        f"/api/action-items/{item1['id']}",
        json={"priority": "urgent", "description": "已更新描述"},
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["priority"] == "urgent"

    # Batch confirm invalid status -> 400
    r_bad = client.post(
        "/api/action-items/batch-confirm",
        json={"ids": [item1["id"], item2["id"]], "status": "invalid_status"},
    )
    assert r_bad.status_code == 400

    # Batch confirm valid status
    r_batch = client.post(
        "/api/action-items/batch-confirm",
        json={"ids": [item1["id"], item2["id"]], "status": "confirmed"},
    )
    assert r_batch.status_code == 200
    batch_data = r_batch.json()
    assert batch_data["updated_count"] == 2
    assert batch_data["status"] == "confirmed"
    assert all(it["status"] == "confirmed" for it in batch_data["items"])

    # Delete
    assert client.delete(f"/api/action-items/{item2['id']}").status_code == 200
    assert client.get(f"/api/action-items/{item2['id']}").status_code == 404


def test_system_settings_read_and_update(client: TestClient) -> None:
    r_init = client.get("/api/admin/settings")
    assert r_init.status_code == 200
    init_data = r_init.json()
    assert "llm_base_url" in init_data
    assert "asr_mode" in init_data

    r_put = client.put(
        "/api/admin/settings",
        json={
            "llm_base_url": "https://api.deepseek.com/v1",
            "llm_api_key": "sk-test-123456",
            "asr_api_key": "sk-example-asr",
            "embedding_api_key": "sk-example-embedding",
            "llm_model": "deepseek-chat",
            "asr_mode": "whisper_api",
            "default_language": "zh",
            "default_target_language": "en",
            "extra": {"custom_flag": "enabled"},
        },
    )
    assert r_put.status_code == 200
    updated = r_put.json()
    assert updated["llm_base_url"] == "https://api.deepseek.com/v1"
    assert updated["llm_model"] == "deepseek-chat"
    assert updated["asr_mode"] == "whisper_api"
    for key in ("llm_api_key", "asr_api_key", "embedding_api_key"):
        assert updated["has_" + key] is True
        assert not updated.get(key)
    assert updated["extra"].get("custom_flag") == "enabled"

    # Verify persistence on re-read
    r_get = client.get("/api/admin/settings")
    assert r_get.status_code == 200
    assert r_get.json()["llm_model"] == "deepseek-chat"
    assert r_get.json()["has_llm_api_key"] is True
    assert all(not r_get.json().get(k) for k in ("llm_api_key", "asr_api_key", "embedding_api_key"))

    # Clear API key
    r_clear = client.put("/api/admin/settings", json={"llm_api_key": ""})
    assert r_clear.status_code == 200
    assert r_clear.json()["has_llm_api_key"] is False
