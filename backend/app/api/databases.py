"""A project's databases, as the Code window reaches them. They hold the owner's own data, and a query can change it,
so only this app's own pages get here."""
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.projects import project_for
from app.api.terminals import from_this_app
from app.auth.deps import current_user
from app.persistence.database import get_session
from app.runtime import databases
from app.runtime.servers import Refused

router = APIRouter(dependencies=[Depends(from_this_app)])


class Keyed(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=400)  # the database


class Connection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    url: str = Field(min_length=1, max_length=2000)  # its address. A password of *** means the one already kept


class Connections(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connections: list[Connection] = Field(max_length=databases.MOST_OWN)  # the whole list


class SavedQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    key: str = Field(max_length=400)  # the database it was written for
    sql: str = Field(min_length=1, max_length=20000)


class SavedQueries(BaseModel):
    model_config = ConfigDict(extra="forbid")

    queries: list[SavedQuery] = Field(max_length=databases.MOST_QUERIES)  # the whole list


class RowsRequest(Keyed):
    table: str = Field(min_length=1, max_length=200)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=100, ge=1, le=databases.MOST_ROWS)
    order: str | None = Field(default=None, max_length=200)  # the column to put them in order of
    descending: bool = False
    column: str | None = Field(default=None, max_length=200)  # the column `contains` is looked for in. Any column when left out
    contains: str | None = Field(default=None, max_length=500)


class QueryRequest(Keyed):
    sql: str = Field(min_length=1, max_length=20000)
    sure: bool = False  # a query that changes something is only run when this is set: the second press
    limit: int = Field(default=databases.MOST_ROWS, ge=1, le=databases.MOST_EXPORT)


class RowChange(Keyed):
    table: str = Field(min_length=1, max_length=200)
    where: dict[str, Any]  # the row's key: every column of it
    values: dict[str, Any] | None = None  # the new values by column. Left out, the row is deleted
    sure: bool = False


class RowAdd(Keyed):
    table: str = Field(min_length=1, max_length=200)
    values: dict[str, Any]  # by column. One left out gets the table's own default
    sure: bool = False


def done(work):
    try:
        return work()
    except LookupError:
        raise HTTPException(status_code=404, detail="Database not found")
    except databases.NeedsSure as error:
        raise HTTPException(status_code=409, detail=str(error))
    except Refused as error:
        raise HTTPException(status_code=422, detail=str(error))


@router.get("/projects/{project_id}/databases")
def list_databases(project_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    """The project's databases, with any password hidden, and the owner's saved queries."""
    return databases.listing(project_for(session, project_id, user))


@router.put("/projects/{project_id}/databases/own")
def set_own_databases(project_id: uuid.UUID, body: Connections, session: Session = Depends(get_session), user=Depends(current_user)):
    project = project_for(session, project_id, user)

    done(lambda: databases.set_own(session, project, [connection.model_dump() for connection in body.connections]))

    return databases.listing(project)


@router.put("/projects/{project_id}/databases/queries")
def set_saved_queries(project_id: uuid.UUID, body: SavedQueries, session: Session = Depends(get_session), user=Depends(current_user)):
    project = project_for(session, project_id, user)

    done(lambda: databases.set_queries(session, project, [query.model_dump() for query in body.queries]))

    return databases.listing(project)


@router.post("/projects/{project_id}/databases/tables")
def list_tables(project_id: uuid.UUID, body: Keyed, session: Session = Depends(get_session), user=Depends(current_user)):
    project = project_for(session, project_id, user)

    return done(lambda: databases.tables(project, body.key))


@router.post("/projects/{project_id}/databases/rows")
def list_rows(project_id: uuid.UUID, body: RowsRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    project = project_for(session, project_id, user)

    return done(lambda: databases.rows(project, body.key, body.table, body.offset, body.limit, body.order, body.descending, body.column, body.contains))


@router.post("/projects/{project_id}/databases/query")
def run_query(project_id: uuid.UUID, body: QueryRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    """Runs one query. A query that would change something answers 409 until it is sent again with sure set."""
    project = project_for(session, project_id, user)

    return done(lambda: databases.query(project, body.key, body.sql, body.sure, body.limit))


@router.post("/projects/{project_id}/databases/row")
def change_row(project_id: uuid.UUID, body: RowChange, session: Session = Depends(get_session), user=Depends(current_user)):
    """Changes or deletes one row, named by its key. Answers 409 until it is sent again with sure set."""
    project = project_for(session, project_id, user)

    return done(lambda: databases.change_row(project, body.key, body.table, body.where, body.values, body.sure))


@router.post("/projects/{project_id}/databases/row/add")
def add_row(project_id: uuid.UUID, body: RowAdd, session: Session = Depends(get_session), user=Depends(current_user)):
    """Adds one row. Answers 409 until it is sent again with sure set."""
    project = project_for(session, project_id, user)

    return done(lambda: databases.add_row(project, body.key, body.table, body.values, body.sure))
