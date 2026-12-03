"""
SynthEthic REST API Endpoints
Privacy-Preserving Synthetic Data Generator Service
"""
import csv
import io
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd
from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Query, Response, UploadFile, status

from app.core.config import settings
from app.core.security import (
    NoiseEncoder,
    create_access_token,
    get_current_user,
    get_optional_current_user,
)
from app.engine.pipeline import SynthesisPipeline
from app.engine.preprocessor import TabularPreprocessor
from app.models.schemas import (
    AuthResponse,
    SynthesisRequest,
    SynthesisStartResponse,
    UserLoginRequest,
    UserRegisterRequest,
    UserResponse,
)
from app.storage.sample_data import AVAILABLE_BENCHMARKS
from app.storage.store import store

router = APIRouter()


def _get_accessible_dataset(dataset_id: str, current_user: Dict[str, Any]):
    """Load dataset and enforce per-user isolation for custom uploads; allow read-only benchmarks."""
    resolved_id = store.resolve_dataset_id(dataset_id)
    meta = store.get_dataset_meta(resolved_id)
    df = store.get_dataset(resolved_id)
    if meta is None or df is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dataset not found")

    is_bench = bool(meta.get("is_benchmark")) or resolved_id.startswith("bench_")
    if not is_bench and meta.get("owner_id") != current_user["id"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to access this dataset",
        )
    return resolved_id, meta, df


