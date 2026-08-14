import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
import uvicorn
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from google import genai
from pydantic import BaseModel

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger(__name__)

app = FastAPI()

# Set by start-webhook.ps1, or export PUBLIC_WEBHOOK_URL yourself.
PUBLIC_WEBHOOK_URL = os.environ.get(
    "PUBLIC_WEBHOOK_URL",
    "https://skyward-moocher-negligent.ngrok-free.dev/webhook",
)

# --- Configuration (Use environment variables in production) ---
# Retrieve your Gemini Key from Google AI Studio
GEMINI_API_KEY = os.environ.get(
    "GEMINI_API_KEY", "AQ.Ab8RN6LLYYEG1ln1TUjv026lFQecOgOOr2DTWOaRSCdiMzplEw")
# Get these from your Meta Developer Dashboard
WHATSAPP_TOKEN = os.environ.get(
    "WHATSAPP_TOKEN", "EAAN7sMCJRMABR7JSC2kt8rSmvgCs11ryzcofNrmte1LgUy2woZAt8x6o3mmf3tJyCo1cDUle0qkx3AWjgQpPjGLnIvBGAZBmYZCNAkyF6t01Af2nZCgALKAKjOkQRpvfpmck4AwYnLuueaHm1NZAE1CZAIZAZAnIXrjJpE0fjURpPjEbJDt27QEBN0SVt1K7uGsAsgZDZD")
PHONE_NUMBER_ID = os.environ.get("PHONE_NUMBER_ID", "1185477511313850")
# A secret string you invent to verify your webhook with Meta
VERIFY_TOKEN = os.environ.get("VERIFY_TOKEN", "my_secure_verify_token_123")

# Initialize the new Google GenAI client
ai_client = genai.Client(api_key=GEMINI_API_KEY)

# Crude in-memory storage for active chat sessions mapped to phone numbers
# In production, replace this with Redis or a database.
chat_sessions = {}
conversation_logs: dict[str, list[dict]] = {}
processed_whatsapp_message_ids: set[str] = set()
data_revision = 0

STATIC_DIR = Path(__file__).parent / "static"

SYSTEM_INSTRUCTION = """
You are a helpful, concise AI Customer Agent for an e-commerce shop. 
Keep answers brief (under 3 sentences) and structured for mobile reading.
"""

PRIMARY_GEMINI_MODEL = os.environ.get("PRIMARY_GEMINI_MODEL", "gemini-2.5-flash")
FALLBACK_GEMINI_MODELS = [
    model.strip()
    for model in os.environ.get(
        "FALLBACK_GEMINI_MODELS",
        "gemini-2.5-flash-lite,gemini-2.0-flash",
    ).split(",")
    if model.strip()
]
MODEL_RETRY_ATTEMPTS = int(os.environ.get("MODEL_RETRY_ATTEMPTS", "2"))
MODEL_RETRY_DELAY_SECONDS = float(os.environ.get("MODEL_RETRY_DELAY_SECONDS", "1.5"))
MAX_PROCESSED_MESSAGE_IDS = int(os.environ.get("MAX_PROCESSED_MESSAGE_IDS", "5000"))


class ChatRequest(BaseModel):
    message: str


class ManualReplyRequest(BaseModel):
    text: str


def log_message(phone_number: str, role: str, text: str) -> None:
    global data_revision
    if phone_number not in conversation_logs:
        conversation_logs[phone_number] = []
    entry = {
        "role": role,
        "text": text,
        "at": datetime.now(timezone.utc).isoformat(),
    }
    conversation_logs[phone_number].append(entry)
    data_revision += 1
    logger.info("Logged %s message for %s", role, phone_number)


def claim_message_for_processing(message_id: str) -> bool:
    """Ignore duplicate webhook deliveries for the same WhatsApp message."""
    if message_id in processed_whatsapp_message_ids:
        logger.info("Duplicate webhook ignored for message id=%s", message_id)
        return False
    processed_whatsapp_message_ids.add(message_id)
    if len(processed_whatsapp_message_ids) > MAX_PROCESSED_MESSAGE_IDS:
        processed_whatsapp_message_ids.clear()
        logger.warning("Cleared processed WhatsApp message id cache")
    return True


def should_try_next_model_immediately(exc: Exception) -> bool:
    """Quota/overload errors should not be retried on the same model."""
    error_text = str(exc)
    immediate_markers = (
        "429",
        "RESOURCE_EXHAUSTED",
        "503",
        "UNAVAILABLE",
        "quota",
    )
    return any(marker in error_text for marker in immediate_markers)


def create_chat_session(model_name: str):
    logger.info("Creating Gemini chat session with model %s", model_name)
    return ai_client.chats.create(
        model=model_name,
        config={"system_instruction": SYSTEM_INSTRUCTION}
    )


