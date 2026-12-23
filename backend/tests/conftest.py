"""Shared pytest fixtures for isolated SQLite database and FastAPI TestClient."""

from __future__ import annotations

import io
import math
import struct
import wave
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

import app.core.config as app_config
import app.core.database as app_database
import app.main as app_main
from app.core.database import Base, get_db, init_db
from app.seed.seed_data import seed_demo_data


def generate_wav_bytes(
    duration_sec: float = 3.0,
    sample_rate: int = 16000,
    segments: list[tuple[float, float, float]] | None = None,
) -> bytes:
    """Generate a real PCM-16 mono WAV byte stream with voiced/silent regions.

    `segments`: list of (start_sec, end_sec, freq_hz) tone bursts; silence elsewhere.
    """
    if segments is None:
        segments = [
            (0.1, 0.9, 440.0),
            (1.2, 2.0, 523.25),
            (2.2, 2.9, 659.25),
        ]

    total_frames = int(duration_sec * sample_rate)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)

        frames = bytearray()
        for i in range(total_frames):
            t = i / sample_rate
            amplitude = 0.0
            for start_s, end_s, freq in segments:
                if start_s <= t <= end_s:
                    amplitude = 14000.0 * math.sin(2.0 * math.pi * freq * t)
                    break
            frames.extend(struct.pack("<h", int(amplitude)))
        wf.writeframes(bytes(frames))
    return buf.getvalue()


@pytest.fixture()
def sample_wav_bytes() -> bytes:
    """Real 3.0s 16kHz mono PCM WAV audio bytes with 3 voiced bursts."""
    return generate_wav_bytes(duration_sec=3.0)


@pytest.fixture()
def test_db_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[dict[str, Any], None, None]:
    """Provision an isolated per-test SQLite file, SessionLocal, and uploads directory."""
    db_file = tmp_path / "test_meetingmind.db"
    uploads_dir = tmp_path / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    db_url = f"sqlite:///{db_file.as_posix()}"

    test_engine: Engine = create_engine(
        db_url,
        connect_args={"check_same_thread": False},
        future=True,
    )
    TestingSessionLocal = sessionmaker(
        bind=test_engine,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
        class_=Session,
    )

    monkeypatch.setenv("MEETINGMIND_SKIP_SEED", "1")
    # Test fixtures always start offline, even on a workstation configured for cloud speech.
    monkeypatch.setenv("MEETINGMIND_OFFLINE_MODEL_DIR", str(tmp_path / "no-model"))
    monkeypatch.setenv("MEETINGMIND_TRANSLATION_DIR", str(tmp_path / "no-translation"))
    for key in ("llm_api_key", "asr_api_key", "embedding_api_key"):
        monkeypatch.setattr(app_config.settings, key, "")
    # Keep tests independent of a developer's local .env provider selection.  Individual
    # tests opt in to Gemini/OpenAI explicitly through persisted runtime settings.
    monkeypatch.setattr(app_config.settings, "embedding_provider", "auto")
    monkeypatch.setattr(app_config.settings, "embedding_base_url", "")
    monkeypatch.setattr(app_config.settings, "embedding_model", "")
    monkeypatch.setattr(app_config.settings, "asr_mode", "local")
    monkeypatch.setattr(app_config, "UPLOADS_DIR", uploads_dir)
    monkeypatch.setattr(app_config.settings, "database_url", db_url)
    monkeypatch.setattr(app_database, "engine", test_engine)
    monkeypatch.setattr(app_database, "SessionLocal", TestingSessionLocal)
    monkeypatch.setattr(app_main, "SessionLocal", TestingSessionLocal)

    # Also patch transcription_service / rag_service / agent_service / seed_data UPLOADS_DIR or SessionLocal if loaded
    for mod_name in (
        "app.seed.seed_data",
        "app.routers.admin",
        "app.services.transcription_service",
        "app.routers.transcription",
        "app.services.agent_service",
        "app.routers.agent",
        "app.services.rag_service",
        "app.routers.knowledge",
    ):
        try:
            mod = __import__(mod_name, fromlist=["*"])
        except Exception:
            continue
        if hasattr(mod, "UPLOADS_DIR"):
            monkeypatch.setattr(mod, "UPLOADS_DIR", uploads_dir)
        if hasattr(mod, "SessionLocal"):
            monkeypatch.setattr(mod, "SessionLocal", TestingSessionLocal)
        if hasattr(mod, "engine"):
            monkeypatch.setattr(mod, "engine", test_engine)

    init_db(bind_engine=test_engine)

    try:
        yield {
            "engine": test_engine,
            "session_factory": TestingSessionLocal,
            "db_file": db_file,
            "uploads_dir": uploads_dir,
        }
    finally:
        Base.metadata.drop_all(bind=test_engine)
        test_engine.dispose()


@pytest.fixture()
def db_session(test_db_env: dict[str, Any]) -> Generator[Session, None, None]:
    """Yield a clean SQLAlchemy Session bound to the isolated test DB."""
    session: Session = test_db_env["session_factory"]()
    try:
        yield session
    finally:
        session.close()


def _build_test_client(test_db_env: dict[str, Any], seed: bool = False) -> Generator[TestClient, None, None]:
    session_factory = test_db_env["session_factory"]
    if seed:
        s = session_factory()
        try:
            seed_demo_data(s)
        finally:
            s.close()

    fastapi_app = app_main.create_app()

    def _override_get_db() -> Generator[Session, None, None]:
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    fastapi_app.dependency_overrides[get_db] = _override_get_db

    with TestClient(fastapi_app) as test_client:
        yield test_client

    fastapi_app.dependency_overrides.clear()


@pytest.fixture()
def client(test_db_env: dict[str, Any]) -> Generator[TestClient, None, None]:
    """FastAPI TestClient backed by an empty isolated SQLite DB."""
    yield from _build_test_client(test_db_env, seed=False)


@pytest.fixture()
def seeded_client(test_db_env: dict[str, Any]) -> Generator[TestClient, None, None]:
    """FastAPI TestClient backed by an isolated SQLite DB pre-populated with demo seed data."""
    yield from _build_test_client(test_db_env, seed=True)