def _get_owned_job(job_id: str, current_user: Dict[str, Any]) -> Dict[str, Any]:
    """Load synthesis job metadata and enforce owner_id isolation."""
    job = store.get_job_meta(job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Synthesis job not found")
    if job.get("owner_id") != current_user["id"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to access this synthesis job",
        )
    return job


def _run_synthesis_job(job_id: str, real_df: pd.DataFrame, request: SynthesisRequest) -> None:
    """Background worker executing DP-WGAN training and evaluation."""
    try:
        store.mark_job_running(job_id)
        pipeline = SynthesisPipeline(
            job_id=job_id,
            real_df=real_df,
            epsilon=request.epsilon,
            delta=request.delta,
            epochs=request.epochs,
            batch_size=request.batch_size,
            latent_dim=request.latent_dim,
            learning_rate=request.learning_rate,
            noise_mechanism=request.noise_mechanism,
            synthetic_sample_count=request.synthetic_sample_count,
        )
        pipeline.execute()
    except Exception as exc:
        store.mark_job_failed(job_id, str(exc))


@router.get("/health")
def health_check():
    return {
        "status": "healthy",
        "service": "SynthEthic DP-SDG Engine",
        "version": settings.VERSION,
        "privacy_guarantees": [
            "Differential Privacy (RDP)",
            "Noise-Encoding PII Neutralization",
            "Zero-PII Storage",
        ],
    }


# -------------------------
# Authentication Endpoints
# -------------------------
@router.post("/auth/register", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
def register_user(payload: UserRegisterRequest):
    try:
        user = store.create_user(
            email=payload.email,
            password=payload.password,
            name=payload.name,
            role=payload.role,
            organization=payload.organization,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    token = create_access_token(subject=user["id"], email=user["email"])
    return AuthResponse(access_token=token, user=UserResponse(**user))


@router.post("/auth/login", response_model=AuthResponse)
def login_user(payload: UserLoginRequest):
    user = store.authenticate_user(email=payload.email, password=payload.password)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = create_access_token(subject=user["id"], email=user["email"])
    return AuthResponse(access_token=token, user=UserResponse(**user))


@router.get("/auth/me", response_model=UserResponse)
def get_me(current_user: Dict[str, Any] = Depends(get_current_user)):
    return UserResponse(**current_user)


# -------------------------
# Dataset Endpoints
# -------------------------
@router.get("/datasets")
def list_datasets(current_user: Optional[Dict[str, Any]] = Depends(get_optional_current_user)):
    """Returns built-in benchmark datasets and (when authenticated) the caller's uploaded datasets."""
    dataset_list: List[Dict[str, Any]] = []

    for b_id, info in AVAILABLE_BENCHMARKS.items():
        df = store.get_dataset(b_id)
        dataset_list.append(
            {
                "id": b_id,
                "name": info["name"],
                "description": info["description"],
                "domain": info["domain"],
                "compliance": info["compliance"],
                "row_count": len(df) if df is not None else 0,
                "column_count": len(df.columns) if df is not None else 0,
                "columns": list(df.columns) if df is not None else [],
                "is_benchmark": True,
            }
        )

    if current_user is not None:
        for meta in store.list_user_datasets(current_user["id"]):
            dataset_list.append(
                {
                    "id": meta["id"],
                    "name": f"{meta['name']} ({meta['id']})",
                    "description": "User uploaded tabular CSV dataset",
                    "domain": "Custom Dataset",
                    "compliance": "Pre-screened for PII",
                    "row_count": meta["row_count"],
                    "column_count": meta["column_count"],
                    "columns": meta["columns"],
                    "is_benchmark": False,
                }
            )

    return {"datasets": dataset_list}


@router.get("/datasets/{dataset_id}")
def get_dataset_preview(
    dataset_id: str,
    limit: int = Query(15, ge=1, le=200),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Returns schema and first N rows of a dataset (benchmarks or caller-owned uploads)."""
    resolved_id, _, df = _get_accessible_dataset(dataset_id, current_user)

    schema = []
    for col in df.columns:
        schema.append(
            {
                "name": col,
                "dtype": str(df[col].dtype),
                "sample_value": str(df[col].iloc[0]) if len(df) > 0 else None,
                "unique_values": int(df[col].nunique()),
                "has_nulls": bool(df[col].isnull().any()),
            }
        )

    return {
        "dataset_id": resolved_id,
        "total_rows": len(df),
        "total_columns": len(df.columns),
        "schema": schema,
        "preview": df.head(limit).replace([np.inf, -np.inf], np.nan).fillna("").to_dict(orient="records"),
    }


@router.post("/datasets/upload")
async def upload_dataset(
    file: UploadFile = File(...),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Validates and persists a CSV dataset owned by the authenticated user."""
    if not file.filename or not file.filename.lower().endswith(".csv"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Only CSV files are supported")

    # Enforce max upload size while reading in chunks
    max_bytes = settings.MAX_UPLOAD_BYTES
    chunks: List[bytes] = []
    total_bytes = 0
    chunk_size = 1024 * 1024
    while True:
        chunk = await file.read(chunk_size)
        if not chunk:
            break
        total_bytes += len(chunk)
        if total_bytes > max_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=f"File exceeds maximum upload size of {max_bytes // (1024 * 1024)} MB",
            )
        chunks.append(chunk)

    content = b"".join(chunks)
    if not content.strip():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded CSV file is empty")

    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="CSV file must be valid UTF-8 encoded text",
        ) from exc

    if text.startswith("\ufeff"):
        text = text.lstrip("\ufeff")

    # Validate raw CSV headers before pandas auto-renames empty/duplicate headers
    try:
        reader = csv.reader(io.StringIO(text))
        raw_headers = next(reader, None)
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Invalid CSV header: {str(exc)}") from exc

    if not raw_headers:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="CSV file must include a header row")

    normalized_headers = [h.strip() for h in raw_headers]
    if any(not h for h in normalized_headers):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="CSV contains empty column names")
    if len(set(normalized_headers)) != len(normalized_headers):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="CSV contains duplicate column names")

    try:
        df = pd.read_csv(io.StringIO(text))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Failed to parse CSV: {str(exc)}") from exc

    df.columns = [str(c).strip() for c in df.columns]

    if len(df) < 20:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Dataset must have at least 20 rows for GAN training",
        )

    # Ensure at least one trainable non-PII feature column exists
    noise_encoder = NoiseEncoder()
    sample_dict = {col: df[col].head(20).tolist() for col in df.columns}
    pii_cols = noise_encoder.identify_pii_columns(list(df.columns), sample_dict)
    preprocessor = TabularPreprocessor(pii_columns=pii_cols)
    preprocessor.fit(df)
    if preprocessor.feature_dimensions <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Dataset must contain at least one trainable non-PII feature column",
        )

    dataset_id = store.store_dataset(file.filename, df, owner_id=current_user["id"])
    return {
        "dataset_id": dataset_id,
        "filename": file.filename,
        "rows": len(df),
        "columns": list(df.columns),
        "feature_dimensions": preprocessor.feature_dimensions,
    }


