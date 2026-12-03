"""
SynthEthic API Request & Response Schemas
"""
import re
from typing import Optional, Literal
from pydantic import BaseModel, Field, field_validator

EMAIL_REGEX = re.compile(r"^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$")


class UserRegisterRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=254)
    password: str = Field(..., min_length=6, max_length=128)
    name: str = Field(..., min_length=1, max_length=100)
    organization: str = Field("Enterprise AI Lab", max_length=120)
    role: str = Field("AI Research Engineer", max_length=80)

    @field_validator("email")
    @classmethod
    def validate_email(cls, v: str) -> str:
        cleaned = v.strip().lower()
        if not EMAIL_REGEX.match(cleaned):
            raise ValueError("Invalid email address format")
        return cleaned

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Name cannot be blank")
        return cleaned


class UserLoginRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=254)
    password: str = Field(..., min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: str) -> str:
        return v.strip().lower()


class UserResponse(BaseModel):
    id: str
    email: str
    name: str
    role: str
    organization: str


class AuthResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserResponse


class SynthesisRequest(BaseModel):
    dataset_id: str = Field(
        ...,
        min_length=1,
        description="ID of dataset (e.g. bench_healthcare_hipaa or uploaded id)",
    )
    epsilon: float = Field(1.0, ge=0.01, le=10.0, description="Differential privacy budget epsilon")
    delta: float = Field(1e-5, gt=0.0, lt=1.0, description="Differential privacy failure probability delta")
    epochs: int = Field(30, ge=5, le=200, description="GAN training epochs")
    batch_size: int = Field(64, ge=16, le=512, description="Batch size")
    latent_dim: int = Field(32, ge=8, le=128, description="Generator latent noise dimension")
    learning_rate: float = Field(0.002, ge=0.0001, le=0.05, description="Adam learning rate")
    noise_mechanism: Literal["gaussian", "laplace"] = Field(
        "gaussian", description="Differential privacy noise mechanism: gaussian or laplace"
    )
    synthetic_sample_count: Optional[int] = Field(
        None, ge=10, le=50000, description="Number of synthetic rows to generate"
    )


class SynthesisStartResponse(BaseModel):
    job_id: str
    dataset_id: str
    status: str
    epochs: int
    message: str
