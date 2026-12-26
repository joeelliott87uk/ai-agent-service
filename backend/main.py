import asyncio
import logging
from contextlib import asynccontextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path

from fastapi import Depends, FastAPI, Request

from app.api.agents import router as agents_router
from app.api.auth import router as auth_router
from app.api.bench import router as bench_router
from app.api.media_files import router as media_router
from app.auth.deps import require_user
from app.auth.sessions import off
from app.auth.users import prepare_accounts
from app.api.approvals import router as approvals_router
from app.api.changes import router as changes_router
from app.api.chat import router as chat_router
from app.api.conversations import router as conversations_router
from app.api.costs import router as costs_router
from app.api.headshots import router as headshots_router
from app.api.files import router as files_router
from app.api.folders import router as folders_router
from app.api.feedback import router as feedback_router
from app.api.forks import router as forks_router
from app.api.reasoning import router as reasoning_router
from app.api.health import router as health_router
from app.api.jobs import router as jobs_router
from app.api.models import router as models_router
from app.api.notes import router as notes_router
from app.api.permissions import router as permissions_router
from app.api.projects import router as projects_router
from app.api.runs import router as runs_router
from app.api.panel import router as panel_router
from app.api.secrets import router as secrets_router
from app.api.servers import router as servers_router
from app.api.mcp import router as mcp_router
from app.api.git_host import router as git_host_router
from app.api.git_panel import router as git_panel_router
from app.api.databases import router as databases_router
from app.api.debug import router as debug_router
from app.api.api_requests import router as api_requests_router
from app.runtime import debug
from app.api.inline import router as inline_router
from app.api.intel import router as intel_router
from app.api.outside import router as outside_router
from app.runtime import outside
from app.api.settings import router as settings_router
from app.api.stream import router as stream_router
from app.api.terminals import router as terminals_router
from app.api.tools import router as tools_router
from app.api.workflows import router as workflows_router
from app.media.cleanup import remove_orphan_headshots
from app.api.auto_resume import auto_resume_loop
from app.runtime.currency import currency_refresh_loop
from app.runtime.pricing import price_refresh_loop
from app.persistence.database import SessionLocal, init_db
from app.runtime import locks, terminals
from app.runtime.approvals import lapse_waiting
from app.runtime.checkpoints import prune, recover_interrupted, resumable_boards
from app.runtime.team import sweep, unfinished_copies
from app.tools.file_tools import WORKSPACE
from app.providers.registry import load_models
from app.tools import browser_tools, dev_server


def keep_a_log():
    """Writes what the server logs to a file as well as its window: backend/logs/server.log, and the one before it when
    that fills. A failure is then there to be read afterwards, by the owner or by whoever is helping them."""
    try:
        folder = Path(__file__).parent / "logs"
        folder.mkdir(exist_ok=True)
        kept = RotatingFileHandler(folder / "server.log", maxBytes=2_000_000, backupCount=1, encoding="utf-8")
        kept.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        kept.set_name("server-log-file")

        for name in ("uvicorn.error", "app"):
            logger = logging.getLogger(name)

            if not any(handler.get_name() == "server-log-file" for handler in logger.handlers):
                logger.addHandler(kept)
    except OSError:
        pass  # a log that cannot be written must not stop the server


@asynccontextmanager
async def lifespan(app):
    keep_a_log()
    init_db()

    with SessionLocal() as session:
        prepare_accounts(session)

    with SessionLocal() as session:
        locks.load(session)  # what the owner has locked in each project, before any agent can touch a file

    if browser_tools.missing():
        print("WARNING: screenshots will not work, so agents cannot look at pages. Run: python -m pip install playwright, then python -m playwright install chromium")

    with SessionLocal() as session:
        removed = remove_orphan_headshots(session)

    if removed:
        print(f"Removed {removed} orphaned headshot file(s).")

    with SessionLocal() as session:
        interrupted = recover_interrupted(session)
        lapse_waiting(session)  # their runs were cut off with them, and ask again when they are carried on
        prune(session)
        carried = unfinished_copies(resumable_boards(session))  # parts a paused run can still carry on with keep their copies

    if interrupted:
        print(f"Paused {interrupted} run(s) that the last shutdown cut off. They can be resumed.")

    sweep(WORKSPACE / "agents", keep=carried)  # builders' copies that no run can use any more

    asyncio.get_running_loop().run_in_executor(None, dev_server.sweep)  # servers an earlier process left running, which nothing would ever stop
    warm = asyncio.create_task(load_models())
    resumer = asyncio.create_task(auto_resume_loop())
    prices = asyncio.create_task(price_refresh_loop())
    rates = asyncio.create_task(currency_refresh_loop())

    yield

    terminals.close_all()  # the owner's shells end with the server, and so does whatever they were running
    debug.close_all()  # and so does anything being debugged
    warm.cancel()
    resumer.cancel()
    prices.cancel()
    rates.cancel()


DOCS = not off("DOCS")  # DOCS=off hides /docs and /openapi.json, which list every route, once the service is on a server

# Every route needs a signed-in user. The few that do not are listed in app/auth/deps.py, so a route added later is private by default
def note_own_address(request: Request):
    """Notes where this server listens, from each request that reaches it, for the tools on this computer that are told
    to call it back."""
    port = (request.scope.get("server") or (None, None))[1]

    if port:
        outside.BASE["address"] = f"http://127.0.0.1:{port}"


app = FastAPI(
    title="AI Agent Service", version="0.1.0", lifespan=lifespan, dependencies=[Depends(require_user), Depends(note_own_address)],
    docs_url="/docs" if DOCS else None, redoc_url="/redoc" if DOCS else None, openapi_url="/openapi.json" if DOCS else None,
)
app.include_router(auth_router)
app.include_router(media_router)
app.include_router(agents_router)
app.include_router(approvals_router)
app.include_router(bench_router)
app.include_router(chat_router)
app.include_router(conversations_router)
app.include_router(costs_router)
app.include_router(files_router)
app.include_router(folders_router)
app.include_router(feedback_router)
app.include_router(forks_router)
app.include_router(reasoning_router)
app.include_router(headshots_router)
app.include_router(health_router)
app.include_router(models_router)
app.include_router(notes_router)
app.include_router(jobs_router)
app.include_router(permissions_router)
app.include_router(projects_router)
app.include_router(changes_router)
app.include_router(runs_router)
app.include_router(panel_router)
app.include_router(secrets_router)
app.include_router(servers_router)
app.include_router(mcp_router)
app.include_router(settings_router)
app.include_router(stream_router)
app.include_router(git_host_router)
app.include_router(git_panel_router)
app.include_router(databases_router)
app.include_router(debug_router)
app.include_router(api_requests_router)
app.include_router(inline_router)
app.include_router(intel_router)
app.include_router(outside_router)
app.include_router(terminals_router)
app.include_router(tools_router)
app.include_router(workflows_router)
# /media is served by app/api/media_files.py, which checks the sign-in
