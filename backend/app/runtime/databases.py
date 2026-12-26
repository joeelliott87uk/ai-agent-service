"""A project's databases, looked into from the Code window: its tables, their rows, and queries.

A database is found the way a project's servers are, by its files: an address in a .env file, or a SQLite file in the
project. The owner adds others by their address. A kind of database is a row in KINDS: the driver it is reached with
and how it is told to refuse changes. Adding a kind is adding a row.

Two rules hold everywhere here. A password never leaves the server: every address shown has it hidden. And nothing is
changed without being asked for twice: a query that is not plainly a read is refused until it comes back marked as
meant, and a read is run with the database itself told to refuse changes, so a query that only looks like a read
cannot change anything either.
"""

import datetime
import decimal
import re
import time
from pathlib import Path

from sqlalchemy import MetaData, String, Table, cast, create_engine, func, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, NoSuchModuleError, NoSuchTableError, SQLAlchemyError
from sqlalchemy.pool import NullPool

from app.runtime.servers import Refused, places

MOST_OWN = 20
MOST_QUERIES = 100
MOST_ROWS = 500  # how many rows one answer shows
MOST_EXPORT = 50000  # how many a query hands over to be saved as a file
AGENT_ROWS = 50  # how many an agent is given
CELL_CHARS = 2000  # how much of one value is shown
CONNECT_SECONDS = 8
SQLITE_ENDS = (".db", ".sqlite", ".sqlite3")
ENV_FILES = (".env", ".env.local", ".env.development")
ENV_NAME = re.compile(r"(DATABASE|DB|SQLALCHEMY|POSTGRES|MYSQL).*(URL|URI|DSN)$", re.IGNORECASE)
HIDDEN = "***"  # what a password is shown as, and what is sent back to mean "the one you have"

# How each kind is reached and how it is told to refuse changes. before runs on its own, ahead of the transaction, and
# first runs as the first thing in it
KINDS = {
    "sqlite": {"title": "SQLite", "driver": "sqlite", "before": ("PRAGMA query_only = ON",), "first": ()},
    "mysql": {"title": "MySQL", "driver": "mysql+pymysql", "before": ("SET SESSION TRANSACTION READ ONLY",), "first": ()},
    "mariadb": {"title": "MariaDB", "driver": "mysql+pymysql", "before": ("SET SESSION TRANSACTION READ ONLY",), "first": ()},
    "postgresql": {"title": "PostgreSQL", "driver": "postgresql+psycopg", "before": (), "first": ("SET TRANSACTION READ ONLY",)},
}
KINDS["postgres"] = KINDS["postgresql"]

