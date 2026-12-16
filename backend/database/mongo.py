from motor.motor_asyncio import AsyncIOMotorClient
from backend.config import settings

client = AsyncIOMotorClient(settings.mongodb_uri)
db = client[settings.database_name]

async def initialize():
    await db.applications.create_index([("candidate_id",1),("job_url",1)], unique=True)
    await db.applications.create_index("batch_id")
    await db.batches.create_index("candidate_id")
    await db.resumes.create_index("candidate_id")
