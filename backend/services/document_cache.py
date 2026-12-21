import json
import logging

from redis.asyncio import from_url

from backend.config import settings

logger = logging.getLogger(__name__)
CACHE_TTL_SECONDS = 60 * 60 * 24


async def cache_document(kind: str, document_id: str, candidate_id: str, payload: dict) -> None:
    key = f"candidate-document:{kind}:{candidate_id}:{document_id}"
    client = from_url(settings.redis_url, decode_responses=True)
    try:
        await client.set(key, json.dumps(payload, default=str), ex=CACHE_TTL_SECONDS)
    except Exception as error:
        logger.warning("Could not cache %s document %s in Redis: %s", kind, document_id, error)
    finally:
        await client.aclose()


async def get_cached_document(kind: str, document_id: str, candidate_id: str) -> dict | None:
    key = f"candidate-document:{kind}:{candidate_id}:{document_id}"
    client = from_url(settings.redis_url, decode_responses=True)
    try:
        value = await client.get(key)
        return json.loads(value) if value else None
    except Exception as error:
        logger.warning("Could not read %s document %s from Redis: %s", kind, document_id, error)
        return None
    finally:
        await client.aclose()
