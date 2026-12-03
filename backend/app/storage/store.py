"""
SynthEthic Storage and Job State Manager
Persists users, dataset metadata, synthesis jobs, evaluation reports, and CSV artifacts
to Settings.DATA_DIR (SQLite + local CSV storage).
"""
import json
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

from app.core.config import settings
from app.core.security import hash_password, verify_password
from app.storage.sample_data import AVAILABLE_BENCHMARKS, BENCHMARK_ALIASES


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class StorageManager:
    def __init__(self, data_dir: Optional[str] = None):
        self._lock = threading.RLock()
        self.datasets: Dict[str, pd.DataFrame] = {}
        self.synthetic_twins: Dict[str, pd.DataFrame] = {}
        self.evaluation_reports: Dict[str, Dict[str, Any]] = {}
        self.training_histories: Dict[str, list] = {}
        self.active_jobs: Dict[str, Dict[str, Any]] = {}
        self.data_dir = Path(data_dir or settings.DATA_DIR)
        self.db_path = self.data_dir / "synthethic.db"
        self.configure(str(self.data_dir))

    def configure(self, data_dir: str) -> None:
        """Initialize or re-point persistence directories and SQLite database."""
        with self._lock:
            self.data_dir = Path(data_dir)
            self.uploads_dir = self.data_dir / "uploads"
            self.outputs_dir = self.data_dir / "outputs"
            self.benchmarks_dir = self.data_dir / "benchmarks"
            self.data_dir.mkdir(parents=True, exist_ok=True)
            self.uploads_dir.mkdir(parents=True, exist_ok=True)
            self.outputs_dir.mkdir(parents=True, exist_ok=True)
            self.benchmarks_dir.mkdir(parents=True, exist_ok=True)
            self.db_path = self.data_dir / "synthethic.db"

            self.datasets = {}
            self.synthetic_twins = {}
            self.evaluation_reports = {}
            self.training_histories = {}
            self.active_jobs = {}

            self._init_db()
            self._seed_demo_user()
            self._initialize_benchmarks()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    email TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    name TEXT NOT NULL,
                    role TEXT NOT NULL,
                    organization TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS datasets (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    owner_id TEXT,
                    is_benchmark INTEGER NOT NULL DEFAULT 0,
                    file_path TEXT NOT NULL,
                    row_count INTEGER NOT NULL,
                    column_count INTEGER NOT NULL,
                    columns_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    dataset_id TEXT,
                    owner_id TEXT,
                    status TEXT NOT NULL,
                    current_epoch INTEGER NOT NULL DEFAULT 0,
                    total_epochs INTEGER NOT NULL DEFAULT 0,
                    latest_metrics_json TEXT,
                    history_json TEXT NOT NULL DEFAULT '[]',
                    evaluation_json TEXT,
                    summary_json TEXT,
                    error_message TEXT,
                    synth_csv_path TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )

    def _seed_demo_user(self) -> None:
        demo_email = "analyst@synthethic.io"
        with self._connect() as conn:
            row = conn.execute("SELECT id FROM users WHERE email = ?", (demo_email,)).fetchone()
            if row is None:
                conn.execute(
                    """
                    INSERT INTO users (id, email, password_hash, name, role, organization, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "usr_demo_analyst",
                        demo_email,
                        hash_password("SynthDemo123!"),
                        "Dr. Elena Vance",
                        "Lead Privacy Analyst",
                        "SynthEthic Labs",
                        _utc_now_iso(),
                    ),
                )

    def _initialize_benchmarks(self) -> None:
        now = _utc_now_iso()
        with self._connect() as conn:
            for benchmark_id, info in AVAILABLE_BENCHMARKS.items():
                csv_path = self.benchmarks_dir / f"{benchmark_id}.csv"
                if csv_path.exists():
                    df = pd.read_csv(csv_path)
                else:
                    df = info["generator"](n_rows=500)
                    df.to_csv(csv_path, index=False)

                self.datasets[benchmark_id] = df
                conn.execute(
                    """
                    INSERT OR REPLACE INTO datasets
                    (id, name, owner_id, is_benchmark, file_path, row_count, column_count, columns_json, created_at)
                    VALUES (?, ?, NULL, 1, ?, ?, ?, ?, ?)
                    """,
                    (
                        benchmark_id,
                        info["name"],
                        str(csv_path),
                        len(df),
                        len(df.columns),
                        json.dumps(list(df.columns)),
                        now,
                    ),
                )

    # -------------------------
    # User Management
    # -------------------------
    def create_user(
        self,
        email: str,
        password: str,
        name: str,
        role: str = "AI Research Engineer",
        organization: str = "Enterprise AI Lab",
    ) -> Dict[str, Any]:
        normalized_email = email.strip().lower()
        with self._lock:
            with self._connect() as conn:
                existing = conn.execute("SELECT id FROM users WHERE email = ?", (normalized_email,)).fetchone()
                if existing is not None:
                    raise ValueError("Email is already registered")
                user_id = f"usr_{uuid.uuid4().hex[:10]}"
                now = _utc_now_iso()
                conn.execute(
                    """
                    INSERT INTO users (id, email, password_hash, name, role, organization, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        user_id,
                        normalized_email,
                        hash_password(password),
                        name.strip(),
                        role.strip() or "AI Research Engineer",
                        organization.strip() or "Enterprise AI Lab",
                        now,
                    ),
                )
        return {
            "id": user_id,
            "email": normalized_email,
            "name": name.strip(),
            "role": role.strip() or "AI Research Engineer",
            "organization": organization.strip() or "Enterprise AI Lab",
        }

    def authenticate_user(self, email: str, password: str) -> Optional[Dict[str, Any]]:
        normalized_email = email.strip().lower()
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT id, email, password_hash, name, role, organization FROM users WHERE email = ?",
                    (normalized_email,),
                ).fetchone()
                if row is None:
                    return None
                if not verify_password(password, row["password_hash"]):
                    return None
                return {
                    "id": row["id"],
                    "email": row["email"],
                    "name": row["name"],
                    "role": row["role"],
                    "organization": row["organization"],
                }

    def get_user_by_id(self, user_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT id, email, name, role, organization FROM users WHERE id = ?",
                    (user_id,),
                ).fetchone()
                if row is None:
                    return None
                return {
                    "id": row["id"],
                    "email": row["email"],
                    "name": row["name"],
                    "role": row["role"],
                    "organization": row["organization"],
                }

    # -------------------------
    # Dataset Management
    # -------------------------
    def resolve_dataset_id(self, dataset_id: str) -> str:
        return BENCHMARK_ALIASES.get(dataset_id, dataset_id)

    def is_benchmark_dataset(self, dataset_id: str) -> bool:
        resolved = self.resolve_dataset_id(dataset_id)
        if resolved in AVAILABLE_BENCHMARKS:
            return True
        meta = self.get_dataset_meta(resolved)
        if meta is not None and meta.get("is_benchmark"):
            return True
        return resolved.startswith("bench_") and meta is not None

    def store_dataset(self, name: str, df: pd.DataFrame, owner_id: Optional[str] = None) -> str:
        dataset_id = f"ds_{uuid.uuid4().hex[:8]}"
        with self._lock:
            csv_path = self.uploads_dir / f"{dataset_id}.csv"
            df.to_csv(csv_path, index=False)
            self.datasets[dataset_id] = df.copy()
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO datasets
                    (id, name, owner_id, is_benchmark, file_path, row_count, column_count, columns_json, created_at)
                    VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?)
                    """,
                    (
                        dataset_id,
                        name,
                        owner_id,
                        str(csv_path),
                        len(df),
                        len(df.columns),
                        json.dumps(list(df.columns)),
                        _utc_now_iso(),
                    ),
                )
        return dataset_id

    def get_dataset_meta(self, dataset_id: str) -> Optional[Dict[str, Any]]:
        resolved = self.resolve_dataset_id(dataset_id)
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    """
                    SELECT id, name, owner_id, is_benchmark, file_path, row_count, column_count, columns_json, created_at
                    FROM datasets WHERE id = ?
                    """,
                    (resolved,),
                ).fetchone()
                if row is None:
                    return None
                return {
                    "id": row["id"],
                    "name": row["name"],
                    "owner_id": row["owner_id"],
                    "is_benchmark": bool(row["is_benchmark"]),
                    "file_path": row["file_path"],
                    "row_count": int(row["row_count"]),
                    "column_count": int(row["column_count"]),
                    "columns": json.loads(row["columns_json"]),
                    "created_at": row["created_at"],
                }

    def list_user_datasets(self, owner_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT id, name, owner_id, is_benchmark, file_path, row_count, column_count, columns_json, created_at
                    FROM datasets WHERE is_benchmark = 0 AND owner_id = ?
                    ORDER BY created_at DESC
                    """,
                    (owner_id,),
                ).fetchall()
                return [
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "owner_id": r["owner_id"],
                        "is_benchmark": False,
                        "row_count": int(r["row_count"]),
                        "column_count": int(r["column_count"]),
                        "columns": json.loads(r["columns_json"]),
                        "created_at": r["created_at"],
                    }
                    for r in rows
                ]

    def get_dataset(self, dataset_id: str) -> Optional[pd.DataFrame]:
        resolved = self.resolve_dataset_id(dataset_id)
        with self._lock:
            if resolved in self.datasets:
                return self.datasets[resolved]
            meta = self.get_dataset_meta(resolved)
            if meta and meta["file_path"] and os.path.exists(meta["file_path"]):
                df = pd.read_csv(meta["file_path"])
                self.datasets[resolved] = df
                return df
            return None

    # -------------------------
    # Synthesis Job Management
    # -------------------------
    def create_job(
        self,
        job_id: str,
        dataset_id: Optional[str],
        owner_id: Optional[str],
        total_epochs: int,
    ) -> Dict[str, Any]:
        resolved_ds = self.resolve_dataset_id(dataset_id) if dataset_id else None
        now = _utc_now_iso()
        with self._lock:
            self.training_histories[job_id] = []
            self.active_jobs[job_id] = {
                "status": "queued",
                "current_epoch": 0,
                "total_epochs": total_epochs,
                "latest_metrics": None,
                "dataset_id": resolved_ds,
                "owner_id": owner_id,
                "error": None,
            }
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO jobs
                    (id, dataset_id, owner_id, status, current_epoch, total_epochs,
                     latest_metrics_json, history_json, evaluation_json, summary_json,
                     error_message, synth_csv_path, created_at, updated_at)
                    VALUES (?, ?, ?, 'queued', 0, ?, NULL, '[]', NULL, NULL, NULL, NULL, ?, ?)
                    """,
                    (job_id, resolved_ds, owner_id, total_epochs, now, now),
                )
            return self.active_jobs[job_id]

    def mark_job_running(self, job_id: str) -> None:
        now = _utc_now_iso()
        with self._lock:
            if job_id in self.active_jobs:
                self.active_jobs[job_id]["status"] = "running"
            with self._connect() as conn:
                conn.execute(
                    "UPDATE jobs SET status = 'running', updated_at = ? WHERE id = ?",
                    (now, job_id),
                )

    def mark_job_completed(self, job_id: str, summary: Optional[Dict[str, Any]] = None) -> None:
        now = _utc_now_iso()
        with self._lock:
            if job_id in self.active_jobs:
                self.active_jobs[job_id]["status"] = "completed"
            with self._connect() as conn:
                conn.execute(
                    "UPDATE jobs SET status = 'completed', summary_json = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(summary) if summary is not None else None, now, job_id),
                )

    def mark_job_failed(self, job_id: str, error_message: str) -> None:
        now = _utc_now_iso()
        with self._lock:
            if job_id in self.active_jobs:
                self.active_jobs[job_id]["status"] = "failed"
                self.active_jobs[job_id]["error"] = error_message
            with self._connect() as conn:
                conn.execute(
                    "UPDATE jobs SET status = 'failed', error_message = ?, updated_at = ? WHERE id = ?",
                    (error_message, now, job_id),
                )

    def get_job_meta(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    """
                    SELECT id, dataset_id, owner_id, status, current_epoch, total_epochs,
                           latest_metrics_json, error_message, synth_csv_path, created_at, updated_at
                    FROM jobs WHERE id = ?
                    """,
                    (job_id,),
                ).fetchone()
                if row is None:
                    return None
                return {
                    "id": row["id"],
                    "dataset_id": row["dataset_id"],
                    "owner_id": row["owner_id"],
                    "status": row["status"],
                    "current_epoch": int(row["current_epoch"]),
                    "total_epochs": int(row["total_epochs"]),
                    "latest_metrics": json.loads(row["latest_metrics_json"]) if row["latest_metrics_json"] else None,
                    "error": row["error_message"],
                    "synth_csv_path": row["synth_csv_path"],
                    "created_at": row["created_at"],
                    "updated_at": row["updated_at"],
                }

    def store_synthetic_twin(self, job_id: str, df: pd.DataFrame) -> None:
        now = _utc_now_iso()
        with self._lock:
            csv_path = self.outputs_dir / f"{job_id}.csv"
            df.to_csv(csv_path, index=False)
            self.synthetic_twins[job_id] = df
            with self._connect() as conn:
                existing = conn.execute("SELECT id FROM jobs WHERE id = ?", (job_id,)).fetchone()
                if existing is None:
                    conn.execute(
                        """
                        INSERT INTO jobs
                        (id, dataset_id, owner_id, status, current_epoch, total_epochs,
                         history_json, synth_csv_path, created_at, updated_at)
                        VALUES (?, NULL, NULL, 'completed', 0, 0, '[]', ?, ?, ?)
                        """,
                        (job_id, str(csv_path), now, now),
                    )
                else:
                    conn.execute(
                        "UPDATE jobs SET synth_csv_path = ?, updated_at = ? WHERE id = ?",
                        (str(csv_path), now, job_id),
                    )

    def get_synthetic_twin(self, job_id: str) -> Optional[pd.DataFrame]:
        with self._lock:
            if job_id in self.synthetic_twins:
                return self.synthetic_twins[job_id]
            meta = self.get_job_meta(job_id)
            if meta and meta["synth_csv_path"] and os.path.exists(meta["synth_csv_path"]):
                df = pd.read_csv(meta["synth_csv_path"])
                self.synthetic_twins[job_id] = df
                return df
            return None

    def store_evaluation(self, job_id: str, eval_data: Dict[str, Any]) -> None:
        now = _utc_now_iso()
        with self._lock:
            self.evaluation_reports[job_id] = eval_data
            with self._connect() as conn:
                existing = conn.execute("SELECT id FROM jobs WHERE id = ?", (job_id,)).fetchone()
                if existing is None:
                    conn.execute(
                        """
                        INSERT INTO jobs
                        (id, dataset_id, owner_id, status, current_epoch, total_epochs,
                         history_json, evaluation_json, created_at, updated_at)
                        VALUES (?, NULL, NULL, 'completed', 0, 0, '[]', ?, ?, ?)
                        """,
                        (job_id, json.dumps(eval_data), now, now),
                    )
                else:
                    conn.execute(
                        "UPDATE jobs SET evaluation_json = ?, updated_at = ? WHERE id = ?",
                        (json.dumps(eval_data), now, job_id),
                    )

    def get_evaluation(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            if job_id in self.evaluation_reports:
                return self.evaluation_reports[job_id]
            with self._connect() as conn:
                row = conn.execute("SELECT evaluation_json FROM jobs WHERE id = ?", (job_id,)).fetchone()
                if row and row["evaluation_json"]:
                    report = json.loads(row["evaluation_json"])
                    self.evaluation_reports[job_id] = report
                    return report
            return None

    def update_job_progress(
        self,
        job_id: str,
        epoch: int,
        total_epochs: int,
        d_loss: float,
        g_loss: float,
        epsilon_spent: float,
    ) -> None:
        now = _utc_now_iso()
        with self._lock:
            if job_id not in self.training_histories:
                self.training_histories[job_id] = self.get_training_history(job_id)

            entry = {
                "epoch": epoch,
                "d_loss": round(d_loss, 4),
                "g_loss": round(g_loss, 4),
                "epsilon_spent": round(epsilon_spent, 4),
                "progress_percent": round((epoch / max(1, total_epochs)) * 100, 1),
            }
            self.training_histories[job_id].append(entry)

            status_val = "running" if epoch < total_epochs else "completed"
            prev = self.active_jobs.get(job_id, {})
            self.active_jobs[job_id] = {
                "status": status_val,
                "current_epoch": epoch,
                "total_epochs": total_epochs,
                "latest_metrics": entry,
                "dataset_id": prev.get("dataset_id"),
                "owner_id": prev.get("owner_id"),
                "error": None,
            }

            with self._connect() as conn:
                existing = conn.execute("SELECT id FROM jobs WHERE id = ?", (job_id,)).fetchone()
                if existing is None:
                    conn.execute(
                        """
                        INSERT INTO jobs
                        (id, dataset_id, owner_id, status, current_epoch, total_epochs,
                         latest_metrics_json, history_json, created_at, updated_at)
                        VALUES (?, NULL, NULL, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            job_id,
                            status_val,
                            epoch,
                            total_epochs,
                            json.dumps(entry),
                            json.dumps(self.training_histories[job_id]),
                            now,
                            now,
                        ),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE jobs
                        SET status = ?, current_epoch = ?, total_epochs = ?,
                            latest_metrics_json = ?, history_json = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            status_val,
                            epoch,
                            total_epochs,
                            json.dumps(entry),
                            json.dumps(self.training_histories[job_id]),
                            now,
                            job_id,
                        ),
                    )

    def get_training_history(self, job_id: str) -> list:
        with self._lock:
            if job_id in self.training_histories:
                return list(self.training_histories[job_id])
            with self._connect() as conn:
                row = conn.execute("SELECT history_json FROM jobs WHERE id = ?", (job_id,)).fetchone()
                if row and row["history_json"]:
                    history = json.loads(row["history_json"])
                    self.training_histories[job_id] = history
                    return list(history)
            return []

    def get_job_status(self, job_id: str) -> Dict[str, Any]:
        with self._lock:
            if job_id in self.active_jobs:
                return dict(self.active_jobs[job_id])
            meta = self.get_job_meta(job_id)
            if meta is None:
                return {"status": "not_found"}
            status_obj = {
                "status": meta["status"],
                "current_epoch": meta["current_epoch"],
                "total_epochs": meta["total_epochs"],
                "latest_metrics": meta["latest_metrics"],
                "dataset_id": meta["dataset_id"],
                "owner_id": meta["owner_id"],
                "error": meta["error"],
            }
            self.active_jobs[job_id] = status_obj
            return dict(status_obj)


store = StorageManager()
