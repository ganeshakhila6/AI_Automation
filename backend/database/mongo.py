from motor.motor_asyncio import AsyncIOMotorClient
from backend.config import settings

client = AsyncIOMotorClient(settings.mongodb_uri)
db = client[settings.database_name]

async def initialize():
    indexes = await db.applications.index_information()
    for name, index in indexes.items():
        if index.get("unique") and index.get("key") == [
            ("candidate_id", 1),
            ("job_url", 1),
        ]:
            await db.applications.drop_index(name)
    await db.applications.create_index([("candidate_id",1),("job_url",1)])
    await db.applications.create_index("application_id")
    await db.applications.create_index("batch_id")
    await db.batches.create_index("candidate_id")
    await db.resumes.create_index("candidate_id")