def generate_ai_reply(phone_number: str, user_text: str) -> str:
    fallback_models = [
        model for model in FALLBACK_GEMINI_MODELS
        if model and model != PRIMARY_GEMINI_MODEL
    ]
    candidate_models = [PRIMARY_GEMINI_MODEL, *fallback_models]
    last_error = None

    for model_name in candidate_models:
        for attempt in range(1, MODEL_RETRY_ATTEMPTS + 1):
            try:
                if model_name == PRIMARY_GEMINI_MODEL:
                    chat = get_or_create_chat(phone_number)
                    gemini_response = chat.send_message(user_text)
                else:
                    chat = create_chat_session(model_name)
                    gemini_response = chat.send_message(user_text)
                ai_reply = gemini_response.text or "Sorry, I could not generate a reply."
                logger.info(
                    "Gemini reply generated for %s with %s on attempt %d",
                    phone_number,
                    model_name,
                    attempt,
                )
                return ai_reply
            except Exception as exc:
                last_error = exc
                logger.exception(
                    "Gemini model %s failed for %s on attempt %d",
                    model_name,
                    phone_number,
                    attempt,
                )
                if should_try_next_model_immediately(exc):
                    logger.info(
                        "Skipping further retries for %s due to quota/overload",
                        model_name,
                    )
                    break
                if attempt < MODEL_RETRY_ATTEMPTS:
                    logger.info(
                        "Retrying model %s for %s after %.1f seconds",
                        model_name,
                        phone_number,
                        MODEL_RETRY_DELAY_SECONDS,
                    )
                    time.sleep(MODEL_RETRY_DELAY_SECONDS)

        if model_name == PRIMARY_GEMINI_MODEL:
            chat_sessions.pop(phone_number, None)
            logger.warning(
                "Cleared cached chat session for %s after primary model failure",
                phone_number,
            )

    if last_error is not None:
        logger.exception("All Gemini models failed for %s", phone_number, exc_info=last_error)
    raise RuntimeError("All configured Gemini models failed")


def handle_incoming_text_message(from_number: str, user_text: str) -> None:
    logger.info("Handling incoming text from %s: %s", from_number, user_text)
    process_user_message(from_number, user_text, send_via_whatsapp=True)


def process_user_message(phone_number: str, user_text: str, send_via_whatsapp: bool = True) -> str:
    log_message(phone_number, "user", user_text)
    try:
        ai_reply = generate_ai_reply(phone_number, user_text)
    except Exception:
        logger.exception("Gemini failed for %s", phone_number)
        ai_reply = (
            "Sorry, I'm having trouble responding right now. "
            "Please try again in a moment."
        )
    log_message(phone_number, "assistant", ai_reply)
    if send_via_whatsapp:
        try:
            send_whatsapp_message(phone_number, ai_reply)
            logger.info("Sent AI reply to %s via WhatsApp", phone_number)
        except Exception:
            logger.exception("WhatsApp send failed for %s", phone_number)
    else:
        logger.info("Generated AI reply for %s (dashboard only)", phone_number)
    return ai_reply


def get_or_create_chat(phone_number: str):
    """Retrieves an existing Gemini chat session or creates a new one with system instructions."""
    if phone_number not in chat_sessions:
        chat_sessions[phone_number] = create_chat_session(PRIMARY_GEMINI_MODEL)
    return chat_sessions[phone_number]

def send_whatsapp_message(to_number: str, text: str):
    """Sends a standard text message back to the user via Meta's Graph API."""
    url = f"https://graph.facebook.com/v20.0/{PHONE_NUMBER_ID}/messages"
    headers = {
        "Authorization": f"Bearer {WHATSAPP_TOKEN}",
        "Content-Type": "application/json"
    }
    payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": to_number,
        "type": "text",
        "text": {"preview_url": False, "body": text}
    }
    response = requests.post(url, json=payload, headers=headers, timeout=30)
    response.raise_for_status()
    result = response.json()
    logger.info("WhatsApp API response for %s: %s", to_number, result.get("messages", result))
    return result


def check_meta_connection() -> dict:
    """Validate WhatsApp token and resolve the linked business phone number."""
    headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}"}
    try:
        response = requests.get(
            f"https://graph.facebook.com/v20.0/{PHONE_NUMBER_ID}",
            params={"fields": "display_phone_number,verified_name,quality_rating"},
            headers=headers,
            timeout=15,
        )
        payload = response.json()
        if response.ok:
            logger.info(
                "Meta token valid for phone %s",
                payload.get("display_phone_number"),
            )
            return {
                "token_valid": True,
                "display_phone_number": payload.get("display_phone_number"),
                "verified_name": payload.get("verified_name"),
            }
        error = payload.get("error", {})
        logger.warning("Meta token check failed: %s", error.get("message"))
        return {
            "token_valid": False,
            "error": error.get("message", "Unknown Meta API error"),
            "error_code": error.get("code"),
        }
    except requests.RequestException as exc:
        logger.exception("Meta token check request failed")
        return {"token_valid": False, "error": str(exc)}


