import asyncio
from backend.workers.celery_app import celery
from backend.database.postgres import db
from backend.main import run_application

@celery.task(name="process_application")
def process_application(application_id: str):
    asyncio.run(run_application(application_id))
