import os
import re
import socket
import ssl
from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Request, Depends, HTTPException, Cookie
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from typing import Optional, Dict, List

from auth_module.auth_utils import verify_token, require_session_auth
from decimal import Decimal
from pydantic import BaseModel, Field

from agent_module.standing_instructions import (
    get_content_preferences,
    get_standing_instructions,
    save_content_preferences,
    save_standing_instructions,
)
from agent_module.agent_utils import (
    fetch_training_page,
    load_training_data_to_weaviate,
    get_training_history,
    delete_training_record as delete_training_record_util,
    update_training_record,
    get_version_history,
    restore_from_version
)
from service_utils.log_management import get_logger

# Set up logging
logger = get_logger(__name__)

# Create router
router = APIRouter(prefix="/user", tags=["user"])

# Security
security = HTTPBearer()

# Templates
templates = Jinja2Templates(directory="templates")


@router.get("/settings", response_class=HTMLResponse)
@require_session_auth(redirect_url="/")
async def settings_page(
    request: Request,
    session_token: Optional[str] = Cookie(default=None),
    authenticated_user: Optional[Dict] = None
):
    """
    Render agent settings page.
    """
    try:
        return templates.TemplateResponse(
            request=request,
            name="agent.htm"
        )
    except Exception as e:
        logger.error(f"Error loading settings page: {str(e)}", exc_info=True)
        return templates.TemplateResponse(
            request=request,
            name="agent.htm"
        )


GUIDE_SECTIONS = ("categories", "generate", "configurate")


@router.get("/guide", response_class=HTMLResponse)
@router.get("/guide/{section}", response_class=HTMLResponse)
@require_session_auth(redirect_url="/")
async def user_guide_page(
    request: Request,
    section: str = "categories",
    session_token: Optional[str] = Cookie(default=None),
    authenticated_user: Optional[Dict] = None
):
    """Render one of the three in-app User Guide pages."""
    if section not in GUIDE_SECTIONS:
        return RedirectResponse("/user/guide/categories")  # unknown page: start of the guide
    return templates.TemplateResponse(
        request=request, name="user_guide.htm", context={"section": section}
    )


SSL_DOMAIN = "lottie.lot21.org"
SSL_RENEW_DAYS = 30  # same as RENEW_DAYS in lottie-ssl-renew.sh
SSL_CHECK_HOUR = 3   # same as OnCalendar=03:00 in lottie-ssl-renew.timer on EC2 (server time, UTC)
SSL_LOG = "/var/log/lottie-ssl-renew.log"
_SSL_LOG_LINE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) (.+)$")


def _read_live_cert(domain: str):
    """Fetch the certificate the site is serving, without verifying it, so an expired one still reads."""
    from cryptography import x509
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with socket.create_connection((domain, 443), timeout=10) as sock:
        with ctx.wrap_socket(sock, server_hostname=domain) as tls:
            return x509.load_der_x509_certificate(tls.getpeercert(binary_form=True))


def ssl_next_renewal(expires: datetime, now: datetime) -> datetime:
    """First daily check (server time) at which the script sees <= SSL_RENEW_DAYS whole days left.

    Mirrors the script: left = floor((expiry - run) / 1 day); renew when left <= SSL_RENEW_DAYS.
    """
    run = now.replace(hour=SSL_CHECK_HOUR, minute=0, second=0, microsecond=0)
    if run <= now:
        run += timedelta(days=1)
    while expires - run >= timedelta(days=SSL_RENEW_DAYS + 1):
        run += timedelta(days=1)
    return run


def ssl_parse_log(lines: List[str]) -> Dict:
    """Pick the last check, last renewal and last result out of the script's log."""
    out: Dict = {"last_check": None, "last_renewed": None, "last_result": None, "result_level": None}
    for line in lines:
        m = _SSL_LOG_LINE.match(line)
        if not m:
            continue  # certbot's own output lines
        ts, msg = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S"), m.group(2)
        if msg.startswith(("Certificate expires", "No certificate yet")):
            out["last_check"] = ts
            out["last_result"], out["result_level"] = "Checked: not due for renewal yet", "ok"
        elif msg.startswith("Renewed"):
            out["last_renewed"] = ts
            out["last_result"], out["result_level"] = "Renewed successfully", "ok"
        elif msg.startswith("ERROR"):
            out["last_result"], out["result_level"] = msg, "bad"
        elif msg.startswith("Nothing renewed"):
            out["last_result"], out["result_level"] = "Renewal ran but no new certificate was issued", "warn"
    return out


