"""FastAPI web interface for centrally hosted Chronoclip exports."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import logging
import os
import secrets
import shutil
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING, Annotated, Any, Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, Query, Request
from fastapi import Path as ApiPath
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from chronoclip import ChronoclipError, OperationTimeoutError, __version__
from chronoclip.alerts import send_alert
from chronoclip.automation_registry import RegistryError
from chronoclip.config import SPEED_TO_FPS
from chronoclip.download import format_bytes
from chronoclip.jobs import TERMINAL_JOB_STATUSES, OutputCollisionError
from chronoclip.longterm import VIDEO_FPS
from chronoclip.schedule import local_day_bounds
from chronoclip.web_state import ExportJob, WebCapacityError, WebSettings, WebState

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable
    from types import FrameType

    from starlette.datastructures import ImmutableMultiDict

    from chronoclip.automation_registry import DailyAutomation

PACKAGE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = PACKAGE_DIR / "templates"
STATIC_DIR = PACKAGE_DIR / "static"
APP_CSS_VERSION = hashlib.sha256((STATIC_DIR / "app.css").read_bytes()).hexdigest()[:12]
APP_JS_VERSION = hashlib.sha256((STATIC_DIR / "app.js").read_bytes()).hexdigest()[:12]
SSE_KEEPALIVE_TICKS = 30
GRACEFUL_SHUTDOWN_SECONDS = 1
SECONDS_PER_HOUR = 60 * 60
SESSION_COOKIE = "timelapse_session"
LOGIN_FAILURE_LIMIT = 5
LOGIN_FAILURE_WINDOW_SECONDS = 60.0
LOW_STORAGE_PERCENT = 20
RECENTLY_FINISHED_SECONDS = 60
ARCHIVE_PAGE_SIZE = 50
ACTION_ERRORS = (ChronoclipError, ValueError)
ACTION_ERROR_STATUS = {
    OutputCollisionError: 409,
    WebCapacityError: 429,
    OperationTimeoutError: 504,
    RegistryError: 400,
    ChronoclipError: 502,
    ValueError: 400,
}
# Registry IDs include automation prefixes and composite batch/camera identifiers.
JOB_ID = Annotated[str, ApiPath(min_length=8)]
SCHEDULE_ID = Annotated[str, ApiPath(min_length=8)]
TIMESTAMP_QUERY = Annotated[str, Query(min_length=10, max_length=40)]
NEXT_QUERY = Annotated[str | None, Query(alias="next")]
_LOGGER = logging.getLogger(__name__)

load_dotenv(override=False)


@dataclass(frozen=True)
class _StorageInfo:
    """Available capacity on the filesystem used for web exports."""

    free_bytes: int | None
    total_bytes: int | None
    free_percent: float | None

    @property
    def low(self) -> bool:
        """Return whether less than 20 percent of the filesystem is free."""
        return self.free_percent is not None and self.free_percent < LOW_STORAGE_PERCENT


class _ShutdownAwareServer(uvicorn.Server):
    """Notify application streams before Uvicorn drains connections."""

    def __init__(self, config: uvicorn.Config, shutdown_requested: asyncio.Event) -> None:
        super().__init__(config)
        self._shutdown_requested = shutdown_requested

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        self._shutdown_requested.set()
        super().handle_exit(sig, frame)


def _storage_info(path: Path) -> _StorageInfo:
    try:
        usage = shutil.disk_usage(path)
    except OSError:
        _LOGGER.warning("Could not measure available storage for %s", path, exc_info=True)
        return _StorageInfo(free_bytes=None, total_bytes=None, free_percent=None)
    free_percent = usage.free / usage.total * 100 if usage.total else None
    return _StorageInfo(free_bytes=usage.free, total_bytes=usage.total, free_percent=free_percent)


def _format_datetime(value: datetime | None, settings: WebSettings) -> str:
    if value is None:
        return "—"
    local = settings.localize(value)
    return f"{local:%b} {local.day}, {local:%Y} · {local:%H:%M}"


def _format_job_range(job: ExportJob, settings: WebSettings) -> str:
    start = settings.localize(job.start)
    end = settings.localize(job.end)
    if job.full_day:
        return f"{_format_date(start.date())} · Full day"
    if start.date() == end.date():
        return f"{_format_date(start.date())} · {start:%H:%M}\u2013{end:%H:%M}"
    return f"{_format_date(start.date())} · {start:%H:%M} \u2013 {_format_date(end.date())} · {end:%H:%M}"


def _format_date(value: date | None) -> str:
    return "None yet" if value is None else f"{value:%b} {value.day}, {value:%Y}"


def _job_status(job: ExportJob) -> str:
    if job.compress_percent is not None:
        return "Compressing"
    if job.status == "queued" and job.error:
        return "Queued — rate limited"
    labels = {
        "queued": "Queued",
        "running": "Exporting",
        "completed": "Ready",
        "failed": "Failed",
        "cancelled": "Cancelled",
    }
    return labels[job.status]


def _schedule_next_run(schedule: DailyAutomation, settings: WebSettings) -> str:
    if schedule.next_retry_at is not None:
        return _format_datetime(schedule.next_retry_at, settings)
    # Each automation keeps the timezone captured when it was created.
    timezone = ZoneInfo(schedule.timezone)
    tomorrow = local_day_bounds(datetime.now(timezone).date(), timezone)[1]
    return f"{tomorrow:%b} {tomorrow.day} at {tomorrow:%H:%M %Z}"


class _SessionStore:
    """Keep opaque browser sessions in server memory."""

    def __init__(self, lifetime_seconds: int) -> None:
        self._lifetime_seconds = lifetime_seconds
        self._sessions: dict[str, float] = {}

    def create(self) -> str:
        """Create and retain a new opaque session token."""
        self._prune()
        token = secrets.token_urlsafe(32)
        self._sessions[self._digest(token)] = monotonic() + self._lifetime_seconds
        return token

    def valid(self, token: str | None) -> bool:
        """Return whether a token exists and has not expired."""
        if not token:
            return False
        expires_at = self._sessions.get(self._digest(token))
        if expires_at is None:
            return False
        if expires_at <= monotonic():
            self.revoke(token)
            return False
        return True

    def revoke(self, token: str | None) -> None:
        """Remove a browser session if it exists."""
        if token:
            self._sessions.pop(self._digest(token), None)

    def _prune(self) -> None:
        now = monotonic()
        self._sessions = {digest: expires_at for digest, expires_at in self._sessions.items() if expires_at > now}

    @staticmethod
    def _digest(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()


class _LoginThrottle:
    """Apply a small per-client delay after repeated login failures."""

    def __init__(self) -> None:
        self._failures: dict[str, list[float]] = {}

    def retry_after(self, client: str) -> int:
        """Return seconds before another attempt, or zero when allowed."""
        failures = self._recent_failures(client)
        if len(failures) < LOGIN_FAILURE_LIMIT:
            return 0
        return max(round(LOGIN_FAILURE_WINDOW_SECONDS - (monotonic() - failures[0])), 1)

    def failed(self, client: str) -> None:
        """Record one rejected login."""
        failures = self._recent_failures(client)
        failures.append(monotonic())
        self._failures[client] = failures

    def clear(self, client: str) -> None:
        """Clear failures after a successful login."""
        self._failures.pop(client, None)

    def _recent_failures(self, client: str) -> list[float]:
        cutoff = monotonic() - LOGIN_FAILURE_WINDOW_SECONDS
        failures = [attempt for attempt in self._failures.get(client, []) if attempt > cutoff]
        self._failures[client] = failures
        return failures


def _safe_return_path(value: str | None) -> str:
    if not value or not value.startswith("/") or value.startswith("//"):
        return "/"
    parsed = urlsplit(value)
    return "/" if parsed.scheme or parsed.netloc else value


def _client_key(request: Request) -> str:
    return request.client.host if request.client is not None else "unknown"


def _is_same_origin(request: Request, trusted_hosts: frozenset[str]) -> bool:
    fetch_site = request.headers.get("Sec-Fetch-Site", "").casefold()
    if fetch_site == "same-origin":
        return True
    if fetch_site in {"cross-site", "same-site"}:
        return False
    origin = request.headers.get("Origin")
    if not origin:
        return True
    actual = _normalized_origin(origin)
    if actual is None or actual[1] not in trusted_hosts:
        return False
    expected = _origin_from_parts(request.url.scheme, request.headers.get("Host"))
    return actual == expected


def _normalized_origin(value: str) -> tuple[str, str, int | None] | None:
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    default_port = 80 if parsed.scheme == "http" else 443
    return parsed.scheme, parsed.hostname.casefold(), None if port in {None, default_port} else port


def _origin_from_parts(scheme: str, host: str | None) -> tuple[str, str, int | None] | None:
    if not scheme or not host:
        return None
    return _normalized_origin(f"{scheme}://{host}")


def _hostname(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parsed = urlsplit(f"//{value}")
        _ = parsed.port
    except ValueError:
        return None
    return parsed.hostname.casefold() if parsed.hostname else None


def _trusted_hosts(settings: WebSettings) -> frozenset[str]:
    hosts = {"localhost", "127.0.0.1", "::1"}
    hosts.update(filter(None, (_hostname(host) for host in settings.web_trusted_hosts)))
    configured_host = _hostname(settings.web_host)
    if configured_host is not None and configured_host not in {
        "0.0.0.0",  # noqa: S104 - wildcard bind value is intentionally excluded from trusted hosts
        "::",
    }:
        hosts.add(configured_host)
    return frozenset(hosts)


def _is_loopback_client(request: Request) -> bool:
    if request.client is None:
        return False
    return _is_loopback_host(request.client.host)


def _add_security_headers(response: Response) -> Response:
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' blob:; style-src 'self'; script-src 'self'; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    )
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    return response


def _form_values(form: ImmutableMultiDict[str, Any], name: str) -> list[str]:
    return [str(value) for value in form.getlist(name) if str(value)]


def _required_form_value(form: ImmutableMultiDict[str, Any], name: str, label: str) -> str:
    value = str(form.get(name, "")).strip()
    if not value:
        message = f"{label} is required."
        raise ValueError(message)
    return value


def _parse_local_datetime(raw: str, label: str, settings: WebSettings) -> datetime:
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError as exc:
        message = f"{label} must be a valid date and time."
        raise ValueError(message) from exc
    return settings.localize(parsed)


def _parse_export_range(form: ImmutableMultiDict[str, Any], settings: WebSettings) -> tuple[datetime, datetime, bool]:
    mode = str(form.get("range_mode", "full-day"))
    if mode == "full-day":
        raw = _required_form_value(form, "day", "Export date")
        try:
            selected_day = date.fromisoformat(raw)
        except ValueError as exc:
            message = "Export date must be a valid calendar date."
            raise ValueError(message) from exc
        start, end = settings.day_bounds(selected_day)
        now = settings.now().replace(microsecond=0)
        # A day still in progress must not take the filename a Daily Automation later checks for the whole day.
        return start, min(end, now), end <= now
    if mode != "exact":
        message = "Choose a full day or an exact time range."
        raise ValueError(message)
    start = _parse_local_datetime(_required_form_value(form, "start", "Start time"), "Start time", settings)
    end = _parse_local_datetime(_required_form_value(form, "end", "End time"), "End time", settings)
    return start, end, False


def _range_summary(form: ImmutableMultiDict[str, Any], settings: WebSettings) -> dict[str, object]:
    """Report elapsed seconds between the server-parsed boundaries, or why they are invalid."""
    try:
        start, end, _full_day = _parse_export_range(form, settings)
        elapsed = settings.validate_export_range(start, end).total_seconds()
    except ValueError as exc:
        return {"elapsed_seconds": None, "error": str(exc)}
    return {"elapsed_seconds": int(elapsed), "error": None}


def _filtered_history(
    jobs: list[ExportJob], settings: WebSettings, camera: str, day: str, status: str
) -> list[ExportJob]:
    """Return finished jobs, newest first, matching camera, overlapping day and status filters."""
    bounds = None
    with suppress(ValueError):
        bounds = settings.day_bounds(date.fromisoformat(day)) if day else None
    return [
        job
        for job in sorted(jobs, key=lambda item: item.created_at, reverse=True)
        if job.status in TERMINAL_JOB_STATUSES
        and (not camera or job.camera.id == camera)
        and (not status or job.status == status)
        and (bounds is None or (job.start < bounds[1] and job.end > bounds[0]))
    ]


def _parse_speed(form: ImmutableMultiDict[str, Any]) -> str:
    speed = str(form.get("speed", "600x"))
    if speed not in SPEED_TO_FPS:
        message = "Choose a supported timelapse speed."
        raise ValueError(message)
    return speed


def _parse_window(form: ImmutableMultiDict[str, Any]) -> tuple[str, str] | None:
    if form.get("window_mode") != "daytime":
        return None
    return (
        _required_form_value(form, "window_start", "Daily start time"),
        _required_form_value(form, "window_end", "Daily end time"),
    )


def _parse_date(form: ImmutableMultiDict[str, Any], name: str, label: str) -> date:
    try:
        return date.fromisoformat(_required_form_value(form, name, label))
    except ValueError as exc:
        message = f"{label} must be a valid calendar date."
        raise ValueError(message) from exc


def create_app(  # noqa: C901, PLR0915 - route construction stays together for dependency closure
    settings: WebSettings | None = None,
    *,
    state: WebState | None = None,
) -> FastAPI:
    """Build an application, allowing isolated state injection in tests."""
    configured_settings = settings or WebSettings.from_environment()
    web_state = state or WebState(configured_settings)
    shutdown_requested = asyncio.Event()
    session_seconds = configured_settings.web_session_hours * SECONDS_PER_HOUR
    sessions = _SessionStore(session_seconds)
    login_throttle = _LoginThrottle()
    trusted_hosts = _trusted_hosts(configured_settings)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if configured_settings.web_password is None and not _is_loopback_host(configured_settings.web_host):
            message = "TIMELAPSE_WEB_PASSWORD is required when the web server is accessible over the network."
            raise RuntimeError(message)
        await web_state.start()
        try:
            yield
        finally:
            await web_state.close()

    application = FastAPI(
        title="Chronoclip Web",
        summary="Create UniFi Protect timelapses from a local web interface.",
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    application.state.web = web_state
    application.state.sessions = sessions
    application.state.shutdown_requested = shutdown_requested
    application.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    templates = Jinja2Templates(directory=TEMPLATES_DIR)
    templates.env.filters["bytes"] = format_bytes
    templates.env.filters["datetime"] = lambda value: _format_datetime(value, configured_settings)
    templates.env.filters["date"] = _format_date
    templates.env.filters["job_range"] = lambda job: _format_job_range(job, configured_settings)
    templates.env.filters["job_status"] = _job_status
    templates.env.filters["next_run"] = lambda schedule: _schedule_next_run(schedule, configured_settings)
    templates.env.filters["add_days"] = lambda value, days: value + timedelta(days=days)
    templates.env.filters["local_today"] = lambda automation: datetime.now(ZoneInfo(automation.timezone)).date()
    templates.env.globals["chronoclip_version"] = __version__
    templates.env.globals["app_css_version"] = APP_CSS_VERSION
    templates.env.globals["app_js_version"] = APP_JS_VERSION

    @application.middleware("http")
    async def identify_and_log_requests(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        request_id = secrets.token_hex(8)
        request.state.request_id = request_id
        try:
            response = await call_next(request)
        except Exception:
            _LOGGER.exception(
                "Unhandled web request failure: request_id=%s method=%s path=%s",
                request_id,
                request.method,
                request.url.path,
            )
            return PlainTextResponse(
                f"Internal server error. Request ID: {request_id}",
                status_code=500,
                headers={"X-Request-ID": request_id},
            )
        response.headers["X-Request-ID"] = request_id
        return response

    @application.middleware("http")
    async def require_web_authentication(  # noqa: PLR0911 - ordered security exits keep the boundary explicit
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        if _hostname(request.headers.get("Host")) not in trusted_hosts:
            return _add_security_headers(PlainTextResponse("Untrusted host", status_code=400))
        if configured_settings.web_password is None and not _is_loopback_client(request):
            return _add_security_headers(PlainTextResponse("Passwordless access is local-only", status_code=403))
        public = request.url.path in {"/healthz", "/login"} or request.url.path.startswith("/static/")
        unsafe_request = request.method not in {"GET", "HEAD", "OPTIONS"}
        if unsafe_request and request.url.path != "/login" and not _is_same_origin(request, trusted_hosts):
            return _add_security_headers(PlainTextResponse("Cross-origin request rejected", status_code=403))
        if public or configured_settings.web_password is None:
            return _add_security_headers(await call_next(request))
        if not sessions.valid(request.cookies.get(SESSION_COOKIE)):
            login_url = "/login?next=%2F"
            if request.headers.get("HX-Request") == "true" or request.url.path.startswith("/api/"):
                return _add_security_headers(
                    PlainTextResponse("Login required", status_code=401, headers={"HX-Redirect": login_url})
                )
            return _add_security_headers(RedirectResponse(login_url, status_code=303))
        return _add_security_headers(await call_next(request))

    def message_response(
        request: Request,
        message: str,
        *,
        kind: str = "success",
        status_code: int = 200,
    ) -> HTMLResponse:
        return templates.TemplateResponse(
            request=request,
            name="partials/message.html",
            context={"message": message, "kind": kind},
            status_code=status_code,
        )

    def action_error(request: Request, error: Exception) -> HTMLResponse:
        status_code = next(code for error_type, code in ACTION_ERROR_STATUS.items() if isinstance(error, error_type))
        return message_response(request, str(error) or type(error).__name__, kind="error", status_code=status_code)

    def login_response(
        request: Request,
        *,
        next_path: str,
        error: str | None = None,
        status_code: int = 200,
    ) -> HTMLResponse:
        response = templates.TemplateResponse(
            request=request,
            name="login.html",
            context={
                "error": error,
                "next_path": next_path,
                "web_username": configured_settings.web_username,
            },
            status_code=status_code,
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @application.get("/login", response_class=HTMLResponse)
    async def login_page(request: Request, next_path: NEXT_QUERY = None) -> Response:
        destination = _safe_return_path(next_path)
        if configured_settings.web_password is None or sessions.valid(request.cookies.get(SESSION_COOKIE)):
            return RedirectResponse(destination, status_code=303)
        return login_response(request, next_path=destination)

    @application.post("/login", response_class=HTMLResponse)
    async def log_in(request: Request) -> Response:
        if configured_settings.web_password is None:
            return RedirectResponse("/", status_code=303)
        form = await request.form()
        destination = _safe_return_path(str(form.get("next", "/")))
        client = _client_key(request)
        retry_after = login_throttle.retry_after(client)
        if retry_after:
            message = f"Too many failed attempts. Try again in {retry_after} seconds."
            response = login_response(request, next_path=destination, error=message, status_code=429)
            response.headers["Retry-After"] = str(retry_after)
            return response
        username = str(form.get("username", ""))
        password = str(form.get("password", ""))
        username_valid = secrets.compare_digest(username.encode(), configured_settings.web_username.encode())
        password_valid = secrets.compare_digest(password.encode(), configured_settings.web_password.encode())
        valid = username_valid and password_valid
        if not valid:
            login_throttle.failed(client)
            return login_response(
                request,
                next_path=destination,
                error="The username or password is incorrect.",
                status_code=401,
            )
        login_throttle.clear(client)
        token = sessions.create()
        response = RedirectResponse(destination, status_code=303)
        response.set_cookie(
            SESSION_COOKIE,
            token,
            max_age=session_seconds,
            httponly=True,
            secure=configured_settings.web_cookie_secure or request.url.scheme == "https",
            samesite="strict",
            path="/",
        )
        return response

    @application.post("/logout")
    async def log_out(request: Request) -> Response:
        sessions.revoke(request.cookies.get(SESSION_COOKIE))
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(SESSION_COOKIE, path="/")
        return response

    @application.get("/", response_class=HTMLResponse)
    async def index(request: Request) -> Response:
        now = configured_settings.now()
        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context={
                "speeds": SPEED_TO_FPS,
                "timezone_name": configured_settings.timezone_name,
                "yesterday": (now.date() - timedelta(days=1)).isoformat(),
                "today": now.date().isoformat(),
                "week_ago": (now.date() - timedelta(days=7)).isoformat(),
                "video_fps": VIDEO_FPS,
                "authentication_enabled": configured_settings.web_password is not None,
                "web_username": configured_settings.web_username,
            },
        )

    @application.get("/healthz")
    async def health() -> dict[str, object]:
        return {
            "status": "healthy",
            "connection_configured": configured_settings.connection_ready,
            "active_jobs": sum(not job.terminal for job in web_state.jobs.values()),
        }

    @application.get("/partials/status", response_class=HTMLResponse)
    async def connection_status(request: Request) -> Response:
        active_jobs = sum(not job.terminal for job in web_state.jobs.values())
        storage = await asyncio.to_thread(_storage_info, configured_settings.output_dir)
        return templates.TemplateResponse(
            request=request,
            name="partials/status.html",
            context={"settings": configured_settings, "active_jobs": active_jobs, "storage": storage},
        )

    @application.get("/partials/cameras", response_class=HTMLResponse)
    async def cameras(
        request: Request,
        refresh: Annotated[bool, Query()] = False,  # noqa: FBT002 - boolean query parameter
    ) -> Response:
        camera_error = None
        status_code = 200
        loaded_cameras = []
        try:
            loaded_cameras = await web_state.cameras(refresh=refresh)
        except OperationTimeoutError as exc:
            camera_error = str(exc)
            status_code = 504
        except ChronoclipError as exc:
            camera_error = str(exc) or type(exc).__name__
            status_code = 502
        except ValueError as exc:
            camera_error = str(exc)
            status_code = 400
        return templates.TemplateResponse(
            request=request,
            name="partials/cameras.html",
            context={"cameras": loaded_cameras, "camera_error": camera_error},
            status_code=status_code,
        )

    @application.get("/partials/jobs", response_class=HTMLResponse)
    async def jobs(
        request: Request,
        camera: Annotated[str, Query(max_length=200)] = "",
        day: Annotated[str, Query(max_length=10)] = "",
        status: Annotated[str, Query(max_length=10)] = "",
        selected_file: Annotated[str, Query(max_length=255)] = "",
    ) -> Response:
        all_jobs = list(web_state.jobs.values())
        cameras = {job.camera.id: job.camera.name for job in all_jobs if job.terminal}
        if camera not in cameras:
            camera = ""  # The camera's last export is gone, so the dropdown can no longer show this filter.
        history = _filtered_history(all_jobs, configured_settings, camera, day, status)
        playable = [job.id for job in all_jobs if job.status == "completed"]
        if selected_file and await web_state.unlisted_export_path(selected_file) is not None:
            playable.append(f"file:{selected_file}")
        return templates.TemplateResponse(
            request=request,
            name="partials/jobs.html",
            context={
                "jobs": history,
                "filtered": bool(camera or day or status),
                "history_cameras": sorted(cameras.items(), key=lambda item: item[1].casefold()),
                "selected_camera": camera,
                "playable": playable,
            },
        )

    @application.get("/partials/older-exports", response_class=HTMLResponse)
    async def older_exports(request: Request, page: Annotated[int, Query(ge=1)] = 1) -> Response:
        files = await web_state.unlisted_exports()
        last_page = max(1, (len(files) + ARCHIVE_PAGE_SIZE - 1) // ARCHIVE_PAGE_SIZE)
        page = min(page, last_page)
        start = (page - 1) * ARCHIVE_PAGE_SIZE
        return templates.TemplateResponse(
            request=request,
            name="partials/older_exports.html",
            context={"files": files[start : start + ARCHIVE_PAGE_SIZE], "page": page, "last_page": last_page},
        )

    @application.get("/partials/activity", response_class=HTMLResponse)
    async def activity(request: Request) -> Response:
        # Active jobs only, so progress refreshes never scan the export directory.
        ordered = sorted(web_state.jobs.values(), key=lambda job: job.created_at)
        active = [job for job in ordered if not job.terminal]
        active.sort(key=lambda job: job.status != "running")
        cutoff = configured_settings.now() - timedelta(seconds=RECENTLY_FINISHED_SECONDS)
        # Whoever cancelled an export already got a confirmation, so only results are announced.
        finished = [
            job
            for job in ordered
            if job.status in {"completed", "failed"} and job.finished_at and job.finished_at >= cutoff
        ]
        return templates.TemplateResponse(
            request=request,
            name="partials/activity.html",
            context={"active": active, "finished": finished},
        )

    @application.get("/partials/storage", response_class=HTMLResponse)
    async def export_storage(request: Request) -> Response:
        return templates.TemplateResponse(
            request=request,
            name="partials/storage.html",
            context={
                "used_bytes": await web_state.export_storage_bytes(),
                "quota_bytes": configured_settings.storage_quota_bytes,
            },
        )

    @application.get("/api/range")
    async def range_summary(request: Request) -> dict[str, object]:
        return _range_summary(request.query_params, configured_settings)

    @application.get("/partials/automations", response_class=HTMLResponse)
    async def automations(request: Request) -> Response:
        ordered_automations = sorted(web_state.automations.values(), key=lambda item: item.created_at, reverse=True)
        ordered_automations.sort(key=lambda item: item.status != "paused")
        return templates.TemplateResponse(
            request=request,
            name="partials/automations.html",
            context={"automations": ordered_automations},
        )

    @application.post("/actions/export", response_class=HTMLResponse)
    async def create_export(request: Request) -> Response:
        try:
            form = await request.form()
            camera_ids = _form_values(form, "camera_ids")
            start, end, full_day = _parse_export_range(form, configured_settings)
            speed = _parse_speed(form)
            created = await web_state.create_jobs(camera_ids, start, end, speed, full_day=full_day)
        except ACTION_ERRORS as exc:
            return action_error(request, exc)
        noun = "export" if len(created) == 1 else "exports"
        return message_response(request, f"Started {len(created)} {noun}.")

    @application.post("/actions/automations", response_class=HTMLResponse)
    async def create_daily_automation(request: Request) -> Response:
        try:
            form = await request.form()
            name = _required_form_value(form, "automation_name", "Automation name")
            camera_ids = _form_values(form, "camera_ids")
            speed = _parse_speed(form)
            automation = await web_state.create_automation(name, camera_ids, speed, window=_parse_window(form))
        except ACTION_ERRORS as exc:
            return action_error(request, exc)
        count = len(automation.cameras)
        noun = "camera" if count == 1 else "cameras"
        return message_response(request, f"Created Daily Automation for {count} {noun}.")

    @application.post("/actions/jobs/{job_id}/cancel", response_class=HTMLResponse)
    async def cancel_job(request: Request, job_id: JOB_ID) -> Response:
        try:
            status = await web_state.cancel_job(job_id)
        except ValueError as exc:
            return message_response(request, str(exc), kind="error", status_code=404)
        if status == "completed":
            return message_response(request, "This export finished before it could be cancelled. Its MP4 was kept.")
        return message_response(request, "Export cancelled.")

    @application.delete("/actions/jobs/{job_id}", response_class=HTMLResponse)
    async def remove_job(request: Request, job_id: JOB_ID) -> Response:
        if job_id in web_state.jobs and not web_state.jobs[job_id].terminal:
            return message_response(request, "Cancel this export before deleting it.", kind="error", status_code=409)
        try:
            await web_state.remove_job(job_id)
        except ValueError as exc:
            return message_response(request, str(exc), kind="error", status_code=404)
        return message_response(request, "Export deleted.")

    @application.delete("/actions/files/{name}", response_class=HTMLResponse)
    async def delete_unlisted_export(request: Request, name: str) -> Response:
        try:
            await web_state.remove_unlisted_export(name)
        except ValueError as exc:
            return message_response(request, str(exc), kind="error", status_code=404)
        return message_response(request, "Export deleted.")

    @application.post("/actions/files/{name}/keep", response_class=HTMLResponse)
    async def keep_export(request: Request, name: str) -> Response:
        try:
            await web_state.keep_export(name, keep=True)
        except ValueError as exc:
            return message_response(request, str(exc), kind="error", status_code=404)
        return message_response(request, "Kept. Retention will not delete this export.")

    @application.delete("/actions/files/{name}/keep", response_class=HTMLResponse)
    async def stop_keeping_export(request: Request, name: str) -> Response:
        try:
            await web_state.keep_export(name, keep=False)
        except ValueError as exc:
            return message_response(request, str(exc), kind="error", status_code=404)
        return message_response(request, "No longer kept. Retention applies to this export again.")

    @application.post("/actions/alerts/test", response_class=HTMLResponse)
    async def test_alert(request: Request) -> Response:
        if not configured_settings.webhook_url:
            return message_response(request, "Set TIMELAPSE_WEBHOOK_URL first.", kind="error", status_code=400)
        try:
            await send_alert(configured_settings.webhook_url, "This is a test alert from Chronoclip.")
        except ChronoclipError as exc:
            return action_error(request, exc)
        return message_response(request, "Test alert sent.")

    @application.get("/partials/long-term", response_class=HTMLResponse)
    async def long_term(request: Request) -> Response:
        return templates.TemplateResponse(
            request=request,
            name="partials/long_term.html",
            context={"summaries": await asyncio.to_thread(web_state.long_term.summaries), "video_fps": VIDEO_FPS},
        )

    @application.get("/long-term/{timelapse_id}/frame")
    async def latest_frame(timelapse_id: str) -> Response:
        frames = web_state.long_term.frames(timelapse_id) if timelapse_id in web_state.long_term.items else []
        if not frames:
            return PlainTextResponse("No frames saved yet.", status_code=404)
        return FileResponse(frames[-1], media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})

    @application.post("/actions/long-term", response_class=HTMLResponse)
    async def create_long_term(request: Request) -> Response:
        try:
            form = await request.form()
            await web_state.create_long_term(
                _required_form_value(form, "name", "Name"),
                _required_form_value(form, "camera_id", "Camera"),
                _required_form_value(form, "times", "Times"),
                _parse_date(form, "start_day", "First day"),
            )
        except ACTION_ERRORS as exc:
            return action_error(request, exc)
        return message_response(request, "Long-term timelapse created.")

    @application.post("/actions/long-term/{timelapse_id}/build", response_class=HTMLResponse)
    async def build_long_term(request: Request, timelapse_id: str) -> Response:
        try:
            form = await request.form()
            first, last = _parse_date(form, "first_day", "First day"), _parse_date(form, "last_day", "Last day")
            await web_state.build_long_term(timelapse_id, first, last, int(str(form.get("fps", VIDEO_FPS[1]))))
        except ACTION_ERRORS as exc:
            return action_error(request, exc)
        return message_response(request, "Building the video.")

    @application.post("/actions/long-term/{timelapse_id}/{action}", response_class=HTMLResponse)
    async def retry_long_term(request: Request, timelapse_id: str, action: Literal["retry", "skip"]) -> Response:
        try:
            web_state.long_term.retry(timelapse_id, skip_day=action == "skip")
        except ValueError as exc:
            return message_response(request, str(exc), kind="error", status_code=400)
        return message_response(request, "Day skipped." if action == "skip" else "Trying again.")

    @application.delete("/actions/long-term/{timelapse_id}", response_class=HTMLResponse)
    async def remove_long_term(request: Request, timelapse_id: str) -> Response:
        try:
            await web_state.long_term.remove(timelapse_id)
        except ValueError as exc:
            return message_response(request, str(exc), kind="error", status_code=404)
        return message_response(request, "Long-term timelapse and its saved frames deleted. Its videos were kept.")

    @application.post("/actions/jobs/{job_id}/retry", response_class=HTMLResponse)
    async def retry_job(request: Request, job_id: JOB_ID) -> Response:
        try:
            await web_state.retry_job(job_id)
        except ACTION_ERRORS as exc:
            return action_error(request, exc)
        return message_response(request, "Export queued again.")

    @application.get("/partials/automations/{automation_id}/edit", response_class=HTMLResponse)
    async def edit_automation_form(request: Request, automation_id: SCHEDULE_ID) -> Response:
        automation = web_state.automations.get(automation_id)
        if automation is None:
            response = message_response(request, "Daily Automation not found.", kind="error", status_code=404)
            response.headers["HX-Retarget"] = "#notifications"
            return response
        return templates.TemplateResponse(
            request=request,
            name="partials/automation_edit.html",
            context={"automation": automation, "cameras": await web_state.editable_cameras(automation)},
        )

    @application.post("/actions/automations/{automation_id}/edit", response_class=HTMLResponse)
    async def edit_automation(request: Request, automation_id: SCHEDULE_ID) -> Response:
        try:
            form = await request.form()
            name = _required_form_value(form, "automation_name", "Automation name")
            await web_state.edit_automation(automation_id, name, _form_values(form, "camera_ids"))
        except ValueError as exc:
            return message_response(request, str(exc), kind="error", status_code=400)
        return message_response(request, "Daily Automation updated.")

    @application.post("/actions/automations/{automation_id}/resume", response_class=HTMLResponse)
    async def resume_automation(request: Request, automation_id: SCHEDULE_ID) -> Response:
        try:
            await web_state.resume_automation(automation_id)
        except ValueError as exc:
            return message_response(request, str(exc), kind="error", status_code=400)
        return message_response(request, "Daily Automation started.")

    @application.post("/actions/automations/{automation_id}/skip", response_class=HTMLResponse)
    async def skip_automation_days(request: Request, automation_id: SCHEDULE_ID) -> Response:
        try:
            form = await request.form()
            resume_day = date.fromisoformat(_required_form_value(form, "resume_day", "Resume date"))
            automation = await web_state.skip_automation_days(automation_id, resume_day)
        except ValueError as exc:
            return message_response(request, str(exc), kind="error", status_code=400)
        return message_response(request, f"Daily Automation resumed from {_format_date(automation.next_day)}.")

    @application.post("/actions/automations/{automation_id}/stop", response_class=HTMLResponse)
    async def stop_automation(request: Request, automation_id: SCHEDULE_ID) -> Response:
        try:
            await web_state.stop_automation(automation_id)
        except ValueError as exc:
            return message_response(request, str(exc), kind="error", status_code=404)
        return message_response(request, "Daily Automation stopped.")

    @application.delete("/actions/automations/{automation_id}", response_class=HTMLResponse)
    async def remove_automation(request: Request, automation_id: SCHEDULE_ID) -> Response:
        try:
            await web_state.remove_automation(automation_id)
        except ValueError as exc:
            return message_response(request, str(exc), kind="error", status_code=404)
        return message_response(request, "Daily Automation removed. Existing artifacts were kept.")

    @application.get("/api/thumbnails/{camera_id}")
    async def thumbnail(camera_id: str, timestamp: TIMESTAMP_QUERY) -> Response:
        try:
            requested_time = _parse_local_datetime(timestamp, "Preview time", configured_settings)
            result = await web_state.thumbnail(camera_id, requested_time)
        except OperationTimeoutError as exc:
            return PlainTextResponse(str(exc), status_code=504)
        except ChronoclipError as exc:
            return PlainTextResponse(str(exc), status_code=502)
        except ValueError as exc:
            return PlainTextResponse(str(exc), status_code=400)
        return Response(
            content=result.image,
            media_type="image/jpeg",
            headers={"X-Chronoclip-Thumbnail-Source": result.source, "Cache-Control": "no-store"},
        )

    @application.get("/api/events")
    async def events(request: Request) -> StreamingResponse:
        async def stream() -> AsyncIterator[str]:
            last_version = last_list_version = -1
            idle_ticks = 0
            while not shutdown_requested.is_set() and not await request.is_disconnected():
                if web_state.version != last_version:
                    # "state" means lists or statuses changed; "progress" means only byte counts moved.
                    kind = "state" if web_state.list_version != last_list_version else "progress"
                    last_version, last_list_version = web_state.version, web_state.list_version
                    idle_ticks = 0
                    yield f"event: {kind}\ndata: {last_version}\n\n"
                elif idle_ticks >= SSE_KEEPALIVE_TICKS:
                    idle_ticks = 0
                    yield ": keep-alive\n\n"
                with suppress(TimeoutError):
                    await asyncio.wait_for(shutdown_requested.wait(), timeout=0.5)
                idle_ticks += 1

        # nginx buffers responses by default, which would hold live updates back.
        headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
        return StreamingResponse(stream(), media_type="text/event-stream", headers=headers)

    def export_file(job_id: str, *, attachment: bool) -> Response:
        job = web_state.jobs.get(job_id)
        if job is None or job.status != "completed" or not job.output.is_file():
            return PlainTextResponse("Export is not available.", status_code=404)
        return FileResponse(job.output, media_type="video/mp4", filename=job.output.name if attachment else None)

    async def unlisted_file(name: str, *, attachment: bool) -> Response:
        path = await web_state.unlisted_export_path(name)
        if path is None:
            return PlainTextResponse("Export is not available.", status_code=404)
        return FileResponse(path, media_type="video/mp4", filename=name if attachment else None)

    @application.get("/files/{name}")
    async def download_unlisted_export(name: str) -> Response:
        return await unlisted_file(name, attachment=True)

    @application.get("/files/{name}/play")
    async def play_unlisted_export(name: str) -> Response:
        return await unlisted_file(name, attachment=False)

    @application.get("/exports/{job_id}")
    async def download_export(job_id: JOB_ID) -> Response:
        return export_file(job_id, attachment=True)

    @application.get("/exports/{job_id}/thumbnail")
    async def export_thumbnail(job_id: JOB_ID) -> Response:
        try:
            image = await web_state.job_thumbnail(job_id)
        except OperationTimeoutError as exc:
            return PlainTextResponse(str(exc), status_code=504, headers={"Cache-Control": "no-store"})
        except ChronoclipError as exc:
            return PlainTextResponse(str(exc), status_code=502, headers={"Cache-Control": "no-store"})
        if image is None:
            return PlainTextResponse(
                "No thumbnail for this export.", status_code=404, headers={"Cache-Control": "no-store"}
            )
        return Response(content=image, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})

    @application.get("/exports/{job_id}/play")
    async def play_export(job_id: JOB_ID) -> Response:
        return export_file(job_id, attachment=False)

    return application


app = create_app()


def main() -> None:
    """Run the web server using environment-backed host and port settings."""
    settings = WebSettings.from_environment()
    host = settings.web_host
    if not _is_loopback_host(host) and settings.web_password is None:
        message = "TIMELAPSE_WEB_PASSWORD is required when the web server is accessible over the network."
        raise SystemExit(message)
    config = uvicorn.Config(
        "chronoclip.web:app",
        host=host,
        port=_environment_port(),
        proxy_headers=True,
        timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_SECONDS,
    )
    with suppress(KeyboardInterrupt):
        _ShutdownAwareServer(config, app.state.shutdown_requested).run()


def _environment_port() -> int:
    try:
        return int(os.environ.get("TIMELAPSE_WEB_PORT", "8000"))
    except ValueError:
        return 8000


def _is_loopback_host(host: str) -> bool:
    if host.casefold() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


if __name__ == "__main__":
    main()
