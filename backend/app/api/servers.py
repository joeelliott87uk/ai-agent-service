"""A project's servers, as the page reaches them: what there is to run, whether each is ready, and starting and stopping
them. They run in the owner's terminals, so the same rule holds: only this app's own pages get here."""
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.projects import owner_of, project_for
from app.api.terminals import from_this_app
from app.auth.deps import current_user
from app.persistence.database import get_session
from app.runtime import checks, projects, run_commands as runs, servers, stacks, store, test_tree

router = APIRouter(dependencies=[Depends(from_this_app)])


class KeyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=300)


class FixRequest(KeyRequest):
    need: str = Field(min_length=1, max_length=200)  # the need to put right, by its name


class OwnServer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=60)
    folder: str = Field(default="", max_length=500)  # inside the project. Empty is the project's own folder
    command: str = Field(min_length=1, max_length=2000)


class OwnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    servers: list[OwnServer] = Field(max_length=servers.MOST_OWN)  # the whole list


class NewProject(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)  # of the folder that is made, and of the project
    stack: str = Field(min_length=1, max_length=80)
    where: str = Field(min_length=1, max_length=1000)  # the folder it is made in
    git: bool = True  # start a git repository in it


class OwnStack(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    steps: list[str] = Field(max_length=stacks.MOST_STEPS)  # commands, run in the new folder one after another


class OwnStacks(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stacks: list[OwnStack] = Field(max_length=stacks.MOST_OWN)  # the whole list


class ExtraPackages(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stack: str = Field(min_length=1, max_length=80)
    packages: list[str] = Field(max_length=200)  # the whole list for this stack; each is checked as a package's name


def done(work):
    try:
        return work()
    except LookupError:
        raise HTTPException(status_code=404, detail="Not found")
    except (servers.Refused, stacks.Refused, store.Refused) as error:
        raise HTTPException(status_code=422, detail=str(error))


@router.get("/projects/{project_id}/servers")
def list_servers(project_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    return servers.listing(project_for(session, project_id, user))


@router.get("/projects/{project_id}/servers/answering")
def look_at_address(project_id: uuid.UUID, address: str, session: Session = Depends(get_session), user=Depends(current_user)):
    """How an address on this computer answers: whether anything is there, and whether it can be shown in the live view."""
    project_for(session, project_id, user)

    return done(lambda: servers.answering(address))


@router.post("/projects/{project_id}/servers/start")
def start_server(project_id: uuid.UUID, body: KeyRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    """Starts a server, or starts it again if it is running. Answers with the terminal it runs in."""
    project = project_for(session, project_id, user)

    return done(lambda: servers.start(project, body.key).shown())


@router.post("/projects/{project_id}/servers/prove")
def prove_servers(project_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    """Starts each server that is not running, waits for it to answer, and stops it again. Says for each whether it did."""
    project = project_for(session, project_id, user)

    return done(lambda: servers.prove(project))


@router.post("/projects/{project_id}/servers/stop", status_code=204)
def stop_server(project_id: uuid.UUID, body: KeyRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    servers.stop(project_for(session, project_id, user), body.key)


@router.post("/projects/{project_id}/servers/fix")
def fix_server(project_id: uuid.UUID, body: FixRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    """Runs the command that meets one of a server's needs, such as installing its packages."""
    project = project_for(session, project_id, user)

    return done(lambda: servers.fix(project, body.key, body.need).shown())


@router.put("/projects/{project_id}/servers/own")
def set_own_servers(project_id: uuid.UUID, body: OwnRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    project = project_for(session, project_id, user)

    done(lambda: servers.set_own(session, project, [server.model_dump() for server in body.servers]))

    return servers.listing(project)


@router.get("/stacks")
def list_stacks(session: Session = Depends(get_session), user=Depends(current_user)):
    """What a new project can be started as, and the folder new projects go in."""
    return stacks.offered(session, owner_of(user))


@router.put("/stacks/own")
def set_own_stacks(body: OwnStacks, session: Session = Depends(get_session), user=Depends(current_user)):
    done(lambda: stacks.set_own(session, owner_of(user), [stack.model_dump() for stack in body.stacks]))

    return stacks.offered(session, owner_of(user))


@router.put("/stacks/extra")
def set_extra_packages(body: ExtraPackages, session: Session = Depends(get_session), user=Depends(current_user)):
    """The packages that go into every new project of one stack."""
    done(lambda: stacks.set_extra(session, owner_of(user), body.stack, body.packages))

    return stacks.offered(session, owner_of(user))


@router.post("/stacks/store/{kind}")
def share_packages(kind: str, session: Session = Depends(get_session), user=Depends(current_user)):
    """Installs the program that keeps one kind of package once for the whole computer."""
    done(lambda: store.get(kind))

    return stacks.offered(session, owner_of(user))


@router.post("/projects/new", status_code=201)
def new_project(body: NewProject, session: Session = Depends(get_session), user=Depends(current_user)):
    """Makes a new project of the chosen stack and starts setting it up. Answers with the project, and the terminal its
    set-up runs in when it has one."""
    project, terminal = done(lambda: stacks.create(session, owner_of(user), body.name, body.stack, body.where, body.git))

    if servers.PROVE_NEW_PROJECTS:
        servers.prove_once_set_up(project, terminal)  # so a project that does not start is known now, not in the middle of work

    return {"project": projects.shown(session, project), "terminal": terminal.shown() if terminal else None}


@router.get("/projects/{project_id}/tests")
def list_tests(project_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    """The project's tests, with how the last run of each ended and whether it was on the files as they are now."""
    return checks.listing(project_for(session, project_id, user))


class TestsRequest(BaseModel):
    key: str | None = None  # one set of tests, or every one when left out


@router.post("/projects/{project_id}/tests/run")
def run_tests(project_id: uuid.UUID, body: TestsRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    """Runs the project's tests in terminals the owner can read. Answers with the terminals."""
    project = project_for(session, project_id, user)

    return [terminal.shown() for terminal in done(lambda: checks.run(project, body.key))]


class TreeRun(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=200)  # the set of tests
    tests: list[str] = Field(default=[], max_length=5000)  # the ids of the tests to run. With none, and no files, every test runs
    files: list[str] = Field(default=[], max_length=2000)  # whole files of tests to run
    failed: bool = False  # run again the ones that failed last time


@router.get("/projects/{project_id}/test-tree")
def list_test_tree(project_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    """Every set of tests in the project, test by test, with how each last ended."""
    return test_tree.listing(project_for(session, project_id, user))


@router.post("/projects/{project_id}/test-tree/find")
def find_tests(project_id: uuid.UUID, body: KeyRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    """Asks one set's runner which tests it has. This runs the project's own code as far as reading its test files."""
    project = project_for(session, project_id, user)

    done(lambda: test_tree.find(project, body.key))

    return test_tree.listing(project)


@router.post("/projects/{project_id}/test-tree/run")
def run_test_tree(project_id: uuid.UUID, body: TreeRun, session: Session = Depends(get_session), user=Depends(current_user)):
    """Runs a set of tests, or some of it, in a terminal the owner can read. Answers with the terminal and the sets."""
    project = project_for(session, project_id, user)
    terminal = done(lambda: test_tree.run(project, body.key, ids=body.tests, files=body.files, failed=body.failed))

    return {"terminal": terminal.shown(), "tests": test_tree.listing(project)}


class OwnRun(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    folder: str = Field(default="", max_length=300)  # inside the project. Empty is the project's own folder
    command: str = Field(min_length=1, max_length=1000)


class OwnRuns(BaseModel):
    model_config = ConfigDict(extra="forbid")

    commands: list[OwnRun] = Field(max_length=runs.MOST_OWN)  # the whole list


class RunFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=1000)  # a file in the project


@router.get("/projects/{project_id}/runs")
def list_runs(project_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    """The commands the project has to run, found and the owner's own, and the kinds of file that can be run."""
    return runs.listing(project_for(session, project_id, user))


@router.put("/projects/{project_id}/runs/own")
def set_own_runs(project_id: uuid.UUID, body: OwnRuns, session: Session = Depends(get_session), user=Depends(current_user)):
    project = project_for(session, project_id, user)

    done(lambda: runs.set_own(session, project, [command.model_dump() for command in body.commands]))

    return runs.listing(project)


@router.post("/projects/{project_id}/runs/start")
def start_run(project_id: uuid.UUID, body: KeyRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    """Runs one of the project's commands in a terminal. Answers with the terminal."""
    project = project_for(session, project_id, user)

    return done(lambda: runs.start(project, body.key)).shown()


@router.post("/projects/{project_id}/runs/file")
def run_file(project_id: uuid.UUID, body: RunFile, session: Session = Depends(get_session), user=Depends(current_user)):
    """Runs one file of the project, by its kind, in a terminal. Answers with the terminal."""
    project = project_for(session, project_id, user)

    return done(lambda: runs.start_file(project, body.path)).shown()


class PackagesChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    folder: str = Field(default="", max_length=300)  # a folder of the project that takes packages. Empty is its own folder
    kind: str = Field(pattern="^(python|node)$")
    packages: list[str] = Field(default=[], max_length=60)  # the ones to add, each checked as a package's name
    update: bool = False  # bring the ones it has up to date instead


@router.get("/projects/{project_id}/packages")
def list_packages(project_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    """The folders of the project that take packages, with the ones each lists."""
    return store.places_in(project_for(session, project_id, user))


@router.post("/projects/{project_id}/packages")
def change_packages(project_id: uuid.UUID, body: PackagesChange, session: Session = Depends(get_session), user=Depends(current_user)):
    """Adds packages to a project that already exists, or updates the ones it has. Answers with the terminal."""
    project = project_for(session, project_id, user)

    return done(lambda: store.change_packages(project, body.folder, body.kind, body.packages, body.update)).shown()