def ssl_status(domain: str = SSL_DOMAIN) -> Dict:
    """Everything the SSL status page shows."""
    now = datetime.now()  # server local time, same clock cron uses
    info: Dict = {"domain": domain, "renew_days": SSL_RENEW_DAYS, "check_hour": SSL_CHECK_HOUR, "log": []}
    try:
        from cryptography.x509.oid import NameOID
        cert = _read_live_cert(domain)
        expires = cert.not_valid_after_utc
        org = [a.value for a in cert.issuer.get_attributes_for_oid(NameOID.ORGANIZATION_NAME)]
        expires_local = expires.astimezone().replace(tzinfo=None)
        info.update(
            issuer=", ".join(org) or cert.issuer.rfc4514_string(),
            expires=expires,
            days_left=(expires - datetime.now(timezone.utc)).days,
            next_renewal=ssl_next_renewal(expires_local, now),
        )
    except Exception as e:
        info["error"] = f"Could not read the certificate: {e}"
    try:
        with open(SSL_LOG) as f:
            lines = f.read().splitlines()
    except OSError:
        lines = []  # script not installed yet, or log not readable
    info["log"] = lines[-15:]
    info.update(ssl_parse_log(lines))
    # cron runs once a day; more than 25 hours without a check means it is not running
    info["check_missing"] = info["last_check"] is None or now - info["last_check"] > timedelta(hours=25)
    return info


@router.get("/ssl-status", response_class=HTMLResponse)
@require_session_auth(redirect_url="/")
async def ssl_status_page(
    request: Request,
    session_token: Optional[str] = Cookie(default=None),
    authenticated_user: Optional[Dict] = None
):
    """Show when the SSL certificate expires and when auto-renewal kicks in."""
    from starlette.concurrency import run_in_threadpool
    info = await run_in_threadpool(ssl_status)
    return templates.TemplateResponse(request=request, name="ssl_status.htm", context={"ssl": info})


@router.get("/gemini-balance", response_class=HTMLResponse)
@require_session_auth(redirect_url="/")
async def gemini_balance_page(
    request: Request,
    session_token: Optional[str] = Cookie(default=None),
    authenticated_user: Optional[Dict] = None
):
    """Estimated Gemini credit left, counted down by every Gemini call Lottie makes."""
    from starlette.concurrency import run_in_threadpool
    from service_utils.gemini_billing import balance_summary
    try:
        info = await run_in_threadpool(balance_summary)
    except Exception as e:
        logger.error(f"Could not load Gemini balance: {e}", exc_info=True)
        info = {"balance": None, "error": "Could not load the balance. Has the database update (alembic upgrade) been run?"}
    return templates.TemplateResponse(request=request, name="gemini_balance.htm", context={"g": info})


@router.get("/usage-review", response_class=HTMLResponse)
@require_session_auth(redirect_url="/")
async def usage_review_page(
    request: Request,
    period: str = "30",
    session_token: Optional[str] = Cookie(default=None),
    authenticated_user: Optional[Dict] = None
):
    """Where the Gemini credit goes: by feature, by day, costliest requests. Live on every visit."""
    from starlette.concurrency import run_in_threadpool
    from service_utils.gemini_billing import PERIODS, usage_review
    try:
        info = await run_in_threadpool(usage_review, period)
    except Exception as e:
        logger.error(f"Could not load usage review: {e}", exc_info=True)
        info = {"error": "Could not load the usage review. Has the database update (alembic upgrade) been run?",
                "period": period if period in PERIODS else "30", "periods": PERIODS}
    return templates.TemplateResponse(request=request, name="usage_review.htm", context={"u": info})


@router.get("/usage-review/monthly")
@require_session_auth(redirect_url="/")
async def usage_review_monthly_pdf(
    request: Request,
    month: str = "",
    session_token: Optional[str] = Cookie(default=None),
    authenticated_user: Optional[Dict] = None
):
    """Download one month's usage summary (YYYY-MM) as a PDF."""
    from fastapi.responses import Response
    from starlette.concurrency import run_in_threadpool
    from service_utils.usage_report import monthly_summary_pdf
    if not re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", month) or month > datetime.now(timezone.utc).strftime("%Y-%m"):
        raise HTTPException(status_code=422, detail="Choose a month up to this one, as YYYY-MM.")
    try:
        pdf = await run_in_threadpool(monthly_summary_pdf, month)
    except Exception as e:
        logger.error(f"Could not build monthly usage summary: {e}", exc_info=True)
        raise HTTPException(status_code=503, detail="Could not build the summary. Has the database update (alembic upgrade) been run?")
    return Response(
        content=pdf, media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="Lottie_usage_summary_{month}.pdf"'},
    )