READS = {"select", "show", "explain", "describe", "desc", "pragma", "with", "values", "table"}  # how a query that only reads starts
CHANGES = re.compile(r"\b(insert|update|delete|merge|drop|alter|create|truncate|into)\b", re.IGNORECASE)  # what a query that starts like a read can still change with
COMMENTS = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)
QUOTED = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|`[^`]*`")


class NeedsSure(Exception):
    """A query that would change something, which has not been asked for twice yet."""


def kind_of(url):
    return KINDS.get(url.get_backend_name()) or KINDS.get(url.drivername.split("+")[0])


def read(address, folder=None):
    """An address as SQLAlchemy takes it, with this app's own driver for its kind, or Refused. A SQLite file written as
    a path from its folder is found from that folder."""
    try:
        url = make_url(address.strip())
    except (ArgumentError, ValueError, AttributeError):
        raise Refused("That is not the address of a database. One looks like mysql://user:password@host/name or sqlite:///path/to/file.db.")

    kind = kind_of(url)

    if kind is None:
        raise Refused(f"{url.drivername.split('+')[0]} is not a kind of database that can be opened here yet. SQLite, MySQL and PostgreSQL can.")

    url = url.set(drivername=kind["driver"])

    if kind is KINDS["sqlite"] and url.database and url.database != ":memory:" and folder is not None and not Path(url.database).is_absolute():
        url = url.set(database=str((Path(folder) / url.database).resolve()))

    return url


def shown_address(url):
    return url.render_as_string(hide_password=True)


def env_addresses(folder):
    """The database addresses a folder's .env files give, by the name each is given under."""
    found = {}

    for file in ENV_FILES:
        try:
            lines = (folder / file).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue

        for line in lines:
            name, equals, value = line.strip().removeprefix("export ").partition("=")
            value = value.strip().strip("'\"")

            if equals and ENV_NAME.search(name.strip()) and "://" in value and name.strip() not in found:
                found[name.strip()] = value

    return found


def found_in(project):
    """Every database the project has: the ones its .env files name, the SQLite files in it, then the owner's own. Each
    comes with its address for use here, which is never handed on."""
    top = Path(project.path)
    found, seen = [], set()

    def add(key, name, url, own=False):
        if (url.drivername, url.host, url.port, url.database) in seen and not own:
            return

        seen.add((url.drivername, url.host, url.port, url.database))
        found.append({"key": key, "name": name, "kind": kind_of(url)["title"], "address": shown_address(url), "own": own, "url": url})

    for folder in places(top) if top.is_dir() else []:
        inside = "" if folder == top else folder.name

        for name, address in env_addresses(folder).items():
            try:
                add(f"env:{inside}:{name}", f"{name} ({inside or '.env'})", read(address, folder))
            except Refused:
                continue

        try:
            files = sorted(entry for entry in folder.iterdir() if entry.is_file() and entry.name.lower().endswith(SQLITE_ENDS))
        except OSError:
            files = []

        for file in files:
            add(f"file:{file.relative_to(top).as_posix()}", file.relative_to(top).as_posix(), read(f"sqlite:///{file.resolve().as_posix()}"))

    for number, own in enumerate(project.databases or []):
        try:
            add(f"own:{number}", own["name"], read(own["url"], top), own=True)
        except Refused:
            continue

    return found


def this_apps_own(url):
    """Whether an address is this service's own database, which holds its keys and is never handed to an agent."""
    from app.persistence.database import engine as own

    if url.get_backend_name() != own.url.get_backend_name():
        return False

    if url.get_backend_name() == "sqlite":
        try:
            return bool(url.database and own.url.database) and Path(url.database).resolve() == Path(own.url.database).resolve()
        except OSError:
            return False

    return (url.host, url.port, url.database) == (own.url.host, own.url.port, own.url.database)


def listing(project):
    return {
        "databases": [{name: value for name, value in found.items() if name != "url"} for found in found_in(project)],
        "queries": list(project.queries or []),
        "kinds": sorted({kind["title"] for kind in KINDS.values()}),
    }


def one(project, key):
    for found in found_in(project):
        if found["key"] == key:
            return found

    raise LookupError("Database not found")


def set_own(session, project, connections):
    """Sets the databases the owner connected by hand: the whole list. A password sent back as it was shown, hidden,
    means the one already kept for the database of that name."""
    if len(connections) > MOST_OWN:
        raise Refused(f"That is more than {MOST_OWN} databases of your own.")

    had = {own["name"]: make_url(own["url"]) for own in project.databases or []}
    kept = []

    for connection in connections:
        name = connection["name"].strip()

        if not name:
            raise Refused("A database needs a name to be shown under.")

        if name in {own["name"] for own in kept}:
            raise Refused(f"There are two databases called {name}.")

        url = read(connection["url"], Path(project.path))

        if url.password == HIDDEN:
            if name not in had:
                raise Refused(f"The password for {name} is needed: it is not one that is already kept.")

            url = url.set(password=had[name].password)

        kept.append({"name": name, "url": url.render_as_string(hide_password=False)})

    project.databases = kept
    session.commit()


def set_queries(session, project, queries):
    """Sets the owner's saved queries: the whole list."""
    if len(queries) > MOST_QUERIES:
        raise Refused(f"That is more than {MOST_QUERIES} saved queries.")

    kept = []

    for query in queries:
        name, sql = query["name"].strip(), query["sql"].strip()

        if not name or not sql:
            raise Refused("A saved query needs a name and the query.")

        kept.append({"name": name, "key": query["key"], "sql": sql})

    project.queries = kept
    session.commit()


def said(error):
    """What a database said was wrong, as its own words and not SQLAlchemy's around them."""
    words = str(getattr(error, "orig", None) or error).strip().splitlines()

    return (words[0] if words else "The database refused that.")[:600]


def engine_for(found):
    url = found["url"]
    settings = {"timeout": CONNECT_SECONDS} if url.get_backend_name() == "sqlite" else {"connect_timeout": CONNECT_SECONDS}

    if url.get_backend_name() == "sqlite" and url.database and url.database != ":memory:" and not Path(url.database).is_file():
        raise Refused("That database's file is no longer there.")

    try:
        return create_engine(url, poolclass=NullPool, connect_args=settings)
    except (NoSuchModuleError, ImportError, ModuleNotFoundError):
        raise Refused(f"The driver for {found['kind']} is not installed in this app's Python. Restart the app with start.bat to install it.")


def connected(found, work, changing=False):
    """Runs work on a connection to a database. Unless it is changing something, the database is first told to refuse
    changes. A change is kept only if work ends without raising."""
    engine = engine_for(found)
    kind = kind_of(found["url"])

    try:
        with engine.connect() as connection:
            if not changing:
                for line in kind["before"]:
                    connection.exec_driver_sql(line)

                connection.commit()

                for line in kind["first"]:
                    connection.exec_driver_sql(line)

            result = work(connection)

            if changing:
                connection.commit()
            else:
                connection.rollback()

            return result
    except (Refused, NeedsSure):
        raise
    except (SQLAlchemyError, ImportError, OSError) as error:
        raise Refused(said(error))
    finally:
        engine.dispose()


def cell(value):
    """One value as the page can show it."""
    if value is None or isinstance(value, (bool, int, float)):
        return value

    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<{len(bytes(value))} bytes>"

    if isinstance(value, (datetime.datetime, datetime.date, datetime.time, decimal.Decimal)):
        return str(value)

    shown = value if isinstance(value, str) else str(value)

    return shown if len(shown) <= CELL_CHARS else shown[:CELL_CHARS] + "…"


def tables(project, key):
    """Every table and view with its columns, and which of them make up its key."""
    def work(connection):
        looked = inspect(connection)
        found = []

        for kind, names in (("table", looked.get_table_names()), ("view", looked.get_view_names())):
            for name in sorted(names):
                keys = set(looked.get_pk_constraint(name).get("constrained_columns") or []) if kind == "table" else set()
                found.append({"name": name, "kind": kind, "columns": [{"name": column["name"], "type": str(column["type"]), "key": column["name"] in keys, "nullable": bool(column.get("nullable", True))} for column in looked.get_columns(name)]})

        return found

    return connected(one(project, key), work)


def table_of(connection, name):
    try:
        return Table(name, MetaData(), autoload_with=connection)
    except NoSuchTableError:
        raise Refused(f"There is no table called {name} in that database.")


def rows(project, key, table, offset=0, limit=100, order=None, descending=False, column=None, contains=None):
    """A page of a table's rows, in an order and holding a text when asked, and how many there are in all."""
    limit = max(1, min(int(limit), MOST_ROWS))

    def work(connection):
        found = table_of(connection, table)
        wanted = select(found)
        count = select(func.count()).select_from(found)

        if contains:
            if column and column not in found.c:
                raise Refused(f"{table} has no column called {column}.")

            # Small letters on both sides: some databases tell A from a when looking for a text, and some do not
            holds = lambda part: func.lower(cast(part, String)).contains(contains.lower(), autoescape=True)
            where = holds(found.c[column]) if column else None

            if where is None:  # in any column
                where = holds(found.c[0])

                for other in list(found.c)[1:]:
                    where = where | holds(other)

            wanted, count = wanted.where(where), count.where(where)

        if order:
            if order not in found.c:
                raise Refused(f"{table} has no column called {order}.")

            wanted = wanted.order_by(found.c[order].desc() if descending else found.c[order].asc())
        elif found.primary_key.columns:
            wanted = wanted.order_by(*found.primary_key.columns)

        result = connection.execute(wanted.offset(max(0, int(offset))).limit(limit))

        return {
            "columns": list(result.keys()), "rows": [[cell(value) for value in row] for row in result], "total": connection.execute(count).scalar_one(),
            "keys": [column.name for column in found.primary_key.columns], "offset": max(0, int(offset)), "limit": limit,
        }

    return connected(one(project, key), work)


def only_reads(sql):
    """Whether a query plainly only reads. Anything else is treated as changing something."""
    bare = QUOTED.sub("''", COMMENTS.sub(" ", sql)).strip().rstrip(";").strip()
    first = (re.match(r"[A-Za-z]+", bare) or [""])[0].lower() if bare else ""

    if first not in READS:
        return False

    if first == "pragma":
        return "=" not in bare

    return first in ("show", "describe", "desc") or not CHANGES.search(bare)


def single(sql):
    """The one statement in what was typed, without the ; that ends it, or Refused when there are more."""
    bare = QUOTED.sub("''", COMMENTS.sub(" ", sql)).strip().rstrip(";")

    if not bare.strip():
        raise Refused("There is no query to run.")

    if ";" in bare:
        raise Refused("Run one statement at a time.")

    return sql.strip().rstrip(";").strip()


def query(project, key, sql, sure=False, limit=MOST_ROWS):
    """Runs one query. One that only reads is run with the database refusing changes. One that changes something is
    refused with NeedsSure until it is sent again as meant, and then says how many rows it changed."""
    sql = single(sql)
    reads = only_reads(sql)
    limit = max(1, min(int(limit), MOST_EXPORT))

    if not reads and not sure:
        raise NeedsSure("This changes the database. Press again to run it.")

    def work(connection):
        started = time.monotonic()
        result = connection.execute(text(sql))
        answer = {"columns": [], "rows": [], "cut": False, "changed": None}

        if result.returns_rows:
            found = result.fetchmany(limit + 1)
            answer.update(columns=list(result.keys()), rows=[[cell(value) for value in row] for row in found[:limit]], cut=len(found) > limit)
        else:
            answer["changed"] = max(result.rowcount, 0)

        return {**answer, "seconds": round(time.monotonic() - started, 3)}

    return connected(one(project, key), work, changing=not reads)


def change_row(project, key, table, where, values=None, sure=False):
    """Changes the values of one row, or deletes it when no values are given. The row is named by its whole key, and
    the change is undone unless it touched exactly one row."""
    if not sure:
        raise NeedsSure("This changes the database. Press again to do it.")

    def work(connection):
        found = table_of(connection, table)
        keys = [column.name for column in found.primary_key.columns]

        if not keys:
            raise Refused(f"{table} has no key, so one row of it cannot be told from another. Change it with a query.")

        if set(where) != set(keys):
            raise Refused(f"A row of {table} is named by {', '.join(keys)}.")

        if values is not None and (not values or any(name not in found.c for name in values)):
            raise Refused(f"Those are not columns of {table}.")

        which = [found.c[name] == value for name, value in where.items()]
        done = connection.execute(found.delete().where(*which) if values is None else found.update().where(*which).values(**values))

        if done.rowcount != 1:
            connection.rollback()
            raise Refused("That row is no longer there, or is not the only one with that key. Nothing was changed.")

        return {"changed": 1}

    return connected(one(project, key), work, changing=True)


def add_row(project, key, table, values, sure=False):
    """Adds one row. A column left out gets whatever the table gives it by itself: its default, or the next number."""
    if not sure:
        raise NeedsSure("This changes the database. Press again to do it.")

    def work(connection):
        found = table_of(connection, table)

        if any(name not in found.c for name in values):
            raise Refused(f"Those are not columns of {table}.")

        done = connection.execute(found.insert().values(**values) if values else found.insert())

        return {"changed": max(done.rowcount, 0)}

    return connected(one(project, key), work, changing=True)


def told(answer):
    """A query's answer as an agent is given it: a small table of text."""
    if not answer["columns"]:
        return f"{answer['changed']} rows changed."

    lines = [" | ".join(answer["columns"]), *(" | ".join("" if value is None else str(value)[:200] for value in row) for row in answer["rows"])]

    return "\n".join(lines) + (f"\n(only the first {len(answer['rows'])} rows are shown)" if answer["cut"] else f"\n({len(answer['rows'])} rows)")


def agent_tools(engine, project_id):
    """Reading the project's databases, for an agent. It can look and never change: every query it sends is run with
    the database refusing changes, and the owner is asked first, because what it reads is sent to its model."""
    from sqlalchemy.orm import Session

    from app.persistence.models import Project
    from app.runtime.types import Tool

    def with_project(work):
        def run(**given):
            with Session(engine) as own:
                project = own.get(Project, project_id)

                if project is None:
                    return "Error: the project is no longer open."

                try:
                    return work(project, **given)
                except (Refused, NeedsSure, LookupError) as error:
                    return f"Error: {error}"

        return run

    def open_to_agents(project, key):
        found = one(project, key)

        if this_apps_own(found["url"]):
            raise Refused("That is this app's own database, which agents are not given.")

        return found

    def database_tables(project, database=None):
        found = [open_to_agents(project, database)] if database else [each for each in found_in(project) if not this_apps_own(each["url"])]
        lines = []

        for each in found:
            lines.append(f"{each['key']} ({each['kind']}, {each['name']})")
            lines += [f"  {table['name']}: {', '.join(column['name'] + ' ' + column['type'] + (' key' if column['key'] else '') for column in table['columns'])}" for table in tables(project, each["key"])]

        return "\n".join(lines) or "This project has no database."

    def query_database(project, database, sql):
        open_to_agents(project, database)

        if not only_reads(single(sql)):
            return "Error: only queries that read can be run from here. To change data, give the user the query to run themselves."

        return told(query(project, database, sql, limit=AGENT_ROWS))

    return [
        Tool(
            name="database_tables",
            description="List the project's databases with their tables and columns. Give a database's key to list only that one. Use it before writing a query, so the names are right.",
            parameters={"type": "object", "properties": {"database": {"type": "string", "description": "The key of one database, as this tool lists them. Leave out for all."}}},
            function=with_project(database_tables),
            permission="read_file",
        ),
        Tool(
            name="query_database",
            description=(
                "Run one query that reads from one of the project's databases and get back its rows, at most 50. It cannot change anything: the database is told to refuse changes. "
                "The rows are the user's own data, so the user is asked first. Ask for only the columns and rows you need."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "database": {"type": "string", "description": "The key of the database, as database_tables lists them."},
                    "sql": {"type": "string", "description": "One SELECT, or another statement that only reads."},
                },
                "required": ["database", "sql"],
            },
            function=with_project(query_database),
            permission="read_file",
            needs_approval=True,  # what it reads leaves this computer for the agent's model
        ),
    ]


def in_use(project):
    return bool(found_in(project))