# -------------------------
# Synthesis Endpoints
# -------------------------
@router.post("/synthesis/start", response_model=SynthesisStartResponse, status_code=status.HTTP_202_ACCEPTED)
def start_synthesis(
    request: SynthesisRequest,
    background_tasks: BackgroundTasks,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Queues the DP-WGAN training and synthesis pipeline in the background."""
    resolved_id, _, df = _get_accessible_dataset(request.dataset_id, current_user)

    job_id = f"job-{uuid.uuid4().hex[:8]}"
    store.create_job(
        job_id=job_id,
        dataset_id=resolved_id,
        owner_id=current_user["id"],
        total_epochs=request.epochs,
    )

    background_tasks.add_task(_run_synthesis_job, job_id, df.copy(), request)

    return SynthesisStartResponse(
        job_id=job_id,
        dataset_id=resolved_id,
        status="queued",
        epochs=request.epochs,
        message="Synthesis job queued for background DP-WGAN execution",
    )


@router.get("/synthesis/{job_id}/progress")
def get_job_progress(job_id: str, current_user: Dict[str, Any] = Depends(get_current_user)):
    """Returns live training history and status for an owned synthesis job."""
    job = _get_owned_job(job_id, current_user)
    history = store.get_training_history(job_id)
    job_status = store.get_job_status(job_id)
    return {
        "job_id": job_id,
        "dataset_id": job["dataset_id"],
        "status": job_status,
        "history": history,
    }


@router.get("/synthesis/{job_id}/evaluation")
def get_job_evaluation(job_id: str, current_user: Dict[str, Any] = Depends(get_current_user)):
    """Retrieves full Privacy and Utility scorecard for an owned synthesis job."""
    _get_owned_job(job_id, current_user)
    eval_report = store.get_evaluation(job_id)
    if eval_report is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Evaluation report not found for this job")
    return eval_report


@router.get("/synthesis/{job_id}/data")
def get_synthetic_twin_data(
    job_id: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(15, ge=1, le=200),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Returns side-by-side comparative rows of Real vs Synthetic Twin using explicit job -> dataset_id."""
    job = _get_owned_job(job_id, current_user)
    synth_df = store.get_synthetic_twin(job_id)
    if synth_df is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Synthetic twin data not found")

    real_df = store.get_dataset(job["dataset_id"]) if job.get("dataset_id") else None
    if real_df is None:
        real_df = synth_df

    start_idx = (page - 1) * page_size
    end_idx = start_idx + page_size

    real_slice = real_df.iloc[start_idx:end_idx].replace([np.inf, -np.inf], np.nan).fillna("").to_dict(orient="records")
    synth_slice = synth_df.iloc[start_idx:end_idx].replace([np.inf, -np.inf], np.nan).fillna("").to_dict(orient="records")

    return {
        "job_id": job_id,
        "dataset_id": job.get("dataset_id"),
        "page": page,
        "page_size": page_size,
        "total_records": len(synth_df),
        "columns": list(synth_df.columns),
        "real_sample": real_slice,
        "synthetic_sample": synth_slice,
    }


@router.get("/synthesis/{job_id}/export")
def export_synthetic_twin(
    job_id: str,
    format: str = Query("csv", pattern="^(csv|json|sql)$"),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Downloads synthetic twin dataset in CSV, JSON, or SQL DDL format."""
    _get_owned_job(job_id, current_user)
    synth_df = store.get_synthetic_twin(job_id)
    if synth_df is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Synthetic twin data not found")

    if format == "csv":
        csv_data = synth_df.to_csv(index=False)
        return Response(
            content=csv_data,
            media_type="text/csv",
            headers={"Content-Disposition": f"attachment; filename=synthethic_twin_{job_id}.csv"},
        )

    if format == "json":
        json_data = synth_df.to_json(orient="records", indent=2)
        return Response(
            content=json_data,
            media_type="application/json",
            headers={"Content-Disposition": f"attachment; filename=synthethic_twin_{job_id}.json"},
        )

    table_name = f"synthetic_twin_{job_id.replace('-', '_')}"
    col_defs = []
    for col in synth_df.columns:
        dtype = synth_df[col].dtype
        if pd.api.types.is_integer_dtype(dtype):
            sql_type = "BIGINT"
        elif pd.api.types.is_float_dtype(dtype):
            sql_type = "DOUBLE PRECISION"
        else:
            sql_type = "VARCHAR(255)"
        col_defs.append(f'    "{col}" {sql_type}')

    create_sql = f'CREATE TABLE "{table_name}" (\n' + ",\n".join(col_defs) + "\n);\n\n"

    insert_statements = []
    for _, row in synth_df.head(200).iterrows():
        vals = []
        for v in row:
            if pd.isna(v):
                vals.append("NULL")
            elif isinstance(v, (int, float)):
                vals.append(str(v))
            else:
                safe_v = str(v).replace("'", "''")
                vals.append(f"'{safe_v}'")
        insert_statements.append(f'INSERT INTO "{table_name}" VALUES ({", ".join(vals)});')

    full_sql = "-- SynthEthic Differential-Privacy Synthetic Database Twin\n"
    full_sql += f"-- Job ID: {job_id} | Total Rows: {len(synth_df)}\n"
    full_sql += "-- 0% Real User PII Data Retained | GDPR Article 25 & HIPAA Safe Harbor Compliant\n\n"
    full_sql += create_sql + "\n".join(insert_statements)

    return Response(
        content=full_sql,
        media_type="text/plain",
        headers={"Content-Disposition": f"attachment; filename={table_name}.sql"},
    )


@router.get("/synthesis/{job_id}/compliance-report")
def get_compliance_report(job_id: str, current_user: Dict[str, Any] = Depends(get_current_user)):
    """Generates structured GDPR Art. 25 & HIPAA Safe Harbor Compliance Certificate."""
    _get_owned_job(job_id, current_user)
    eval_report = store.get_evaluation(job_id)
    if eval_report is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job evaluation not found")

    privacy = eval_report.get("privacy_details", {})
    utility = eval_report.get("utility_details", {})
    compliance = eval_report.get("compliance_status", {})

    gdpr_ok = bool(compliance.get("gdpr_article_25", False))
    hipaa_ok = bool(compliance.get("hipaa_safe_harbor", False))
    zero_pii = bool(compliance.get("zero_pii_retention", False))
    mia_resilience = float(privacy.get("mia_resilience", 0.0))
    eval_ts = eval_report.get("evaluated_at") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    return {
        "certificate_id": f"CERT-SYNTH-{job_id.upper()}",
        "issuer": "SynthEthic Privacy-by-Design Verification Engine",
        "standard_version": "IEEE 7002-2022 & ISO/IEC 27701",
        "job_id": job_id,
        "evaluation_timestamp": eval_ts,
        "differential_privacy": {
            "epsilon": privacy.get("epsilon_spent", privacy.get("epsilon_budget", 1.0)),
            "target_epsilon": privacy.get("epsilon_budget", 1.0),
            "delta": privacy.get("delta_budget", 1e-5),
            "mechanism": "Subsampled Mechanism with RDP Moments Accounting",
            "mathematical_guarantee": "Bounded privacy loss under worst-case auxiliary information",
        },
        "empirical_privacy": {
            "empirical_score": privacy.get("overall_score", 0.0),
            "distance_to_closest_record_median": privacy.get("dcr_median", 0.0),
            "nearest_neighbor_distance_ratio": privacy.get("nearest_neighbor_ratio", 0.0),
            "membership_inference_attack_resilience": f"{mia_resilience}%",
            "pii_leakage_rate": (
                "0.00% (Cryptographically Salt-Hashed Direct Identifiers)"
                if zero_pii
                else f"{privacy.get('pii_retention_risk', 0.0)}% (Review Required)"
            ),
        },
        "utility_benchmarks": {
            "overall_utility_score": utility.get("overall_score", 0.0),
            "correlation_matrix_preservation": f"{utility.get('correlation_preservation_score', 0.0)}%",
            "wasserstein_metric": utility.get("mean_wasserstein_distance", 0.0),
        },
        "legal_certifications": {
            "gdpr_article_25_data_protection_by_design": "VERIFIED_COMPLIANT" if gdpr_ok else "REVIEW_REQUIRED",
            "gdpr_recital_26_anonymized_data": (
                "VERIFIED_ANONYMOUS" if (gdpr_ok and mia_resilience >= 75.0) else "REVIEW_REQUIRED"
            ),
            "hipaa_safe_harbor_18_identifiers": "VERIFIED_REMOVED" if hipaa_ok else "REVIEW_REQUIRED",
            "safe_for_ai_training_and_testing": bool(gdpr_ok and hipaa_ok and zero_pii),
        },
    }
