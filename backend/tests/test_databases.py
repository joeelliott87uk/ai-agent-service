"""The database workbench, against real SQLite files. MySQL and PostgreSQL go through the same code with a different
row of settings, and are not run here."""
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.persistence.database import get_session
from app.persistence.models import Project
from app.runtime import databases
from main import app


@pytest.fixture
def project(tmp_path, session):
    folder = tmp_path / "shop"
    (folder / "backend").mkdir(parents=True)
    made = sqlite3.connect(folder / "backend" / "shop.db")
    made.executescript("""
        CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT NOT NULL, town TEXT, photo BLOB);
        CREATE TABLE notes (body TEXT);
        CREATE VIEW towns AS SELECT DISTINCT town FROM customers;
        INSERT INTO customers (name, town, photo) VALUES ('Ailsa', 'Oban', x'0102'), ('Bruce', 'Perth', NULL), ('Catriona', 'Oban', NULL);
        INSERT INTO notes VALUES ('one'), ('one');
    """)
    made.commit()
    made.close()
    (folder / "backend" / ".env").write_text("SECRET=x\nDATABASE_URL=sqlite+aiosqlite:///./shop.db\nCACHE_URL=redis://localhost\n", encoding="utf-8")

    row = Project(name="shop", path=str(folder))
    session.add(row)
    session.commit()

    return row


@pytest.fixture
def client(session):
    app.dependency_overrides[get_session] = lambda: session

    yield TestClient(app)

    app.dependency_overrides.clear()


def names(project):
    return [row[0] for row in sqlite3.connect(f"{project.path}/backend/shop.db").execute("SELECT name FROM customers ORDER BY id")]


def test_a_projects_databases_are_found_by_its_env_file_and_its_sqlite_files_once_each(client, project):
    found = client.get(f"/projects/{project.id}/databases").json()

    # The file is the one the .env names, so it is shown once, and what is not a database is not shown
    assert [(database["key"], database["kind"], database["own"]) for database in found["databases"]] == [("env:backend:DATABASE_URL", "SQLite", False)]
    assert found["databases"][0]["address"].endswith("/shop/backend/shop.db") and found["queries"] == []


def test_tables_and_views_are_listed_with_their_columns_and_keys(client, project):
    tables = client.post(f"/projects/{project.id}/databases/tables", json={"key": "env:backend:DATABASE_URL"}).json()

    assert [(table["name"], table["kind"]) for table in tables] == [("customers", "table"), ("notes", "table"), ("towns", "view")]
    assert [(column["name"], column["key"], column["nullable"]) for column in tables[0]["columns"]] == [("id", True, True), ("name", False, False), ("town", False, True), ("photo", False, True)]  # SQLite calls its own numbered key nullable


def test_rows_are_shown_a_page_at_a_time_in_order_and_holding_a_text(client, project):
    key = "env:backend:DATABASE_URL"
    page = client.post(f"/projects/{project.id}/databases/rows", json={"key": key, "table": "customers", "limit": 2}).json()

    assert page["columns"] == ["id", "name", "town", "photo"] and page["total"] == 3 and page["keys"] == ["id"]
    assert page["rows"] == [[1, "Ailsa", "Oban", "<2 bytes>"], [2, "Bruce", "Perth", None]]

    in_oban = client.post(f"/projects/{project.id}/databases/rows", json={"key": key, "table": "customers", "column": "town", "contains": "oba", "order": "name", "descending": True}).json()

    assert [row[1] for row in in_oban["rows"]] == ["Catriona", "Ailsa"] and in_oban["total"] == 2
    assert client.post(f"/projects/{project.id}/databases/rows", json={"key": key, "table": "customers", "contains": "ruc"}).json()["total"] == 1  # in any column
    assert "no table called orders" in client.post(f"/projects/{project.id}/databases/rows", json={"key": key, "table": "orders"}).json()["detail"]
    assert "no column called x; DROP" in client.post(f"/projects/{project.id}/databases/rows", json={"key": key, "table": "customers", "order": "x; DROP"}).json()["detail"]


