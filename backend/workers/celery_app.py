from celery import Celery
from backend.config import settings
celery=Celery("job_automation",broker=settings.redis_url,backend=settings.redis_url)
celery.conf.update(task_serializer="json", accept_content=["json"], result_serializer="json", task_acks_late=True)
