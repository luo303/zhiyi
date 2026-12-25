import psycopg
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, EmailStr, Field

from app.core.config import get_settings
from app.core.deps import CurrentUser
from app.core.security import create_access_token, hash_password, verify_password
from app.db.connection import connect

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


class Credentials(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


def _session_response(user: dict, token: str) -> dict:
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {"id": user["id"], "email": user["email"]},
    }


@router.post("/register", status_code=201)
def register(body: Credentials) -> dict:
    email = str(body.email).strip().lower()
    try:
        with connect() as conn:
            user = conn.execute(
                """
                INSERT INTO users (email, password_hash) VALUES (%s, %s)
                RETURNING id, email
                """,
                (email, hash_password(body.password)),
            ).fetchone()
    except psycopg.errors.UniqueViolation:
        raise HTTPException(status_code=409, detail="该邮箱已注册") from None
    token = create_access_token(user["id"], get_settings())
    return _session_response(user, token)


@router.post("/login")
def login(body: Credentials) -> dict:
    email = str(body.email).strip().lower()
    with connect() as conn:
        user = conn.execute(
            "SELECT id, email, password_hash FROM users WHERE email = %s", (email,)
        ).fetchone()
    if user is None or not verify_password(body.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="邮箱或密码错误")
    token = create_access_token(user["id"], get_settings())
    return _session_response(user, token)


@router.get("/me")
def me(user: CurrentUser) -> dict:
    return {"id": user["id"], "email": user["email"]}