class GeminiBalanceIn(BaseModel):
    balance_usd: Decimal = Field(ge=0, le=1_000_000, decimal_places=2)


@router.post("/gemini-balance")
@require_session_auth(redirect_url="/")
async def set_gemini_balance(
    request: Request,
    session_token: Optional[str] = Cookie(default=None),
    authenticated_user: Optional[Dict] = None
):
    """Start the count-down again from the balance shown in Google AI Studio."""
    # Body read here, not as a parameter: the auth decorator's authenticated_user
    # parameter would make FastAPI expect a wrapped {"body": ...} payload
    from pydantic import ValidationError
    from starlette.concurrency import run_in_threadpool
    from service_utils.gemini_billing import set_balance
    try:
        body = GeminiBalanceIn(**(await request.json()))
    except (ValueError, TypeError, ValidationError):
        raise HTTPException(status_code=422, detail="Enter a balance between 0 and 1,000,000 dollars.")
    await run_in_threadpool(set_balance, body.balance_usd, (authenticated_user or {}).get("email", ""))
    return {"ok": True}


@router.post("/settings/api")
async def save_api_credentials(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """
    Save API credentials for web search and image generation.
    """
    try:
        # Verify token
        success, status_code, message, payload = verify_token(credentials.credentials)
        if not success:
            logger.warning("Invalid token attempt in save_api_credentials")
            raise HTTPException(status_code=status_code, detail="Authentication failed")
        
        # Get request data
        data = await request.json()
        
        # TODO: Implement logic to save API credentials to database
        # For now, return success response
        
        logger.info("API credentials saved successfully")
        return {
            "success": True,
            "message": "API credentials saved successfully"
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error saving API credentials: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Unable to save API credentials at this time")


def api_status() -> Dict[str, bool]:
    """What is actually wired up, from the environment the app runs with."""
    web_on = os.getenv("WEB_SEARCH_ENABLED", "true").lower() in ("1", "true", "yes")
    return {
        "web_search_configured": bool(web_on and os.getenv("GEMINI_TEXT_API_KEY")),
        "image_gen_configured": bool(os.getenv("GEMINI_IMAGE_API_KEY")),
    }


@router.get("/settings/api")
def get_api_credentials(
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """
    Get API credentials status (without revealing actual keys).
    """
    try:
        # Verify token
        success, status_code, message, payload = verify_token(credentials.credentials)
        if not success:
            logger.warning("Invalid token attempt in get_api_credentials")
            raise HTTPException(status_code=status_code, detail="Authentication failed")
        
        return api_status()
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error retrieving API credentials: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Unable to retrieve API credentials at this time")


@router.post("/settings/schedule")
async def save_schedule_settings(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """
    Save scheduling preferences for content generation.
    """
    try:
        # Verify token
        success, status_code, message, payload = verify_token(credentials.credentials)
        if not success:
            logger.warning("Invalid token attempt in save_schedule_settings")
            raise HTTPException(status_code=status_code, detail="Authentication failed")
        
        # Get request data
        data = await request.json()
        
        # TODO: Implement logic to save schedule settings to database
        
        logger.info("Schedule settings saved successfully")
        return {
            "success": True,
            "message": "Schedule settings saved successfully"
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error saving schedule settings: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Unable to save schedule settings at this time")


@router.get("/settings/schedule")
def get_schedule_settings(
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """
    Get current scheduling preferences.
    """
    try:
        # Verify token
        success, status_code, message, payload = verify_token(credentials.credentials)
        if not success:
            logger.warning("Invalid token attempt in get_schedule_settings")
            raise HTTPException(status_code=status_code, detail="Authentication failed")
        
        # TODO: Implement logic to retrieve schedule settings from database
        
        return {
            "understanding_schedule": "weekly",
            "newsletter_schedule": "weekly",
            "social_schedule": "daily",
            "preferred_time": "09:00",
            "auto_publish": False
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error retrieving schedule settings: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Unable to retrieve schedule settings at this time")


class StandingInstructionsRequest(BaseModel):
    instructions: str = ""


def _authenticated_user_id(credentials: HTTPAuthorizationCredentials) -> int:
    success, status_code, message, payload = verify_token(credentials.credentials)
    if not success or not payload or not payload.get("user_id"):
        raise HTTPException(status_code=status_code if not success else 401, detail="Authentication failed")
    return payload["user_id"]


class ContentPreferencesRequest(BaseModel):
    writing_tones: List[str] = []
    target_audience: str = ""
    content_length: str = ""
    include_images: bool = True
    include_sources: bool = True


@router.post("/settings/content")
def save_content_settings(
    body: ContentPreferencesRequest,
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """Save the Content Preferences Lottie applies to text in Lot21 AI and Free Form."""
    user_id = _authenticated_user_id(credentials)
    try:
        saved = save_content_preferences(user_id, body.model_dump())
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error saving content settings: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Unable to save content preferences at this time")
    logger.info(f"Content preferences saved for user {user_id}")
    return {"success": True, "message": "Content preferences saved successfully", **saved}


@router.get("/settings/content")
def get_content_settings(
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """The user's saved Content Preferences (defaults when nothing is saved)."""
    return get_content_preferences(_authenticated_user_id(credentials))


@router.get("/settings/standing-instructions")
def get_standing_instructions_endpoint(
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """The user's saved standing instructions ("" when none)."""
    user_id = _authenticated_user_id(credentials)
    return {"instructions": get_standing_instructions(user_id)}


@router.put("/settings/standing-instructions")
def save_standing_instructions_endpoint(
    body: StandingInstructionsRequest,
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """Save or clear the standing instructions Lottie applies to every text prompt."""
    user_id = _authenticated_user_id(credentials)
    try:
        saved = save_standing_instructions(user_id, body.instructions)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error saving standing instructions: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Unable to save standing instructions at this time")
    logger.info(f"Standing instructions {'saved' if saved else 'cleared'} for user {user_id}")
    return {"success": True, "instructions": saved}


@router.post("/settings/model")
async def save_model_settings(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """
    Save AI language model preferences.
    """
    try:
        # Verify token
        success, status_code, message, payload = verify_token(credentials.credentials)
        if not success:
            logger.warning("Invalid token attempt in save_model_settings")
            raise HTTPException(status_code=status_code, detail="Authentication failed")
        
        # Get request data
        data = await request.json()
        
        # TODO: Implement logic to save model settings to database
        
        logger.info("Language model saved successfully")
        return {
            "success": True,
            "message": "Language model saved successfully"
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error saving model settings: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Unable to save model settings at this time")


@router.get("/settings/model")
def get_model_settings(
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """
    Get current AI language model preferences.
    """
    try:
        # Verify token
        success, status_code, message, payload = verify_token(credentials.credentials)
        if not success:
            logger.warning("Invalid token attempt in get_model_settings")
            raise HTTPException(status_code=status_code, detail="Authentication failed")
        
        # TODO: Implement logic to retrieve model settings from database
        
        return {
            "language_model": "gpt-4"
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error retrieving model settings: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Unable to retrieve model settings at this time")


@router.post("/settings/image-model")
async def save_image_model_settings(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """
    Save AI image generation model preferences.
    """
    try:
        # Verify token
        success, status_code, message, payload = verify_token(credentials.credentials)
        if not success:
            logger.warning("Invalid token attempt in save_image_model_settings")
            raise HTTPException(status_code=status_code, detail="Authentication failed")
        
        # Get request data
        data = await request.json()
        
        # TODO: Implement logic to save image model settings to database
        
        logger.info("Image generation model saved successfully")
        return {
            "success": True,
            "message": "Image generation model saved successfully"
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error saving image model settings: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Unable to save image model settings at this time")


@router.get("/settings/image-model")
def get_image_model_settings(
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """
    Get current AI image generation model preferences.
    """
    try:
        # Verify token
        success, status_code, message, payload = verify_token(credentials.credentials)
        if not success:
            logger.warning("Invalid token attempt in get_image_model_settings")
            raise HTTPException(status_code=status_code, detail="Authentication failed")
        
        # TODO: Implement logic to retrieve image model settings from database
        
        return {
            "image_model": "dall-e-3"
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error retrieving image model settings: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Unable to retrieve image model settings at this time")


@router.get("/settings/training-history")
def get_training_history_endpoint(
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """
    Get training data loading history from weaviate_data table.
    """
    try:
        # Verify token
        success, status_code, message, payload = verify_token(credentials.credentials)
        if not success:
            logger.warning("Invalid token attempt in get_training_history")
            raise HTTPException(status_code=status_code, detail="Authentication failed")
        
        user_id = payload.get("user_id")
        if not user_id:
            logger.warning("Missing user_id in token payload")
            raise HTTPException(status_code=401, detail="Authentication failed")
        
        history = get_training_history(user_id=user_id, limit=50)
        return {"history": history}
        
    except HTTPException:
        raise
    except RuntimeError as e:
        logger.error(f"Runtime error fetching training history: {str(e)}")
        raise HTTPException(status_code=500, detail="Unable to fetch training history at this time")
    except Exception as e:
        logger.error(f"Unexpected error fetching training history: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Unable to fetch training history at this time")


class TrainingUrlRequest(BaseModel):
    url: str


@router.post("/settings/fetch-training-url")
def fetch_training_url(
    body: TrainingUrlRequest,
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """Fetch a web page's readable text so it can be reviewed, then loaded as training data."""
    _authenticated_user_id(credentials)
    try:
        return fetch_training_page(body.url)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error fetching training URL: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Unable to fetch that page at this time")


@router.post("/settings/train-model")
async def load_training_data(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """
    Load training data into Weaviate vector database and store metadata in database.
    Chunks the data and stores it with embeddings.
    """
    try:
        # Verify token and get user info
        success, status_code, message, payload = verify_token(credentials.credentials)
        
        if not success or not payload:
            logger.warning("Invalid token attempt in load_training_data")
            raise HTTPException(status_code=status_code, detail="Authentication failed")
        
        user_id = payload.get("user_id")
        
        if not user_id:
            logger.warning("Missing user_id in token payload")
            raise HTTPException(status_code=401, detail="Authentication failed")
        
        # Get request data
        data = await request.json()
        training_data = data.get("training_data", "")
        collection_name = data.get("collection_name", "training_data")
        description = data.get("description", "")
        source_url = (data.get("source_url") or "").strip() or None
        if source_url and not source_url.lower().startswith(("http://", "https://")):
            source_url = None
        
        if not training_data.strip():
            raise HTTPException(status_code=400, detail="Training data cannot be empty")
        
        if not collection_name.strip():
            raise HTTPException(status_code=400, detail="Collection name cannot be empty")
        
        # Use the utility function to load data into Weaviate and save to database
        result = load_training_data_to_weaviate(
            training_data=training_data,
            collection_name=collection_name,
            user_id=user_id,
            description=description,
            source_url=source_url
        )
        
        logger.info(f"Training data loaded successfully for user {user_id}")
        return result
        
    except HTTPException:
        raise
    except ValueError as e:
        logger.warning(f"Validation error in load_training_data: {str(e)}")
        raise HTTPException(status_code=400, detail="Invalid training data provided")
    except RuntimeError as e:
        logger.error(f"Runtime error loading data to Weaviate: {str(e)}")
        raise HTTPException(status_code=500, detail="Unable to load training data at this time")
    except Exception as e:
        logger.error(f"Unexpected error loading data to Weaviate: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Unable to load training data at this time")


@router.delete("/settings/training-record/{record_id}")
def delete_training_record(
    record_id: int,
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """
    Delete (soft delete) a training record from the database.
    """
    try:
        # Verify token and get user info
        success, status_code, message, payload = verify_token(credentials.credentials)
        
        if not success or not payload:
            logger.warning("Invalid token attempt in delete_training_record")
            raise HTTPException(status_code=status_code, detail="Authentication failed")
        
        user_id = payload.get("user_id")
        
        if not user_id:
            logger.warning("Missing user_id in token payload")
            raise HTTPException(status_code=401, detail="Authentication failed")
        
        result = delete_training_record_util(record_id=record_id, user_id=user_id)
        logger.info(f"Training record {record_id} deleted successfully")
        return result
        
    except HTTPException:
        raise
    except ValueError as e:
        logger.warning(f"Record not found: {str(e)}")
        raise HTTPException(status_code=404, detail="Training record not found")
    except RuntimeError as e:
        logger.error(f"Runtime error deleting training record: {str(e)}")
        raise HTTPException(status_code=500, detail="Unable to delete training record at this time")
    except Exception as e:
        logger.error(f"Unexpected error deleting training record: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Unable to delete training record at this time")


@router.put("/settings/training-record/{record_id}")
async def update_training_record_endpoint(
    record_id: int,
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """
    Update an existing training record with new data.
    """
    try:
        # Verify token and get user info
        success, status_code, message, payload = verify_token(credentials.credentials)
        
        if not success or not payload:
            logger.warning("Invalid token attempt in update_training_record")
            raise HTTPException(status_code=status_code, detail="Authentication failed")
        
        user_id = payload.get("user_id")
        
        if not user_id:
            logger.warning("Missing user_id in token payload")
            raise HTTPException(status_code=401, detail="Authentication failed")
        
        # Get request data
        data = await request.json()
        training_data = data.get("training_data", "")
        description = data.get("description", "")
        
        if not training_data.strip():
            raise HTTPException(status_code=400, detail="Training data cannot be empty")
        
        result = update_training_record(
            record_id=record_id,
            user_id=user_id,
            training_data=training_data,
            description=description
        )
        
        logger.info(f"Training record {record_id} updated successfully")
        return result
        
    except HTTPException:
        raise
    except ValueError as e:
        logger.warning(f"Record not found: {str(e)}")
        raise HTTPException(status_code=404, detail="Training record not found")
    except RuntimeError as e:
        logger.error(f"Runtime error updating training record: {str(e)}")
        raise HTTPException(status_code=500, detail="Unable to update training record at this time")
    except Exception as e:
        logger.error(f"Unexpected error updating training record: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Unable to update training record at this time")


@router.get("/settings/training-record/{record_id}/versions")
def get_training_record_versions(
    record_id: int,
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """
    Get version history for a training record.
    """
    try:
        # Verify token and get user info
        success, status_code, message, payload = verify_token(credentials.credentials)
        
        if not success or not payload:
            logger.warning("Invalid token attempt in get_training_record_versions")
            raise HTTPException(status_code=status_code, detail="Authentication failed")
        
        user_id = payload.get("user_id")
        
        if not user_id:
            logger.warning("Missing user_id in token payload")
            raise HTTPException(status_code=401, detail="Authentication failed")
        
        versions = get_version_history(
            weaviate_data_id=record_id,
            user_id=user_id
        )
        
        logger.info(f"Retrieved {len(versions)} versions for record {record_id}")
        return {
            "success": True,
            "record_id": record_id,
            "versions": versions,
            "total_versions": len(versions)
        }
        
    except HTTPException:
        raise
    except ValueError as e:
        logger.warning(f"Record not found: {str(e)}")
        raise HTTPException(status_code=404, detail="Training record not found")
    except RuntimeError as e:
        logger.error(f"Runtime error getting version history: {str(e)}")
        raise HTTPException(status_code=500, detail="Unable to retrieve version history at this time")
    except Exception as e:
        logger.error(f"Unexpected error getting version history: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Unable to retrieve version history at this time")


@router.post("/settings/training-record/{record_id}/restore/{version_number}")
def restore_training_record_version(
    record_id: int,
    version_number: int,
    credentials: HTTPAuthorizationCredentials = Depends(security)
):
    """
    Restore a training record to a previous version.
    """
    try:
        # Verify token and get user info
        success, status_code, message, payload = verify_token(credentials.credentials)
        
        if not success or not payload:
            logger.warning("Invalid token attempt in restore_training_record_version")
            raise HTTPException(status_code=status_code, detail="Authentication failed")
        
        user_id = payload.get("user_id")
        
        if not user_id:
            logger.warning("Missing user_id in token payload")
            raise HTTPException(status_code=401, detail="Authentication failed")
        
        result = restore_from_version(
            weaviate_data_id=record_id,
            version_number=version_number,
            user_id=user_id
        )
        
        logger.info(f"Restored record {record_id} to version {version_number}")
        return result
        
    except HTTPException:
        raise
    except ValueError as e:
        logger.warning(f"Record or version not found: {str(e)}")
        raise HTTPException(status_code=404, detail="Training record or version not found")
    except RuntimeError as e:
        logger.error(f"Runtime error restoring version: {str(e)}")
        raise HTTPException(status_code=500, detail="Unable to restore version at this time")
    except Exception as e:
        logger.error(f"Unexpected error restoring version: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Unable to restore version at this time")
