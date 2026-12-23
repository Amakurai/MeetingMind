"""Thread-safe FastAPI REST / SSE / WebSocket client and QThread workers for MeetingMind PyQt6 UI."""

from __future__ import annotations

import json
import queue
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlencode

import httpx
from PyQt6.QtCore import QThread, pyqtSignal

try:
    from websockets.sync.client import connect as _ws_connect
except Exception:  # pragma: no cover
    _ws_connect = None


class ApiError(RuntimeError):
    """Structured HTTP API error preserving status code and detail."""

    def __init__(self, status_code: int, message: str, detail: Any = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.detail = detail


def _extract_error_message(resp: httpx.Response) -> str:
    try:
        data = resp.json()
        if isinstance(data, dict):
            detail = data.get("detail")
            if isinstance(detail, str) and detail.strip():
                return detail.strip()
            if isinstance(detail, list):
                parts = [f"{(d.get('loc') or [''])[-1]}: {d.get('msg', '')}" for d in detail if isinstance(d, dict)]
                if parts:
                    return "; ".join(parts)
            msg = data.get("message")
            if isinstance(msg, str) and msg.strip():
                return msg.strip()
    except Exception:
        pass
    txt = resp.text.strip()
    return txt[:240] if txt else f"请求失败 (HTTP {resp.status_code})"


def _unwrap_list(data: Any) -> list[Any]:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in (
            "items",
            "data",
            "results",
            "segments",
            "versions",
            "meetings",
            "drafts",
            "runs",
            "documents",
            "terms",
            "templates",
            "examples",
            "suggestions",
        ):
            val = data.get(key)
            if isinstance(val, list):
                return val
    return []


def run_parallel(*calls: Callable[[], Any]) -> list[Any]:
    """Run independent read requests concurrently and preserve their result order.

    Each page previously fetched six to twelve endpoints one after another from its
    background worker. The local backend serves these reads independently, so a small
    bounded pool removes most of the accumulated request latency.
    """
    if not calls:
        return []
    if len(calls) == 1:
        return [calls[0]()]
    with ThreadPoolExecutor(
        max_workers=min(8, len(calls)),
        thread_name_prefix="mm-fetch",
    ) as pool:
        futures = [pool.submit(call) for call in calls]
        return [future.result() for future in futures]


class BackendClient:
    """Synchronous HTTP client intended to be called from QThread workers (never blocks GUI loop)."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_base = f"{self.base_url}/api"
        self.ws_base = (
            self.base_url.replace("https://", "wss://").replace("http://", "ws://")
        )
        self._lock = threading.Lock()
        self._client = httpx.Client(
            timeout=httpx.Timeout(120.0, connect=10.0),
            limits=httpx.Limits(max_keepalive_connections=16, max_connections=32),
            trust_env=False,
        )
        self._mutation_seq = 0

    @property
    def mutation_seq(self) -> int:
        with self._lock:
            return self._mutation_seq

    def mark_mutated(self) -> int:
        with self._lock:
            self._mutation_seq += 1
            return self._mutation_seq

    def close(self) -> None:
        with self._lock:
            try:
                self._client.close()
            except Exception:
                pass

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        files: Any = None,
        data: Any = None,
        raw_bytes: bool = False,
        timeout: float | None = None,
    ) -> Any:
        clean_params = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
        url = f"{self.api_base}{path}"
        req_kwargs: dict[str, Any] = {}
        if clean_params:
            req_kwargs["params"] = clean_params
        if json_body is not None:
            req_kwargs["json"] = json_body
        if files is not None:
            req_kwargs["files"] = files
        if data is not None:
            req_kwargs["data"] = data
        if timeout is not None:
            req_kwargs["timeout"] = timeout

        client = self._client
        if client.is_closed:
            with httpx.Client(timeout=timeout or 120.0, trust_env=False) as tmp:
                resp = tmp.request(method, url, **req_kwargs)
        else:
            try:
                resp = client.request(method, url, **req_kwargs)
            except RuntimeError:
                if not client.is_closed:
                    raise
                with httpx.Client(timeout=timeout or 120.0, trust_env=False) as tmp:
                    resp = tmp.request(method, url, **req_kwargs)

        if resp.status_code >= 400:
            detail: Any = None
            try:
                detail = resp.json()
            except Exception:
                pass
            raise ApiError(resp.status_code, _extract_error_message(resp), detail)

        if method.upper() in ("POST", "PUT", "PATCH", "DELETE") and path not in (
            "/knowledge/search",
            "/agent/test-connection",
            "/knowledge/glossary/suggest",
        ):
            self.mark_mutated()

        if raw_bytes:
            return resp.content
        if resp.status_code == 204 or not resp.content:
            return None
        ct = resp.headers.get("content-type", "")
        if "application/json" in ct:
            return resp.json()
        return resp.text

    # --- Health, Dashboard, Analytics & Demo Reset ---
    def health(self) -> dict[str, Any]:
        return self._request("GET", "/health", timeout=5.0)

    def get_dashboard(self) -> dict[str, Any]:
        raw = self._request("GET", "/admin/dashboard") or {}
        counts = raw.get("counts") if isinstance(raw.get("counts"), dict) else raw
        by_status = raw.get("action_items_by_status") or {}
        pending_raw = counts.get("pending_action_items")
        pending = (
            int(by_status["pending_confirm"])
            if isinstance(by_status.get("pending_confirm"), (int, float))
            else len(pending_raw)
            if isinstance(pending_raw, list)
            else int(pending_raw or 0)
        )
        return {
            "organizations": int(counts.get("organizations_count", counts.get("organizations", 0)) or 0),
            "rooms": int(counts.get("rooms_count", counts.get("rooms", 0)) or 0),
            "participants": int(counts.get("participants_count", counts.get("participants", 0)) or 0),
            "meetings": int(counts.get("meetings_count", counts.get("meetings", 0)) or 0),
            "minutes": int(counts.get("minutes_count", counts.get("minutes", 0)) or 0),
            "action_items": int(counts.get("action_items_count", counts.get("action_items", 0)) or 0),
            "pending_action_items": pending,
            "knowledge_documents": int(counts.get("knowledge_documents_count", counts.get("knowledge_documents", 0)) or 0),
            "glossary_terms": int(counts.get("glossary_terms_count", counts.get("glossary_terms", 0)) or 0),
            "templates": int(counts.get("templates_count", counts.get("templates", 0)) or 0),
        }

    def get_admin_analytics(self) -> dict[str, Any]:
        return self._request("GET", "/admin/analytics")

    def reset_demo_data(self) -> dict[str, Any]:
        return self._request("POST", "/admin/demo/reset")

    # --- Organizations ---
    def list_organizations(self, q: str | None = None) -> list[dict[str, Any]]:
        return _unwrap_list(self._request("GET", "/admin/organizations", params={"q": q}))

    def create_organization(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/admin/organizations", json_body=payload)

    def update_organization(self, org_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("PUT", f"/admin/organizations/{org_id}", json_body=payload)

    def delete_organization(self, org_id: int) -> None:
        self._request("DELETE", f"/admin/organizations/{org_id}")

    # --- Rooms ---
    def list_rooms(self, q: str | None = None) -> list[dict[str, Any]]:
        return _unwrap_list(self._request("GET", "/admin/rooms", params={"q": q}))

    def create_room(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/admin/rooms", json_body=payload)

    def update_room(self, room_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("PUT", f"/admin/rooms/{room_id}", json_body=payload)

    def delete_room(self, room_id: int) -> None:
        self._request("DELETE", f"/admin/rooms/{room_id}")

    def check_room_conflict(
        self,
        room_id: int,
        scheduled_start: str,
        duration_min: int = 60,
        exclude_meeting_id: int | None = None,
    ) -> dict[str, Any]:
        return self._request(
            "GET",
            "/admin/rooms/check-conflict",
            params={
                "room_id": room_id,
                "scheduled_start": scheduled_start,
                "duration_min": duration_min,
                "exclude_meeting_id": exclude_meeting_id,
            },
        )

    # --- Participants ---
    def list_participants(self, q: str | None = None) -> list[dict[str, Any]]:
        return _unwrap_list(self._request("GET", "/admin/participants", params={"q": q}))

    def create_participant(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/admin/participants", json_body=payload)

    def update_participant(self, pid: int, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("PUT", f"/admin/participants/{pid}", json_body=payload)

    def delete_participant(self, pid: int) -> None:
        self._request("DELETE", f"/admin/participants/{pid}")

    def import_participants_csv(
        self,
        filename: str,
        raw_bytes: bytes,
        organization_id: int | None = None,
    ) -> dict[str, Any]:
        form_data = {"organization_id": str(organization_id)} if organization_id is not None else None
        return self._request(
            "POST",
            "/admin/participants/import-csv",
            files={"file": (filename, raw_bytes, "text/csv")},
            data=form_data,
        )

    # --- Meetings ---
    def list_meetings(
        self,
        scene_type: str | None = None,
        status: str | None = None,
        q: str | None = None,
    ) -> list[dict[str, Any]]:
        return _unwrap_list(
            self._request("GET", "/meetings", params={"scene_type": scene_type, "status": status, "q": q})
        )

    def get_meeting(self, meeting_id: int) -> dict[str, Any]:
        return self._request("GET", f"/meetings/{meeting_id}")

    def create_meeting(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/meetings", json_body=payload)

    def update_meeting(self, meeting_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("PUT", f"/meetings/{meeting_id}", json_body=payload)

    def delete_meeting(self, meeting_id: int) -> None:
        self._request("DELETE", f"/meetings/{meeting_id}")

    def add_meeting_participant(
        self, meeting_id: int, participant_id: int, attendance_role: str = "attendee"
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/meetings/{meeting_id}/participants",
            json_body={"participant_id": participant_id, "attendance_role": attendance_role},
        )

    def remove_meeting_participant(self, meeting_id: int, participant_id: int) -> None:
        self._request("DELETE", f"/meetings/{meeting_id}/participants/{participant_id}")

    # --- Admin Minutes, Action Items, Agent Runs & Settings ---
    def list_admin_minutes(self, status: str | None = None, q: str | None = None) -> list[dict[str, Any]]:
        return _unwrap_list(self._request("GET", "/admin/minutes", params={"status": status, "q": q}))

    def create_admin_minutes(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/admin/minutes", json_body=payload)

    def update_admin_minutes(self, doc_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("PUT", f"/admin/minutes/{doc_id}", json_body=payload)

    def delete_admin_minutes(self, doc_id: int) -> None:
        self._request("DELETE", f"/admin/minutes/{doc_id}")

    def list_admin_agent_runs(
        self,
        task_type: str | None = None,
        status: str | None = None,
        q: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        return _unwrap_list(
            self._request(
                "GET",
                "/admin/agent-runs",
                params={"task_type": task_type, "status": status, "q": q, "limit": limit},
            )
        )

    def list_action_items(
        self,
        meeting_id: int | None = None,
        status: str | None = None,
        priority: str | None = None,
        q: str | None = None,
    ) -> list[dict[str, Any]]:
        return _unwrap_list(
            self._request(
                "GET",
                "/action-items",
                params={"meeting_id": meeting_id, "status": status, "priority": priority, "q": q},
            )
        )

    def create_action_item(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/action-items", json_body=payload)

    def update_action_item(self, item_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("PUT", f"/action-items/{item_id}", json_body=payload)

    def delete_action_item(self, item_id: int) -> None:
        self._request("DELETE", f"/action-items/{item_id}")

    def batch_confirm_action_items(self, ids: list[int], status: str = "confirmed", *, pending_only: bool = False) -> dict[str, Any]:
        return self._request("POST", "/action-items/batch-confirm", json_body={
            "ids": ids, "status": status, "pending_only": pending_only,
        })

    def export_action_items_csv(
        self,
        *,
        status: str | None = None,
        priority: str | None = None,
    ) -> bytes:
        return self._request(
            "GET",
            "/action-items/export",
            params={"status": status or None, "priority": priority or None},
            raw_bytes=True,
        )

    def get_settings(self) -> dict[str, Any]:
        raw = self._request("GET", "/admin/settings") or {}
        return {k: v for k, v in raw.items() if k.startswith("has_") or not k.endswith("_api_key")}

    def update_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        body = {k: v for k, v in payload.items() if not k.startswith("has_")}
        raw = self._request("PUT", "/admin/settings", json_body=body) or {}
        return {k: v for k, v in raw.items() if k.startswith("has_") or not k.endswith("_api_key")}

    # --- Transcripts & Audio ---
    def list_transcripts(self, meeting_id: int) -> list[dict[str, Any]]:
        return _unwrap_list(self._request("GET", f"/meetings/{meeting_id}/transcripts"))

    def get_transcript_stats(self, meeting_id: int) -> dict[str, Any]:
        return self._request("GET", f"/meetings/{meeting_id}/transcripts/stats")

    def get_meeting_audio_url(self, meeting_id: int) -> str:
        return f"{self.api_base}/meetings/{meeting_id}/audio"

    def get_transcript_ws_url(self, meeting_id: int) -> str:
        return f"{self.ws_base}/ws/meetings/{meeting_id}/transcript"

    def upload_audio_bytes(
        self,
        meeting_id: int,
        filename: str,
        raw_bytes: bytes,
        *,
        content_type: str = "audio/wav",
        language: str | None = None,
        replace_existing: bool = False,
        expected_audio: str | None = None,
        expected_asr_target: str | None = None,
    ) -> dict[str, Any]:
        form_data: dict[str, str] = {}
        if language:
            form_data["language"] = language
        if replace_existing:
            form_data["replace_existing"] = "true"
        if expected_asr_target:
            form_data["expected_asr_target"] = expected_asr_target
        if expected_audio:
            form_data["replace_audio"] = "true"
            form_data["expected_audio"] = expected_audio
        return self._request(
            "POST",
            f"/meetings/{meeting_id}/transcripts/upload-audio",
            files={"file": (filename, raw_bytes, content_type)},
            data=form_data,
            timeout=300.0,
        )

    def retranscribe_audio(
        self,
        meeting_id: int,
        *,
        replace_existing: bool = False,
        expected_audio: str | None = None,
        expected_updated_at: str | None = None,
        expected_asr_target: str | None = None,
    ) -> dict[str, Any]:
        form_data: dict[str, str] = {}
        if expected_audio:
            form_data["expected_audio"] = expected_audio
        if expected_updated_at:
            form_data["expected_updated_at"] = expected_updated_at
        if expected_asr_target:
            form_data["expected_asr_target"] = expected_asr_target
        return self._request(
            "POST",
            f"/meetings/{meeting_id}/transcripts/retranscribe",
            params={"replace_existing": str(replace_existing).lower()},
            data=form_data or None,
            timeout=300.0,
        )

    def upload_live_audio_chunk(
        self,
        meeting_id: int,
        wav_bytes: bytes,
        *,
        speaker_name: str = "发言人",
        language: str | None = None,
        auto_translate: bool = True,
        offset_sec: float = 0.0,
    ) -> dict[str, Any]:
        form_data: dict[str, str] = {
            "speaker_name": speaker_name,
            "auto_translate": "true" if auto_translate else "false",
            "offset_sec": str(round(offset_sec, 2)),
        }
        if language:
            form_data["language"] = language
        return self._request(
            "POST",
            f"/meetings/{meeting_id}/transcripts/live-chunk",
            files={"file": (f"live_{int(time.time() * 1000)}.wav", wav_bytes, "audio/wav")},
            data=form_data,
            timeout=60.0,
        )

    def transcribe_audio_snippet(self, wav_bytes: bytes, language: str = "zh") -> dict[str, Any]:
        return self._request(
            "POST",
            "/asr/transcribe-snippet",
            files={"file": (f"qa_{int(time.time() * 1000)}.wav", wav_bytes, "audio/wav")},
            data={"language": language},
            timeout=60.0,
        )

    def push_realtime_transcript(self, meeting_id: int, payload: dict[str, Any]) -> list[dict[str, Any]]:
        return _unwrap_list(self._request("POST", f"/meetings/{meeting_id}/transcripts/realtime", json_body=payload))

    def import_transcript_text(self, meeting_id: int, payload: dict[str, Any]) -> list[dict[str, Any]]:
        return _unwrap_list(
            self._request("POST", f"/meetings/{meeting_id}/transcripts/import-text", json_body=payload)
        )

    def update_transcript(self, meeting_id: int, seg_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("PUT", f"/meetings/{meeting_id}/transcripts/{seg_id}", json_body=payload)

    def delete_transcript(self, meeting_id: int, seg_id: int) -> None:
        self._request("DELETE", f"/meetings/{meeting_id}/transcripts/{seg_id}")

    def batch_replace_speaker(self, meeting_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", f"/meetings/{meeting_id}/transcripts/batch-speaker", json_body=payload)

    def merge_transcript_next(self, meeting_id: int, seg_id: int) -> list[dict[str, Any]]:
        return _unwrap_list(self._request("POST", f"/meetings/{meeting_id}/transcripts/{seg_id}/merge-next"))

    def export_transcript(self, meeting_id: int, fmt: str = "srt") -> bytes:
        return self._request(
            "GET", f"/meetings/{meeting_id}/transcripts/export", params={"format": fmt}, raw_bytes=True
        )

    # --- Knowledge Base & Hybrid RAG ---
    def list_knowledge_docs(self, category: str | None = None, q: str | None = None) -> list[dict[str, Any]]:
        return _unwrap_list(self._request("GET", "/knowledge/documents", params={"category": category, "q": q}))

    def create_knowledge_doc(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/knowledge/documents", json_body=payload)

    def update_knowledge_doc(self, doc_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("PUT", f"/knowledge/documents/{doc_id}", json_body=payload)

    def delete_knowledge_doc(self, doc_id: int) -> None:
        self._request("DELETE", f"/knowledge/documents/{doc_id}")

    def get_knowledge_doc_chunks(self, doc_id: int) -> dict[str, Any]:
        return self._request("GET", f"/knowledge/documents/{doc_id}/chunks")

    def download_knowledge_doc(self, doc_id: int) -> bytes:
        return self._request("GET", f"/knowledge/documents/{doc_id}/download", raw_bytes=True)

    def upload_knowledge_file(
        self,
        filepath: Path,
        *,
        category: str = "project_doc",
        organization_id: int | None = None,
    ) -> dict[str, Any]:
        data: dict[str, str] = {"category": category}
        if organization_id is not None:
            data["organization_id"] = str(organization_id)
        return self._request(
            "POST",
            "/knowledge/documents/upload",
            files={"file": (filepath.name, filepath.read_bytes(), "application/octet-stream")},
            data=data,
        )

    def list_glossary(self, q: str | None = None) -> list[dict[str, Any]]:
        return _unwrap_list(self._request("GET", "/knowledge/glossary", params={"q": q}))

    def create_glossary(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/knowledge/glossary", json_body=payload)

    def update_glossary(self, term_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("PUT", f"/knowledge/glossary/{term_id}", json_body=payload)

    def delete_glossary(self, term_id: int) -> None:
        self._request("DELETE", f"/knowledge/glossary/{term_id}")

    def suggest_glossary(self, meeting_id: int, limit: int = 12) -> dict[str, Any]:
        return self._request("POST", "/knowledge/glossary/suggest", json_body={"meeting_id": meeting_id, "limit": limit})

    def list_templates(self) -> list[dict[str, Any]]:
        return _unwrap_list(self._request("GET", "/knowledge/templates"))

    def create_template(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/knowledge/templates", json_body=payload)

    def update_template(self, tpl_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("PUT", f"/knowledge/templates/{tpl_id}", json_body=payload)

    def delete_template(self, tpl_id: int) -> None:
        self._request("DELETE", f"/knowledge/templates/{tpl_id}")

    def search_knowledge(
        self,
        query: str,
        *,
        categories: list[str] | None = None,
        top_k: int = 6,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"query": query, "top_k": top_k}
        if categories:
            body["categories"] = categories
        return self._request("POST", "/knowledge/search", json_body=body)

    def reindex_knowledge(self) -> dict[str, Any]:
        return self._request("POST", "/knowledge/reindex")

    def get_knowledge_stats(self) -> dict[str, Any]:
        return self._request("GET", "/knowledge/stats")

    # --- Agent Tools, Minutes, Versions, SQL & Email Drafts ---
    def test_connection(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/agent/test-connection", json_body=payload, timeout=20.0)

    def get_sql_examples(self) -> list[dict[str, Any]]:
        return _unwrap_list(self._request("GET", "/agent/sql-examples"))

    def organize_transcript(self, meeting_id: int) -> dict[str, Any]:
        return self._request("POST", f"/agent/meetings/{meeting_id}/organize-transcript")

    def correct_terminology(self, meeting_id: int) -> dict[str, Any]:
        return self._request("POST", f"/agent/meetings/{meeting_id}/correct-terminology")

    def translate_meeting(self, meeting_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", f"/agent/meetings/{meeting_id}/translate", json_body=payload, timeout=300.0)

    def get_meeting_minutes(self, meeting_id: int) -> dict[str, Any] | None:
        try:
            return self._request("GET", f"/agent/meetings/{meeting_id}/minutes")
        except ApiError as exc:
            if exc.status_code == 404:
                return None
            raise

    def update_meeting_minutes(self, meeting_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("PUT", f"/agent/meetings/{meeting_id}/minutes", json_body=payload)

    def archive_minutes_to_knowledge(self, meeting_id: int) -> dict[str, Any]:
        return self._request("POST", f"/agent/meetings/{meeting_id}/minutes/archive-to-knowledge")

    def list_minutes_versions(self, meeting_id: int) -> list[dict[str, Any]]:
        try:
            return _unwrap_list(self._request("GET", f"/agent/meetings/{meeting_id}/minutes/versions"))
        except ApiError as exc:
            if exc.status_code == 404:
                return []
            raise

    def diff_minutes_versions(self, meeting_id: int, v1: int, v2: int) -> dict[str, Any]:
        return self._request("GET", f"/agent/meetings/{meeting_id}/minutes/versions/diff", params={"v1": v1, "v2": v2})

    def rollback_minutes_version(
        self, meeting_id: int, version_number: int, expected_version: int | None = None
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/agent/meetings/{meeting_id}/minutes/versions/{version_number}/rollback",
            json_body={"change_note": f"回滚至历史版本 v{version_number}", "expected_version": expected_version},
        )

    def export_minutes(self, meeting_id: int, fmt: str = "md") -> bytes:
        return self._request(
            "GET", f"/agent/meetings/{meeting_id}/minutes/export", params={"format": fmt}, raw_bytes=True
        )

    def extract_action_items(self, meeting_id: int) -> dict[str, Any]:
        return self._request("POST", f"/agent/meetings/{meeting_id}/extract-action-items")

    def get_agent_definitions(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        prompts = self._request("GET", "/agent/prompts")
        tools = self._request("GET", "/agent/tools")
        return prompts["prompts"], [item["function"] for item in tools["tools"]]

    def list_agent_runs(self, meeting_id: int) -> list[dict[str, Any]]:
        return _unwrap_list(self._request("GET", f"/agent/meetings/{meeting_id}/runs"))

    def list_email_drafts(self, meeting_id: int) -> list[dict[str, Any]]:
        return _unwrap_list(self._request("GET", f"/agent/meetings/{meeting_id}/email-drafts"))

    def generate_email_draft(self, meeting_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", f"/agent/meetings/{meeting_id}/email-draft", json_body=payload)

    def update_email_draft(self, meeting_id: int, draft_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("PUT", f"/agent/meetings/{meeting_id}/email-drafts/{draft_id}", json_body=payload)

    def delete_email_draft(self, meeting_id: int, draft_id: int) -> None:
        self._request("DELETE", f"/agent/meetings/{meeting_id}/email-drafts/{draft_id}")

    def run_autonomous_agent(
        self, meeting_id: int, instruction: str, max_steps: int = 6
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/agent/meetings/{meeting_id}/autonomous-run",
            json_body={"instruction": instruction, "max_steps": max_steps},
            timeout=300.0,
        )

    def agent_chat(
        self,
        message: str,
        meeting_id: int | None = None,
        history: list[dict[str, str]] | None = None,
        max_steps: int = 6,
        allow_actions: bool = True,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "message": message,
            "meeting_id": meeting_id,
            "history": history or [],
            "max_steps": max_steps,
            "allow_actions": allow_actions,
        }
        return self._request(
            "POST",
            "/agent/chat",
            json_body=payload,
            timeout=300.0,
        )

    def send_email_draft(self, meeting_id: int, draft_id: int) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/agent/meetings/{meeting_id}/email-drafts/{draft_id}/send",
            timeout=30.0,
        )

    def export_email_draft_eml(self, meeting_id: int, draft_id: int) -> bytes:
        return self._request(
            "GET", f"/agent/meetings/{meeting_id}/email-drafts/{draft_id}/export-eml", raw_bytes=True
        )


# ---------------------------------------------------------------------------
# Non-Blocking QThread Workers (REST, SSE Minutes, SSE QA, WebSocket)
# ---------------------------------------------------------------------------
class TaskWorker(QThread):
    """Execute a blocking callable off the GUI thread and emit result or error."""

    finished_ok = pyqtSignal(object)
    failed = pyqtSignal(object)  # Exception instance

    def __init__(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        super().__init__()
        self._fn = fn
        self._args = args
        self._kwargs = kwargs

    def run(self) -> None:
        try:
            result = self._fn(*self._args, **self._kwargs)
            self.finished_ok.emit(result)
        except Exception as exc:
            self.failed.emit(exc)


def _iter_sse_events(resp: httpx.Response):
    """Yield `(event_name, parsed_data)` tuples from a streaming httpx SSE response."""
    event_name = "message"
    data_lines: list[str] = []
    for raw_line in resp.iter_lines():
        line = raw_line.rstrip("\r\n")
        if not line:
            if data_lines:
                raw_data = "\n".join(data_lines)
                try:
                    parsed: Any = json.loads(raw_data)
                except Exception:
                    parsed = raw_data
                yield event_name, parsed
                event_name = "message"
                data_lines = []
            continue
        if line.startswith("event:"):
            event_name = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
    if data_lines:
        raw_data = "\n".join(data_lines)
        try:
            parsed = json.loads(raw_data)
        except Exception:
            parsed = raw_data
        yield event_name, parsed


class MinutesStreamWorker(QThread):
    """Stream real 5-stage SSE progress from POST /api/agent/meetings/{id}/generate-minutes/stream."""

    step_progress = pyqtSignal(int, dict)
    completed = pyqtSignal(dict)
    failed = pyqtSignal(int, str)

    def __init__(self, api_base: str, meeting_id: int, payload: dict[str, Any]) -> None:
        super().__init__()
        self._url = f"{api_base}/agent/meetings/{meeting_id}/generate-minutes/stream"
        self._payload = payload

    def run(self) -> None:
        final_result: dict[str, Any] | None = None
        try:
            with httpx.Client(timeout=httpx.Timeout(240.0, connect=10.0), trust_env=False) as client:
                with client.stream(
                    "POST",
                    self._url,
                    json=self._payload,
                    headers={"Accept": "text/event-stream"},
                ) as resp:
                    if resp.status_code >= 400:
                        resp.read()
                        self.failed.emit(resp.status_code, _extract_error_message(resp))
                        return
                    for evt_name, data in _iter_sse_events(resp):
                        if evt_name == "step" and isinstance(data, dict):
                            self.step_progress.emit(int(data.get("step_index", 0)), data.get("trace") or {})
                        elif evt_name == "result" and isinstance(data, dict):
                            final_result = data
                        elif evt_name == "error" and isinstance(data, dict):
                            code = int(data.get("status_code", 500))
                            msg = str(data.get("detail") or data.get("message") or "纪要生成失败")
                            self.failed.emit(code, msg)
                            return
            if final_result is not None:
                self.completed.emit(final_result)
            else:
                self.failed.emit(500, "未收到纪要生成结果，请重试")
        except Exception as exc:
            self.failed.emit(500, str(exc))


class AutonomousAgentStreamWorker(QThread):
    """Stream live tool progress from POST /api/agent/meetings/{id}/autonomous-run/stream."""

    step_progress = pyqtSignal(int, dict)
    completed = pyqtSignal(dict)
    failed = pyqtSignal(int, str)

    def __init__(
        self, api_base: str, meeting_id: int, instruction: str, max_steps: int = 6
    ) -> None:
        super().__init__()
        self._url = f"{api_base}/agent/meetings/{meeting_id}/autonomous-run/stream"
        self._payload = {"instruction": instruction, "max_steps": max_steps}

    def run(self) -> None:
        final_result: dict[str, Any] | None = None
        try:
            with httpx.Client(timeout=httpx.Timeout(300.0, connect=10.0), trust_env=False) as client:
                with client.stream(
                    "POST",
                    self._url,
                    json=self._payload,
                    headers={"Accept": "text/event-stream"},
                ) as resp:
                    if resp.status_code >= 400:
                        resp.read()
                        self.failed.emit(resp.status_code, _extract_error_message(resp))
                        return
                    for evt_name, data in _iter_sse_events(resp):
                        if evt_name == "step" and isinstance(data, dict):
                            self.step_progress.emit(int(data.get("step_index", 0)), data.get("trace") or {})
                        elif evt_name == "result" and isinstance(data, dict):
                            final_result = data
                        elif evt_name == "error" and isinstance(data, dict):
                            code = int(data.get("status_code", 500))
                            msg = str(data.get("detail") or data.get("message") or "自主编排失败")
                            self.failed.emit(code, msg)
                            return
            if final_result is not None:
                self.completed.emit(final_result)
            else:
                self.failed.emit(500, "未收到自主编排结果，请重试")
        except Exception as exc:
            self.failed.emit(500, str(exc))


class AgentChatStreamWorker(QThread):
    """Stream live step progress and final reply from POST /api/agent/chat/stream."""

    step_progress = pyqtSignal(int, dict)
    completed = pyqtSignal(dict)
    failed = pyqtSignal(int, str)

    def __init__(
        self,
        api_base: str,
        message: str,
        meeting_id: int | None = None,
        history: list[dict[str, str]] | None = None,
        max_steps: int = 6,
        allow_actions: bool = True,
    ) -> None:
        super().__init__()
        self._url = f"{api_base}/agent/chat/stream"
        self._payload: dict[str, Any] = {
            "message": message,
            "meeting_id": meeting_id,
            "history": history or [],
            "max_steps": max_steps,
            "allow_actions": allow_actions,
        }
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()

    def run(self) -> None:
        final_result: dict[str, Any] | None = None
        try:
            with httpx.Client(timeout=httpx.Timeout(300.0, connect=10.0), trust_env=False) as client:
                with client.stream(
                    "POST",
                    self._url,
                    json=self._payload,
                    headers={"Accept": "text/event-stream"},
                ) as resp:
                    if resp.status_code >= 400:
                        resp.read()
                        if not self._cancel_event.is_set():
                            self.failed.emit(resp.status_code, _extract_error_message(resp))
                        return
                    for evt_name, data in _iter_sse_events(resp):
                        if self._cancel_event.is_set():
                            return
                        if evt_name == "step" and isinstance(data, dict):
                            self.step_progress.emit(int(data.get("step_index", 0)), data.get("trace") or {})
                        elif evt_name == "result" and isinstance(data, dict):
                            final_result = data
                        elif evt_name == "error" and isinstance(data, dict):
                            code = int(data.get("status_code", 500))
                            msg = str(data.get("detail") or data.get("message") or "AI Agent 请求失败")
                            self.failed.emit(code, msg)
                            return
            if self._cancel_event.is_set():
                return
            if final_result is not None:
                self.completed.emit(final_result)
            else:
                self.failed.emit(500, "未收到 AI Agent 回复，请重试")
        except Exception as exc:
            if not self._cancel_event.is_set():
                self.failed.emit(500, str(exc))


class QaStreamWorker(QThread):
    """Stream SSE traces, SQL results, citations, and tokens from POST /api/agent/meetings/{id}/qa/stream."""

    trace_received = pyqtSignal(dict)
    token_received = pyqtSignal(str)
    citations_received = pyqtSignal(list)
    sql_received = pyqtSignal(dict)
    completed = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(
        self,
        api_base: str,
        meeting_id: int,
        question: str,
        history: list[dict[str, str]] | None = None,
    ) -> None:
        super().__init__()
        self._url = f"{api_base}/agent/meetings/{meeting_id}/qa/stream"
        self._body = {
            "question": question,
            "history": history or [],
            "include_sql": True,
            "include_rag": True,
        }
        self._cancel_event = threading.Event()
        self._client_lock = threading.Lock()
        self._client: httpx.Client | None = None
        self._response: httpx.Response | None = None
        self._events: queue.Queue[tuple[str, Any]] | None = None

    def _close_active_http(self) -> None:
        with self._client_lock:
            client, response = self._client, self._response
        # Closing the active response/client also unblocks iter_lines() when the
        # server has not sent headers or the next SSE event yet.
        for resource in (response, client):
            if resource is not None:
                try:
                    resource.close()
                except Exception:
                    pass

    def cancel(self) -> None:
        self._cancel_event.set()
        with self._client_lock:
            events = self._events
        if events is not None:
            events.put(("cancelled", None))
        self._close_active_http()

    def _produce_sse(self, events: queue.Queue[tuple[str, Any]]) -> None:
        """Run blocking HTTP I/O off the QThread so cancel() can return promptly."""
        try:
            if not self._cancel_event.is_set():
                with httpx.Client(timeout=httpx.Timeout(180.0, connect=10.0), trust_env=False) as client:
                    with self._client_lock:
                        self._client = client
                    if not self._cancel_event.is_set():
                        with client.stream(
                            "POST",
                            self._url,
                            json=self._body,
                            headers={"Accept": "text/event-stream"},
                        ) as resp:
                            with self._client_lock:
                                if not self._cancel_event.is_set():
                                    self._response = resp
                            if self._cancel_event.is_set():
                                pass
                            elif resp.status_code >= 400:
                                resp.read()
                                if not self._cancel_event.is_set():
                                    events.put(("failed", (resp.status_code, _extract_error_message(resp))))
                            else:
                                for evt_name, data in _iter_sse_events(resp):
                                    if self._cancel_event.is_set():
                                        break
                                    events.put(("event", (evt_name, data)))
                                    if evt_name in ("done", "error"):
                                        break
        except Exception as exc:
            if not self._cancel_event.is_set():
                events.put(("failed", (500, str(exc))))
        finally:
            with self._client_lock:
                self._client = None
                self._response = None
            events.put(("closed", None))

    def _dispatch_event(self, evt_name: str, data: Any) -> bool:
        """Emit one stream event; return True when the stream reached a terminal event."""
        if evt_name == "trace" and isinstance(data, dict):
            self.trace_received.emit(data)
        elif evt_name == "token":
            tok = data.get("token", "") if isinstance(data, dict) else str(data)
            if tok:
                self.token_received.emit(tok)
        elif evt_name == "citations":
            cits = data.get("citations", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
            if cits:
                self.citations_received.emit(cits)
        elif evt_name == "sql_result" and isinstance(data, dict):
            self.sql_received.emit(data)
        elif evt_name == "error":
            msg = data.get("message", str(data)) if isinstance(data, dict) else str(data)
            self.failed.emit(str(msg))
            return True
        elif evt_name == "done":
            self.completed.emit(data if isinstance(data, dict) else {"status": "completed"})
            return True
        return False

    def run(self) -> None:
        events: queue.Queue[tuple[str, Any]] = queue.Queue()
        with self._client_lock:
            self._events = events
        producer = threading.Thread(
            target=self._produce_sse,
            args=(events,),
            name="meetingmind-qa-sse",
            daemon=True,
        )
        try:
            producer.start()
            while True:
                if self._cancel_event.is_set():
                    self._close_active_http()
                    self.completed.emit({"status": "cancelled"})
                    return
                try:
                    kind, payload = events.get(timeout=0.05)
                except queue.Empty:
                    continue
                if kind == "cancelled" or self._cancel_event.is_set():
                    self._close_active_http()
                    self.completed.emit({"status": "cancelled"})
                    return
                if kind == "closed":
                    self.completed.emit({"status": "completed"})
                    return
                if kind == "failed":
                    _code, message = payload
                    self.failed.emit(str(message))
                    return
                if kind == "event":
                    evt_name, data = payload
                    if self._dispatch_event(evt_name, data):
                        return
        finally:
            with self._client_lock:
                self._events = None


class TranscriptWsWorker(QThread):
    """Background WebSocket listener for live meeting transcript & caption updates."""

    segment_received = pyqtSignal(dict, bool)
    connection_changed = pyqtSignal(bool)

    def __init__(self, ws_url: str) -> None:
        super().__init__()
        self._ws_url = ws_url
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        connect = _ws_connect
        if connect is None:
            from websockets.sync.client import connect

        while not self._stop_event.is_set():
            try:
                with connect(self._ws_url, open_timeout=5.0, close_timeout=2.0) as ws:
                    self.connection_changed.emit(True)
                    last_ping = time.monotonic()
                    while not self._stop_event.is_set():
                        try:
                            raw = ws.recv(timeout=0.5)
                        except TimeoutError:
                            if time.monotonic() - last_ping >= 20.0:
                                ws.send(json.dumps({"type": "ping"}))
                                last_ping = time.monotonic()
                            continue
                        if not raw:
                            continue
                        try:
                            msg = json.loads(raw)
                        except Exception:
                            continue
                        if not isinstance(msg, dict) or msg.get("type") == "pong":
                            continue
                        seg = msg.get("segment")
                        if isinstance(seg, dict) and seg.get("text"):
                            self.segment_received.emit(seg, bool(msg.get("replace_existing", False)))
            except Exception:
                self.connection_changed.emit(False)
                if self._stop_event.wait(2.5):
                    break
        self.connection_changed.emit(False)