def test_a_query_that_reads_is_run_and_one_that_changes_is_asked_for_twice(client, project):
    key = "env:backend:DATABASE_URL"
    read = client.post(f"/projects/{project.id}/databases/query", json={"key": key, "sql": "SELECT town, COUNT(*) AS people FROM customers GROUP BY town ORDER BY town;  -- by town"}).json()

    assert read["columns"] == ["town", "people"] and read["rows"] == [["Oban", 2], ["Perth", 1]] and read["cut"] is False and read["changed"] is None

    first = client.post(f"/projects/{project.id}/databases/query", json={"key": key, "sql": "UPDATE customers SET town = 'Mull' WHERE town = 'Oban'"})

    assert first.status_code == 409 and "Press again" in first.json()["detail"]
    assert client.post(f"/projects/{project.id}/databases/query", json={"key": key, "sql": "SELECT town FROM towns ORDER BY town"}).json()["rows"] == [["Oban"], ["Perth"]]  # nothing changed

    second = client.post(f"/projects/{project.id}/databases/query", json={"key": key, "sql": "UPDATE customers SET town = 'Mull' WHERE town = 'Oban'", "sure": True}).json()

    assert second["changed"] == 2 and second["columns"] == []
    assert client.post(f"/projects/{project.id}/databases/query", json={"key": key, "sql": "SELECT name FROM customers", "limit": 2}).json()["cut"] is True


@pytest.mark.parametrize("sql, reads", [
    ("select 1", True), ("  -- note\n SELECT * FROM a", True), ("WITH x AS (SELECT 1) SELECT * FROM x", True), ("PRAGMA table_info(customers)", True), ("EXPLAIN SELECT 1", True),
    ("SELECT replace(name, 'a', 'b'), last_update FROM a", True), ("SELECT 'delete me' FROM a", True),
    ("WITH gone AS (DELETE FROM a RETURNING *) SELECT * FROM gone", False), ("SELECT * INTO copy FROM a", False), ("PRAGMA journal_mode = WAL", False),
    ("DELETE FROM a", False), ("drop table a", False), ("/* select */ update a set b = 1", False), ("", False),
])
def test_which_queries_are_plainly_only_reads(sql, reads):
    assert databases.only_reads(sql) is reads


def test_a_query_that_only_looks_like_a_read_cannot_change_anything(client, project, monkeypatch):
    monkeypatch.setattr(databases, "only_reads", lambda sql: True)  # as if the check had been fooled

    answer = client.post(f"/projects/{project.id}/databases/query", json={"key": "env:backend:DATABASE_URL", "sql": "DELETE FROM customers"})

    assert answer.status_code == 422 and "readonly" in answer.json()["detail"].lower()
    assert names(project) == ["Ailsa", "Bruce", "Catriona"]  # the database itself refused


def test_one_statement_at_a_time_and_a_database_says_what_is_wrong_in_its_own_words(client, project):
    key = "env:backend:DATABASE_URL"

    assert "one statement at a time" in client.post(f"/projects/{project.id}/databases/query", json={"key": key, "sql": "SELECT 1; DROP TABLE customers", "sure": True}).json()["detail"]
    assert client.post(f"/projects/{project.id}/databases/query", json={"key": key, "sql": "SELECT ';' AS mark"}).json()["rows"] == [[";"]]  # a ; inside a text is not a second statement
    assert client.post(f"/projects/{project.id}/databases/query", json={"key": key, "sql": "SELECT * FROM nowhere"}).json()["detail"] == "no such table: nowhere"
    assert client.post(f"/projects/{project.id}/databases/query", json={"key": "nothing", "sql": "SELECT 1"}).status_code == 404


def test_one_row_is_changed_or_deleted_by_its_key_on_the_second_press(client, project):
    key = "env:backend:DATABASE_URL"
    change = {"key": key, "table": "customers", "where": {"id": 2}, "values": {"name": "Bruce'; DROP TABLE customers; --", "town": None}}

    assert client.post(f"/projects/{project.id}/databases/row", json=change).status_code == 409
    assert client.post(f"/projects/{project.id}/databases/row", json={**change, "sure": True}).json() == {"changed": 1}
    assert names(project) == ["Ailsa", "Bruce'; DROP TABLE customers; --", "Catriona"]  # a value is only ever a value

    assert client.post(f"/projects/{project.id}/databases/row", json={"key": key, "table": "customers", "where": {"id": 3}, "sure": True}).json() == {"changed": 1}
    assert len(names(project)) == 2

    assert "no longer there" in client.post(f"/projects/{project.id}/databases/row", json={"key": key, "table": "customers", "where": {"id": 99}, "values": {"name": "x"}, "sure": True}).json()["detail"]
    assert "named by id" in client.post(f"/projects/{project.id}/databases/row", json={"key": key, "table": "customers", "where": {"name": "Ailsa"}, "values": {"town": "x"}, "sure": True}).json()["detail"]
    assert "has no key" in client.post(f"/projects/{project.id}/databases/row", json={"key": key, "table": "notes", "where": {"body": "one"}, "sure": True}).json()["detail"]
    assert "not columns of customers" in client.post(f"/projects/{project.id}/databases/row", json={"key": key, "table": "customers", "where": {"id": 1}, "values": {"nope": 1}, "sure": True}).json()["detail"]


