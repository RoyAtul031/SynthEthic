"""
API, Auth, IDOR Isolation, Upload Validation, and Async Synthesis Tests
"""
import io
import json
from datetime import datetime

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.engine.gan_model import TabularDPWGAN
from app.main import app
from app.storage.store import store


@pytest.fixture(autouse=True)
def isolated_data_dir(tmp_path):
    """Isolate SQLite + CSV storage into a temporary directory per test."""
    store.configure(str(tmp_path))
    yield tmp_path


@pytest.fixture
def client():
    return TestClient(app)


def _auth_header(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _register_and_login(client: TestClient, email: str, password: str = "SecurePass123!", name: str = "Test User") -> str:
    res = client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": password,
            "name": name,
            "organization": "Test Org",
            "role": "AI Research Engineer",
        },
    )
    assert res.status_code == 201, res.text
    return res.json()["access_token"]


def _valid_csv_bytes(rows: int = 25, include_nan_inf: bool = False) -> bytes:
    lines = ["patient_id,age,score,category"]
    for i in range(rows):
        age = 20 + (i % 50)
        score = 50.5 + i * 0.5
        cat = ["A", "B", "C"][i % 3]
        if include_nan_inf and i == 3:
            lines.append(f"PAT_{i},,inf,{cat}")
        elif include_nan_inf and i == 4:
            lines.append(f"PAT_{i},33,nan,")
        else:
            lines.append(f"PAT_{i},{age},{score},{cat}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def test_health_and_cors_configuration(client: TestClient):
    res = client.get("/api/v1/health")
    assert res.status_code == 200
    assert res.json()["status"] == "healthy"
    assert "*" not in settings.CORS_ORIGINS


def test_demo_login_register_and_me(client: TestClient):
    # Seeded demo login
    login_res = client.post(
        "/api/v1/auth/login",
        json={"email": "analyst@synthethic.io", "password": "SynthDemo123!"},
    )
    assert login_res.status_code == 200
    token = login_res.json()["access_token"]
    assert not token.startswith("synth_jwt_")
    assert len(token.split(".")) == 3

    me_res = client.get("/api/v1/auth/me", headers=_auth_header(token))
    assert me_res.status_code == 200
    assert me_res.json()["email"] == "analyst@synthethic.io"

    # Bad password
    bad_login = client.post(
        "/api/v1/auth/login",
        json={"email": "analyst@synthethic.io", "password": "WrongPassword"},
    )
    assert bad_login.status_code == 401

    # Register and duplicate conflict
    user_token = _register_and_login(client, "alice@example.com", name="Alice")
    assert len(user_token.split(".")) == 3

    dup_res = client.post(
        "/api/v1/auth/register",
        json={"email": "alice@example.com", "password": "Password123!", "name": "Alice Dup"},
    )
    assert dup_res.status_code == 409

    # Tampered token rejected
    tampered = token[:-4] + "XXXX"
    assert client.get("/api/v1/auth/me", headers=_auth_header(tampered)).status_code == 401


def test_protected_endpoints_require_auth(client: TestClient):
    assert client.get("/api/v1/datasets/bench_healthcare_hipaa").status_code == 401
    assert client.post(
        "/api/v1/datasets/upload",
        files={"file": ("data.csv", _valid_csv_bytes(), "text/csv")},
    ).status_code == 401
    assert client.post(
        "/api/v1/synthesis/start",
        json={"dataset_id": "bench_healthcare_hipaa"},
    ).status_code == 401
    assert client.get("/api/v1/synthesis/job-nonexistent/progress").status_code == 401
    assert client.get("/api/v1/synthesis/job-nonexistent/evaluation").status_code == 401
    assert client.get("/api/v1/synthesis/job-nonexistent/data").status_code == 401
    assert client.get("/api/v1/synthesis/job-nonexistent/export").status_code == 401
    assert client.get("/api/v1/synthesis/job-nonexistent/compliance-report").status_code == 401


def test_idor_isolation_between_users_and_benchmark_access(client: TestClient):
    token_a = _register_and_login(client, "usera@example.com", name="User A")
    token_b = _register_and_login(client, "userb@example.com", name="User B")

    # Both users can read built-in benchmark datasets
    bench_a = client.get("/api/v1/datasets/bench_healthcare_hipaa", headers=_auth_header(token_a))
    bench_b = client.get("/api/v1/datasets/bench_healthcare_hipaa", headers=_auth_header(token_b))
    assert bench_a.status_code == 200
    assert bench_b.status_code == 200

    # User A uploads a private dataset
    upload_res = client.post(
        "/api/v1/datasets/upload",
        headers=_auth_header(token_a),
        files={"file": ("private_a.csv", _valid_csv_bytes(25), "text/csv")},
    )
    assert upload_res.status_code == 200, upload_res.text
    ds_id = upload_res.json()["dataset_id"]
    assert not ds_id.startswith("bench_")

    # User A can list and preview it
    list_a = client.get("/api/v1/datasets", headers=_auth_header(token_a)).json()["datasets"]
    assert any(d["id"] == ds_id for d in list_a)
    assert client.get(f"/api/v1/datasets/{ds_id}", headers=_auth_header(token_a)).status_code == 200

    # User B CANNOT list, preview, or train on User A's dataset
    list_b = client.get("/api/v1/datasets", headers=_auth_header(token_b)).json()["datasets"]
    assert not any(d["id"] == ds_id for d in list_b)
    assert client.get(f"/api/v1/datasets/{ds_id}", headers=_auth_header(token_b)).status_code == 403
    assert client.post(
        "/api/v1/synthesis/start",
        headers=_auth_header(token_b),
        json={"dataset_id": ds_id, "epochs": 5, "batch_size": 16},
    ).status_code == 403

    # User A starts synthesis on their dataset
    start_res = client.post(
        "/api/v1/synthesis/start",
        headers=_auth_header(token_a),
        json={"dataset_id": ds_id, "epochs": 5, "batch_size": 16, "synthetic_sample_count": 20},
    )
    assert start_res.status_code == 202
    job_id = start_res.json()["job_id"]

    # User B CANNOT access User A's synthesis job artifacts
    for suffix in ["progress", "evaluation", "data", "export?format=csv", "compliance-report"]:
        res_b = client.get(f"/api/v1/synthesis/{job_id}/{suffix}", headers=_auth_header(token_b))
        assert res_b.status_code == 403, f"Expected 403 for User B on /{suffix}, got {res_b.status_code}"

    # Missing resource returns 404
    assert client.get("/api/v1/datasets/ds_missing99", headers=_auth_header(token_a)).status_code == 404
    assert client.get("/api/v1/synthesis/job-missing99/progress", headers=_auth_header(token_a)).status_code == 404


def test_upload_validation_and_schema_bounds(client: TestClient, monkeypatch):
    token = _register_and_login(client, "validator@example.com")

    # Non-CSV extension
    r1 = client.post(
        "/api/v1/datasets/upload",
        headers=_auth_header(token),
        files={"file": ("bad.txt", _valid_csv_bytes(25), "text/plain")},
    )
    assert r1.status_code == 400

    # Invalid UTF-8 bytes
    r2 = client.post(
        "/api/v1/datasets/upload",
        headers=_auth_header(token),
        files={"file": ("bad_utf8.csv", b"\xff\xfe\x00\x01invalid", "text/csv")},
    )
    assert r2.status_code == 400

    # Duplicate column names
    dup_csv = "age,age\n" + "\n".join(f"{20+i},{30+i}" for i in range(25))
    r3 = client.post(
        "/api/v1/datasets/upload",
        headers=_auth_header(token),
        files={"file": ("dup.csv", dup_csv.encode("utf-8"), "text/csv")},
    )
    assert r3.status_code == 400

    # Empty column name
    empty_col_csv = "age,,score\n" + "\n".join(f"{20+i},x,{i}" for i in range(25))
    r4 = client.post(
        "/api/v1/datasets/upload",
        headers=_auth_header(token),
        files={"file": ("emptycol.csv", empty_col_csv.encode("utf-8"), "text/csv")},
    )
    assert r4.status_code == 400

    # Too few rows (< 20)
    r5 = client.post(
        "/api/v1/datasets/upload",
        headers=_auth_header(token),
        files={"file": ("small.csv", _valid_csv_bytes(10), "text/csv")},
    )
    assert r5.status_code == 400

    # Only PII columns (feature_dimensions == 0)
    pii_only = "email,ssn\n" + "\n".join(f"u{i}@example.com,123-45-{1000+i}" for i in range(25))
    r6 = client.post(
        "/api/v1/datasets/upload",
        headers=_auth_header(token),
        files={"file": ("piionly.csv", pii_only.encode("utf-8"), "text/csv")},
    )
    assert r6.status_code == 400

    # Oversized upload
    monkeypatch.setattr(settings, "MAX_UPLOAD_BYTES", 256)
    r7 = client.post(
        "/api/v1/datasets/upload",
        headers=_auth_header(token),
        files={"file": ("big.csv", _valid_csv_bytes(40), "text/csv")},
    )
    assert r7.status_code == 413

    # SynthesisRequest schema bounds: delta and noise_mechanism
    bad_delta = client.post(
        "/api/v1/synthesis/start",
        headers=_auth_header(token),
        json={"dataset_id": "bench_healthcare_hipaa", "delta": 1.5, "epochs": 5},
    )
    assert bad_delta.status_code == 422

    bad_mech = client.post(
        "/api/v1/synthesis/start",
        headers=_auth_header(token),
        json={"dataset_id": "bench_healthcare_hipaa", "noise_mechanism": "uniform", "epochs": 5},
    )
    assert bad_mech.status_code == 422


def test_async_synthesis_flow_nan_imputation_and_honest_dp(client: TestClient):
    token = _register_and_login(client, "synth@example.com")

    # Upload CSV containing NaN and Inf values
    up_res = client.post(
        "/api/v1/datasets/upload",
        headers=_auth_header(token),
        files={"file": ("dirty.csv", _valid_csv_bytes(30, include_nan_inf=True), "text/csv")},
    )
    assert up_res.status_code == 200, up_res.text
    ds_id = up_res.json()["dataset_id"]

    # Trigger async synthesis (202 queued)
    start_res = client.post(
        "/api/v1/synthesis/start",
        headers=_auth_header(token),
        json={
            "dataset_id": ds_id,
            "epsilon": 0.1,
            "delta": 1e-5,
            "epochs": 6,
            "batch_size": 16,
            "noise_mechanism": "laplace",
            "synthetic_sample_count": 25,
        },
    )
    assert start_res.status_code == 202
    start_body = start_res.json()
    assert start_body["status"] == "queued"
    job_id = start_body["job_id"]

    # TestClient executes BackgroundTasks before returning; verify progress & honest epsilon
    prog_res = client.get(f"/api/v1/synthesis/{job_id}/progress", headers=_auth_header(token))
    assert prog_res.status_code == 200
    prog_body = prog_res.json()
    assert prog_body["dataset_id"] == ds_id
    assert prog_body["status"]["status"] == "completed"
    assert len(prog_body["history"]) == 6
    # Verify honest epsilon_spent is NOT masked by min(target_epsilon, ...)
    assert prog_body["history"][-1]["epsilon_spent"] > 0.1

    # Evaluation
    eval_res = client.get(f"/api/v1/synthesis/{job_id}/evaluation", headers=_auth_header(token))
    assert eval_res.status_code == 200
    eval_body = eval_res.json()
    assert "compliance_status" in eval_body
    assert "gdpr_article_25" in eval_body["compliance_status"]

    # Data comparison uses explicit job -> dataset_id
    data_res = client.get(f"/api/v1/synthesis/{job_id}/data", headers=_auth_header(token))
    assert data_res.status_code == 200
    data_body = data_res.json()
    assert data_body["dataset_id"] == ds_id
    assert data_body["total_records"] == 25

    # Exports (CSV, JSON, SQL)
    for fmt in ("csv", "json", "sql"):
        exp_res = client.get(f"/api/v1/synthesis/{job_id}/export?format={fmt}", headers=_auth_header(token))
        assert exp_res.status_code == 200
        assert len(exp_res.text) > 0

    # Compliance report uses dynamic UTC timestamp
    comp_res = client.get(f"/api/v1/synthesis/{job_id}/compliance-report", headers=_auth_header(token))
    assert comp_res.status_code == 200
    comp_body = comp_res.json()
    assert comp_body["evaluation_timestamp"] != "2026-10-18T20:00:00Z"
    assert comp_body["evaluation_timestamp"].endswith("Z")
    datetime.fromisoformat(comp_body["evaluation_timestamp"].replace("Z", "+00:00"))


def test_dp_wgan_critic_weight_clipping():
    rng = np.random.default_rng(7)
    data = rng.uniform(-1.0, 1.0, size=(32, 4)).astype(np.float32)
    gan = TabularDPWGAN(input_dim=4, latent_dim=8, hidden_dim=16, lr=0.02, clip_value=0.05)
    gan.train_epoch(data, batch_size=16)

    for param in gan.discriminator.params:
        assert np.all(param <= 0.05 + 1e-6)
        assert np.all(param >= -0.05 - 1e-6)
