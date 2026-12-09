from fastapi import APIRouter

from app.tools.catalog import CATALOG

router = APIRouter()


@router.get("/tools")
def tools():
    return [
        {"name": spec.name, "description": spec.description, "requires": spec.requires}
        for spec in CATALOG
    ]
