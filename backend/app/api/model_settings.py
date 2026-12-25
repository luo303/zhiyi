from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.clients.llm import ChatConfigurationError, validate_chat_base_url
from app.core.config import get_settings
from app.core.deps import CurrentUser
from app.core.security import encrypt_secret
from app.db.connection import connect

router = APIRouter(prefix="/api/v1/model-settings", tags=["model-settings"])


class ModelSettingsUpdate(BaseModel):
    base_url: str = Field(min_length=1, max_length=500)
    model: str = Field(min_length=1, max_length=200)
    api_key: str | None = Field(default=None, max_length=500)


def _view(row: dict) -> dict:
    return {
        "configured": True,
        "base_url": row["base_url"],
        "model": row["model"],
        "has_api_key": True,
        "updated_at": row["updated_at"],
    }


@router.get("")
def get_model_settings(user: CurrentUser) -> dict:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT base_url, model, updated_at FROM chat_model_settings
            WHERE user_id = %s
            """,
            (user["id"],),
        ).fetchone()
    if row is None:
        return {"configured": False, "base_url": None, "model": None, "has_api_key": False}
    return _view(row)


@router.put("")
def save_model_settings(body: ModelSettingsUpdate, user: CurrentUser) -> dict:
    try:
        base_url = validate_chat_base_url(body.base_url)
    except ChatConfigurationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    model = body.model.strip()
    if not model:
        raise HTTPException(status_code=422, detail="模型名称不能为空")
    api_key = (body.api_key or "").strip() or None
    with connect() as conn:
        existing = conn.execute(
            "SELECT api_key_ciphertext FROM chat_model_settings WHERE user_id = %s",
            (user["id"],),
        ).fetchone()
        if api_key is None and existing is None:
            raise HTTPException(status_code=422, detail="首次配置需要填写 API Key")
        ciphertext = (
            encrypt_secret(api_key, get_settings())
            if api_key is not None
            else existing["api_key_ciphertext"]
        )
        row = conn.execute(
            """
            INSERT INTO chat_model_settings (user_id, base_url, model, api_key_ciphertext, updated_at)
            VALUES (%s, %s, %s, %s, now())
            ON CONFLICT (user_id) DO UPDATE SET
                base_url = EXCLUDED.base_url,
                model = EXCLUDED.model,
                api_key_ciphertext = EXCLUDED.api_key_ciphertext,
                updated_at = now()
            RETURNING base_url, model, updated_at
            """,
            (user["id"], base_url, model, ciphertext),
        ).fetchone()
    return _view(row)


@router.delete("", status_code=204)
def delete_model_settings(user: CurrentUser) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM chat_model_settings WHERE user_id = %s", (user["id"],))
