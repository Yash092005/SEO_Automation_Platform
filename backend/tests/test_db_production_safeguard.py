"""Focused tests for the production SQLite fallback safeguard."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from app import db as db_module
from app.config import settings


class TestCreateResilientEngineProductionSafeguard:
    def test_production_rejects_empty_database_url(self, monkeypatch):
        monkeypatch.setattr(settings, "environment", "production")
        monkeypatch.setattr(settings, "database_url", "")
        with pytest.raises(RuntimeError, match="DATABASE_URL must be configured"):
            db_module.create_resilient_engine()

    def test_production_rejects_placeholder_database_url(self, monkeypatch):
        monkeypatch.setattr(settings, "environment", "production")
        monkeypatch.setattr(
            settings,
            "database_url",
            "postgresql+psycopg://postgres:YOUR_PASSWORD@localhost:5432/seo_automation",
        )
        with pytest.raises(RuntimeError, match="placeholder"):
            db_module.create_resilient_engine()

    def test_production_rejects_sqlite_database_url(self, monkeypatch):
        monkeypatch.setattr(settings, "environment", "production")
        monkeypatch.setattr(settings, "database_url", "sqlite:///./seo_automation.db")
        with pytest.raises(RuntimeError, match="SQLite is not permitted"):
            db_module.create_resilient_engine()

    def test_production_raises_when_postgres_connection_fails(self, monkeypatch):
        monkeypatch.setattr(settings, "environment", "production")
        monkeypatch.setattr(
            settings,
            "database_url",
            "postgresql+psycopg://user:secret@db.example.com:5432/seo_prod",
        )
        with patch.object(
            db_module, "create_engine", side_effect=ConnectionError("connection refused")
        ):
            with pytest.raises(RuntimeError, match="Refusing to fall back to SQLite") as exc_info:
                db_module.create_resilient_engine()
        # Error message must not leak the connection string or password.
        assert "secret" not in str(exc_info.value)
        assert "db.example.com" not in str(exc_info.value)


class TestCreateResilientEngineDevFallback:
    def test_development_falls_back_to_sqlite_on_placeholder_url(self, monkeypatch):
        monkeypatch.setattr(settings, "environment", "development")
        monkeypatch.setattr(
            settings,
            "database_url",
            "postgresql+psycopg://postgres:YOUR_PASSWORD@localhost:5432/seo_automation",
        )
        eng = db_module.create_resilient_engine()
        try:
            assert eng.dialect.name == "sqlite"
        finally:
            eng.dispose()

    def test_development_falls_back_to_sqlite_on_postgres_error(self, monkeypatch):
        monkeypatch.setattr(settings, "environment", "development")
        monkeypatch.setattr(
            settings,
            "database_url",
            "postgresql+psycopg://user:pass@unreachable.local:5432/seo_dev",
        )
        real_create_engine = db_module.create_engine

        def fail_postgres(url, *args, **kwargs):
            if str(url).startswith("postgresql"):
                raise ConnectionError("unreachable")
            return real_create_engine(url, *args, **kwargs)

        with patch.object(db_module, "create_engine", side_effect=fail_postgres):
            eng = db_module.create_resilient_engine()
        try:
            assert eng.dialect.name == "sqlite"
        finally:
            eng.dispose()


class TestHealthEndpointProductionDbCheck:
    def test_health_ok_in_test_environment_with_sqlite(self, client, monkeypatch):
        monkeypatch.setattr(settings, "environment", "test")
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json()["status"] == "ok"

    def test_health_returns_503_in_production_with_sqlite(self, client, monkeypatch):
        monkeypatch.setattr(settings, "environment", "production")
        response = client.get("/health")
        assert response.status_code == 503
        body = response.json()
        assert body["status"] == "error"
        assert "postgresql" in body["detail"].lower()

    def test_health_returns_200_in_production_with_healthy_postgres(self, client, monkeypatch):
        monkeypatch.setattr(settings, "environment", "production")
        with patch("app.main.check_database_health", return_value=(True, "ok")):
            response = client.get("/health")
        assert response.status_code == 200
        assert response.json()["status"] == "ok"

    def test_check_database_health_handles_query_failure(self, monkeypatch):
        monkeypatch.setattr(settings, "environment", "production")
        fake_engine = MagicMock()
        fake_engine.dialect.name = "postgresql"
        fake_engine.connect.side_effect = RuntimeError("db down")
        ok, detail = db_module.check_database_health(fake_engine)
        assert ok is False
        assert "RuntimeError" in detail

    def test_check_database_health_returns_ok_for_healthy_postgres(self, monkeypatch):
        monkeypatch.setattr(settings, "environment", "production")
        fake_conn = MagicMock()
        fake_engine = MagicMock()
        fake_engine.dialect.name = "postgresql"
        fake_engine.connect.return_value.__enter__.return_value = fake_conn
        fake_engine.connect.return_value.__exit__.return_value = False

        ok, detail = db_module.check_database_health(fake_engine)
        assert (ok, detail) == (True, "ok")
        assert fake_conn.execute.called

    def test_check_database_health_does_not_expose_credentials_or_url(self, monkeypatch):
        monkeypatch.setattr(settings, "environment", "production")
        fake_engine = MagicMock()
        fake_engine.dialect.name = "postgresql"
        fake_engine.connect.side_effect = RuntimeError(
            "failed connecting to postgresql+psycopg://admin:super-secret@neon.example.com/prod"
        )

        ok, detail = db_module.check_database_health(fake_engine)
        assert ok is False
        assert "RuntimeError" in detail
        assert "super-secret" not in detail
        assert "neon.example.com" not in detail
        assert "postgresql" not in detail

    def test_health_returns_503_in_production_on_postgres_failure(self, client, monkeypatch):
        monkeypatch.setattr(settings, "environment", "production")
        with patch(
            "app.main.check_database_health",
            return_value=(False, "Database connectivity check failed (OperationalError)."),
        ):
            response = client.get("/health")
        assert response.status_code == 503
        body = response.json()
        assert body["status"] == "error"
        assert "OperationalError" in body["detail"]


class TestLifespanProductionDatabaseGuard:
    @pytest.mark.asyncio
    async def test_production_lifespan_rejects_sqlite_before_init_db(self, monkeypatch):
        from app import main as main_module

        monkeypatch.setattr(settings, "environment", "production")
        monkeypatch.setattr(settings, "secret_key", "prod-secret-value-not-default-1234567890")
        monkeypatch.setattr(settings, "bootstrap_admin_password", "StrongProdPassword!123")

        fake_engine = MagicMock()
        fake_engine.dialect.name = "sqlite"
        mock_init_db = MagicMock()

        monkeypatch.setattr(main_module, "engine", fake_engine)
        monkeypatch.setattr(main_module, "init_db", mock_init_db)

        with pytest.raises(RuntimeError, match="SQLite is not permitted"):
            async with main_module.lifespan(main_module.app):
                pass

        mock_init_db.assert_not_called()