# --- Dashboard ---
@app.get("/")
def dashboard():
    logger.info("Serving dashboard")
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/meta-status")
def meta_status():
    status = check_meta_connection()
    status["webhook_url"] = PUBLIC_WEBHOOK_URL
    status["phone_number_id"] = PHONE_NUMBER_ID
    return status


@app.get("/api/health")
def health_check():
    logger.debug("Health check requested")
    return {
        "status": "ok",
        "webhook_url": PUBLIC_WEBHOOK_URL,
        "verify_token": VERIFY_TOKEN,
        "active_sessions": len(chat_sessions),
        "conversations": len(conversation_logs),
        "phone_number_id": PHONE_NUMBER_ID,
        "revision": data_revision,
    }


@app.get("/api/revision")
def get_data_revision():
    return {"revision": data_revision}


@app.get("/api/conversations")
def list_conversations():
    items = []
    for phone, messages in conversation_logs.items():
        last = messages[-1] if messages else None
        items.append({
            "phone": phone,
            "message_count": len(messages),
            "last_message": last["text"] if last else "",
            "last_role": last["role"] if last else "",
            "last_at": last["at"] if last else None,
            "is_demo": phone == "browser-demo",
        })
    items.sort(key=lambda x: x["last_at"] or "", reverse=True)
    logger.debug("Listed %d conversations", len(items))
    return {"conversations": items, "revision": data_revision}


@app.get("/api/conversations/{phone}/messages")
def get_conversation_messages(phone: str):
    messages = conversation_logs.get(phone, [])
    logger.debug("Fetched %d messages for %s", len(messages), phone)
    return {"phone": phone, "messages": messages, "revision": data_revision}


@app.post("/api/conversations/{phone}/reply")
def send_manual_reply(phone: str, body: ManualReplyRequest):
    if not body.text.strip():
        raise HTTPException(status_code=400, detail="Message cannot be empty")
    logger.info("Manual reply to %s", phone)
    log_message(phone, "assistant", body.text.strip())
    try:
        result = send_whatsapp_message(phone, body.text.strip())
    except Exception as exc:
        logger.exception("Manual WhatsApp reply failed for %s", phone)
        raise HTTPException(status_code=502, detail=f"WhatsApp send failed: {exc}") from exc
    return {"status": "sent", "whatsapp_response": result}


@app.post("/api/simulate")
def simulate_chat(body: ChatRequest):
    if not body.message.strip():
        raise HTTPException(status_code=400, detail="Message cannot be empty")
    logger.info("Simulated chat message: %s", body.message[:80])
    reply = process_user_message("browser-demo", body.message.strip(), send_via_whatsapp=False)
    return {"reply": reply}


@app.delete("/api/conversations/{phone}")
def reset_conversation(phone: str):
    global data_revision
    chat_sessions.pop(phone, None)
    conversation_logs.pop(phone, None)
    data_revision += 1
    logger.info("Reset conversation for %s", phone)
    return {"status": "reset", "phone": phone}


# --- 1. Webhook Verification (GET) ---
@app.get("/webhook")
def verify_webhook(request: Request):
    params = request.query_params
    mode = params.get("hub.mode")
    token = params.get("hub.verify_token")
    challenge = params.get("hub.challenge")

    logger.info(
        "Webhook verification attempt mode=%s token_match=%s",
        mode,
        token == VERIFY_TOKEN,
    )

    if mode == "subscribe" and token == VERIFY_TOKEN:
        logger.info("Webhook verification succeeded")
        return Response(content=challenge, media_type="text/plain")

    logger.warning("Webhook verification failed")
    raise HTTPException(status_code=403, detail="Verification token mismatch")

# --- 2. Webhook Event Processing (POST) ---
# Meta posts user messages to this endpoint in real-time
@app.post("/webhook")
async def receive_whatsapp_message(request: Request, background_tasks: BackgroundTasks):
    body = await request.json()
    logger.debug("Incoming WhatsApp webhook POST: %s", body)

    try:
        entry = body.get("entry", [])[0]
        changes = entry.get("changes", [])[0]
        value = changes.get("value", {})

        if "statuses" in value and "messages" not in value:
            logger.debug("Ignoring delivery status webhook")
            return {"status": "ignored_status"}

        if "messages" in value:
            message_data = value["messages"][0]
            from_number = message_data["from"]
            message_id = message_data.get("id")

            if message_data.get("type") == "text":
                if not message_id or not claim_message_for_processing(message_id):
                    return {"status": "duplicate"}

                user_text = message_data["text"]["body"]
                logger.info(
                    "Queued text message id=%s from %s: %s",
                    message_id,
                    from_number,
                    user_text,
                )
                background_tasks.add_task(
                    handle_incoming_text_message,
                    from_number,
                    user_text,
                )

    except (IndexError, KeyError, TypeError):
        logger.debug("Webhook payload ignored (non-message event)", exc_info=True)

    return {"status": "success"}


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


if __name__ == "__main__":
    logger.info("Starting server — open dashboard at http://localhost:8000")
    logger.info("Meta callback URL: %s", PUBLIC_WEBHOOK_URL)
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)