def test_a_row_is_added_on_the_second_press_and_a_column_left_out_gets_the_tables_own_value(client, project):
    key = "env:backend:DATABASE_URL"
    row = {"key": key, "table": "customers", "values": {"name": "Dougal", "town": "Mallaig"}}

    assert client.post(f"/projects/{project.id}/databases/row/add", json=row).status_code == 409
    assert client.post(f"/projects/{project.id}/databases/row/add", json={**row, "sure": True}).json() == {"changed": 1}
    assert client.post(f"/projects/{project.id}/databases/query", json={"key": key, "sql": "SELECT id, name, town FROM customers WHERE name = 'Dougal'"}).json()["rows"] == [[4, "Dougal", "Mallaig"]]  # its number was given to it

    assert "not columns of customers" in client.post(f"/projects/{project.id}/databases/row/add", json={"key": key, "table": "customers", "values": {"nope": 1}, "sure": True}).json()["detail"]
    assert "NOT NULL" in client.post(f"/projects/{project.id}/databases/row/add", json={"key": key, "table": "customers", "values": {"town": "x"}, "sure": True}).json()["detail"]  # the database's own words


def test_the_owner_connects_a_database_by_its_address_and_its_password_never_comes_back(client, project, session):
    saved = client.put(f"/projects/{project.id}/databases/own", json={"connections": [{"name": "Live", "url": "mysql://joe:s3cret-word@db.example.com:3306/shop"}]}).json()
    live = saved["databases"][-1]

    assert (live["key"], live["kind"], live["own"]) == ("own:0", "MySQL", True) and live["address"] == "mysql+pymysql://joe:***@db.example.com:3306/shop"
    assert "s3cret-word" not in client.get(f"/projects/{project.id}/databases").text

    # Sent back as it was shown, the password kept is the one used
    client.put(f"/projects/{project.id}/databases/own", json={"connections": [{"name": "Live", "url": "mysql+pymysql://joe:***@db.example.com:3306/shop_two"}]})
    session.refresh(project)

    assert project.databases == [{"name": "Live", "url": "mysql+pymysql://joe:s3cret-word@db.example.com:3306/shop_two"}]

    assert "password for Other is needed" in client.put(f"/projects/{project.id}/databases/own", json={"connections": [{"name": "Other", "url": "mysql://joe:***@db.example.com/shop"}]}).json()["detail"]
    assert "not a kind of database that can be opened here yet" in client.put(f"/projects/{project.id}/databases/own", json={"connections": [{"name": "Docs", "url": "mongodb://localhost/x"}]}).json()["detail"]
    assert "not the address of a database" in client.put(f"/projects/{project.id}/databases/own", json={"connections": [{"name": "Bad", "url": "just words"}]}).json()["detail"]


def test_queries_are_saved_with_the_project(client, project):
    saved = client.put(f"/projects/{project.id}/databases/queries", json={"queries": [{"name": "By town", "key": "env:backend:DATABASE_URL", "sql": " SELECT town FROM towns "}]}).json()

    assert saved["queries"] == [{"name": "By town", "key": "env:backend:DATABASE_URL", "sql": "SELECT town FROM towns"}]
    assert client.put(f"/projects/{project.id}/databases/queries", json={"queries": [{"name": " ", "key": "", "sql": "x"}]}).status_code == 422


def test_an_agent_reads_and_never_changes_and_is_not_given_this_apps_own_database(project, session, tmp_path, monkeypatch):
    tools = {tool.name: tool for tool in databases.agent_tools(session.get_bind(), project.id)}
    listed = tools["database_tables"].function()

    assert listed.startswith("env:backend:DATABASE_URL (SQLite, DATABASE_URL (backend))") and "customers: id INTEGER key, name TEXT, town TEXT, photo BLOB" in listed
    assert tools["query_database"].needs_approval is True and tools["database_tables"].needs_approval is False

    told = tools["query_database"].function(database="env:backend:DATABASE_URL", sql="SELECT name, town FROM customers ORDER BY id")

    assert told == "name | town\nAilsa | Oban\nBruce | Perth\nCatriona | Oban\n(3 rows)"
    assert tools["query_database"].function(database="env:backend:DATABASE_URL", sql="DELETE FROM customers").startswith("Error: only queries that read")
    assert names(project) == ["Ailsa", "Bruce", "Catriona"]

    monkeypatch.setattr(databases, "this_apps_own", lambda url: True)

    assert tools["database_tables"].function() == "This project has no database."
    assert "this app's own database" in tools["query_database"].function(database="env:backend:DATABASE_URL", sql="SELECT 1")
