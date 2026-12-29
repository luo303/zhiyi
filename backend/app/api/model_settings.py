import io
import secrets
from urllib.parse import urlsplit

from PIL import Image, ImageDraw, ImageFont
from app.clients import vision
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
            "SELECT base_url, api_key_ciphertext FROM chat_model_settings WHERE user_id = %s",
            (user["id"],),
        ).fetchone()
        if api_key is None and existing is None:
            raise HTTPException(status_code=422, detail="首次配置需要填写 API Key")
        if not api_key and urlsplit(base_url)[:2] != urlsplit(existing["base_url"])[:2]:
            raise HTTPException(422, "更换接口地址请重新填写 API Key")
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

class VisionUpdate(BaseModel):
    reuse_chat: bool = False
    default_mode: vision.Mode = "smart"
    base_url: str = Field(default="", max_length=500)
    model: str = Field(default="", max_length=200)
    api_key: str | None = Field(default=None, max_length=500)


def _vision_view(row):
    result = _view(row) if row else {"configured": False, "has_api_key": False, "base_url": None, "model": None}
    return dict(result, default_mode=row["default_mode"] if row else "basic",
                enabled=get_settings().vision_enabled)


@router.get("/vision")
def get_vision_settings(user: CurrentUser):
    with connect() as conn:
        return _vision_view(conn.execute(
            "SELECT * FROM vision_model_settings WHERE user_id=%s", (user["id"],)
        ).fetchone())


def _vision_config(conn, user_id, body):
    if not get_settings().vision_enabled:
        raise HTTPException(409, "平台已关闭视觉解析")
    if body.reuse_chat:
        config = conn.execute("SELECT * FROM chat_model_settings WHERE user_id=%s", (user_id,)).fetchone()
        if not config:
            raise HTTPException(422, "请先保存对话模型配置")
    else:
        key = (body.api_key or "").strip()
        old = conn.execute("SELECT * FROM vision_model_settings WHERE user_id=%s", (user_id,)).fetchone()
        if not key and (not old or old["base_url"] != body.base_url.strip().rstrip("/")):
            raise HTTPException(422, "首次配置或更换接口地址请填写 API Key")
        config = {"model": body.model.strip(), "base_url": body.base_url,
                  "api_key_ciphertext": encrypt_secret(key, get_settings()) if key else old["api_key_ciphertext"]}
    if not config["model"]:
        raise HTTPException(422, "请填写视觉模型名称")
    try:
        config["base_url"] = vision.vision_url(config["base_url"])
    except vision.VisionError as exc:
        raise HTTPException(422, str(exc)) from None
    return config


@router.put("/vision")
def save_vision_settings(user: CurrentUser, body: VisionUpdate):
    with connect() as conn:
        config = _vision_config(conn, user["id"], body)
        row = conn.execute(
            """INSERT INTO vision_model_settings(user_id,base_url,model,api_key_ciphertext,default_mode)
               VALUES (%s,%s,%s,%s,%s) ON CONFLICT(user_id) DO UPDATE SET
               base_url=excluded.base_url, model=excluded.model, api_key_ciphertext=excluded.api_key_ciphertext,
               default_mode=excluded.default_mode, updated_at=now() RETURNING *""",
            (user["id"], config["base_url"], config["model"], config["api_key_ciphertext"], body.default_mode)
        ).fetchone()
    return _vision_view(row)


@router.post("/vision/test")
def test_vision_settings(user: CurrentUser, body: VisionUpdate):
    with connect() as conn:
        config = _vision_config(conn, user["id"], body)
    number = str(1000 + secrets.randbelow(9000))
    img = Image.new("RGB", (320, 120), "white")
    ImageDraw.Draw(img).text((36, 10), number, font=ImageFont.load_default(size=84), fill="black")
    buffer = io.BytesIO()
    img.save(buffer, format="PNG")
    try:
        result = vision.recognize(config, buffer.getvalue(), "请将图中数字写入 text 字段")
        if number not in result.text:
            raise vision.VisionError("模型未能读出测试图中的数字")
    except vision.VisionError as exc:
        raise HTTPException(422, str(exc)) from None
    return {"ok": True}


@router.delete("/vision", status_code=204)
def clear_vision_settings(user: CurrentUser):
    with connect() as conn:
        conn.execute("DELETE FROM vision_model_settings WHERE user_id=%s", (user["id"],))
