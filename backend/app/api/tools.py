from fastapi import APIRouter

from app.runtime.capabilities import TOOL_USE
from app.tools.catalog import CATALOG

router = APIRouter()


@router.get("/tools")
def tools():
    return [
        {"name": spec.name, "description": spec.description, "requires": TOOL_USE}  # every tool is offered on every model
        for spec in CATALOG
    ]
