import asyncio
import logging
import time
import uuid

from fastapi import HTTPException

LOG = logging.getLogger("uvicorn.error")

GENERIC_ERROR = "The run failed unexpectedly. The server log has the details."


class Job:
    """One chat that runs in the background, so closing or refreshing the page does not end it."""

    def __init__(self, agent_id, message, conversation_id):
        self.id = str(uuid.uuid4())
        self.agent_id = agent_id
        self.message = message
        self.conversation_id = conversation_id
        self.status = "running"
        self.result = None
        self.error = None
        self.code = None
        self.finished = None
        self.task = None


class Jobs:
    """The latest job for each agent. Kept in memory, so it covers one server process."""

    def __init__(self):
        self.items = {}

    def running(self, agent_id):
        job = self.items.get(agent_id)

        return job is not None and job.status == "running"

    def start(self, agent_id, message, conversation_id, work):
        job = Job(agent_id, message, conversation_id)
        self.items[agent_id] = job
        job.task = asyncio.create_task(self.run(job, work))

        return job

    async def run(self, job, work):
        try:
            result = await work()
            job.result = {key: value for key, value in result.items() if key != "steps"}
            job.status = "done"
        except HTTPException as error:
            job.status = "failed"
            job.code = error.status_code
            job.error = error.detail if isinstance(error.detail, str) else GENERIC_ERROR
        except asyncio.CancelledError:
            job.status = "failed"
            job.error = "The run was cancelled."
            raise
        except Exception:
            LOG.exception("A background run failed")
            job.status = "failed"
            job.error = GENERIC_ERROR
        finally:
            job.finished = time.monotonic()

    def snapshot(self, agent_id):
        job = self.items.get(agent_id)

        if job is None:
            return {"status": "none"}

        data = {"status": job.status, "job_id": job.id, "message": job.message, "conversation_id": job.conversation_id}

        if job.status == "done":
            data["result"] = job.result

        if job.status == "failed":
            data["error"] = job.error
            data["code"] = job.code

        return data


jobs = Jobs()