import json
from datetime import date, datetime, timezone
from typing import Any, AsyncIterator

import asyncpg

from backend.config import settings


def _json_default(value: Any) -> str:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    raise TypeError(f"{type(value).__name__} is not JSON serializable")


def _get_nested(document: dict, path: str, default: Any = None) -> Any:
    value: Any = document
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return default
        value = value[part]
    return value


def _set_nested(document: dict, path: str, value: Any) -> None:
    target = document
    parts = path.split(".")
    for part in parts[:-1]:
        child = target.get(part)
        if not isinstance(child, dict):
            child = {}
            target[part] = child
        target = child
    target[parts[-1]] = value


def _matches(document: dict, filter_document: dict) -> bool:
    for path, expected in filter_document.items():
        actual = _get_nested(document, path)
        if isinstance(expected, dict):
            if "$in" in expected:
                if actual not in expected["$in"]:
                    return False
                continue
            if "$nin" in expected:
                if actual in expected["$nin"]:
                    return False
                continue
            if "$ne" in expected and actual == expected["$ne"]:
                return False
        elif actual != expected:
            return False
    return True


def _project(document: dict, projection: dict | None) -> dict:
    if not projection:
        result = dict(document)
        result.pop("file_data", None)
        return result
    included = {key for key, enabled in projection.items() if enabled and key != "_id"}
    excluded = {key for key, enabled in projection.items() if not enabled and key != "_id"}

    if included:
        result = {}
        for path in included:
            value = _get_nested(document, path)
            if value is not None:
                _set_nested(result, path, value)
    else:
        result = dict(document)
        for path in excluded:
            top = path.split(".", 1)[0]
            if "." not in path:
                result.pop(top, None)
            else:
                value = _get_nested(result, path)
                if value is not None:
                    parts = path.split(".")
                    target = result
                    for part in parts[:-1]:
                        target = target.get(part, {})
                    target.pop(parts[-1], None)
    result.pop("_id", None)
    result.pop("file_data", None)
    return result


class UpdateResult:
    def __init__(self, matched_count: int):
        self.matched_count = matched_count


class PostgreSQLCollection:
    def __init__(self, store: "PostgreSQLStore", name: str):
        self.store = store
        self.name = name

    async def insert_one(self, document: dict) -> None:
        await self.store.insert_one(self.name, document)

    async def find_one(self, filter_document: dict, projection: dict | None = None) -> dict | None:
        return await self.store.find_one(self.name, filter_document, projection)

    async def update_one(
        self,
        filter_document: dict,
        update: dict,
        upsert: bool = False,
    ) -> UpdateResult:
        return await self.store.update_one(self.name, filter_document, update, upsert)

    def find(
        self,
        filter_document: dict | None = None,
        projection: dict | None = None,
    ) -> "_PostgreSQLCursor":
        return _PostgreSQLCursor(self.store, self.name, filter_document or {}, projection)


class _PostgreSQLCursor:
    def __init__(
        self,
        store: "PostgreSQLStore",
        collection: str,
        filter_document: dict,
        projection: dict | None,
    ):
        self.store = store
        self.collection = collection
        self.filter_document = filter_document
        self.projection = projection

    def __aiter__(self) -> AsyncIterator[dict]:
        return self.store.find(self.collection, self.filter_document, self.projection)


class PostgreSQLStore:
    def __init__(self):
        self.pool: asyncpg.Pool | None = None
        self.resumes = PostgreSQLCollection(self, "resumes")
        self.supporting_documents = PostgreSQLCollection(self, "supporting_documents")
        self.candidates = PostgreSQLCollection(self, "candidates")
        self.applications = PostgreSQLCollection(self, "applications")
        self.batches = PostgreSQLCollection(self, "batches")

    async def connect(self) -> None:
        if self.pool is None:
            self.pool = await asyncpg.create_pool(settings.postgres_uri, min_size=1, max_size=10)

    async def close(self) -> None:
        if self.pool is not None:
            await self.pool.close()
            self.pool = None

    async def initialize(self) -> None:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            await connection.execute(
                """
                CREATE TABLE IF NOT EXISTS portal_credentials (
                    credential_id BIGSERIAL PRIMARY KEY,
                    candidate_id TEXT NOT NULL,
                    portal_host TEXT NOT NULL,
                    email TEXT,
                    password_encrypted TEXT NOT NULL,
                    account_created BOOLEAN NOT NULL DEFAULT FALSE,
                    created_at TIMESTAMPTZ,
                    updated_at TIMESTAMPTZ,
                    UNIQUE (candidate_id, portal_host)
                );
                CREATE INDEX IF NOT EXISTS portal_credentials_candidate_idx
                    ON portal_credentials(candidate_id);

                CREATE TABLE IF NOT EXISTS candidates (
                    candidate_id TEXT PRIMARY KEY,
                    structured_profile JSONB NOT NULL DEFAULT '{}'::jsonb,
                    created_at TIMESTAMPTZ,
                    updated_at TIMESTAMPTZ
                );
                CREATE TABLE IF NOT EXISTS resumes (
                    resume_id TEXT PRIMARY KEY,
                    candidate_id TEXT NOT NULL,
                    original_filename TEXT NOT NULL,
                    file_path TEXT,
                    mime_type TEXT,
                    file_data BYTEA,
                    extracted_text TEXT,
                    parsed_profile JSONB NOT NULL DEFAULT '{}'::jsonb,
                    upload_timestamp TIMESTAMPTZ
                );
                CREATE TABLE IF NOT EXISTS supporting_documents (
                    document_id TEXT PRIMARY KEY,
                    candidate_id TEXT NOT NULL,
                    document_type TEXT,
                    original_filename TEXT NOT NULL,
                    file_path TEXT,
                    file_data BYTEA,
                    extracted_text TEXT,
                    parsed_profile JSONB NOT NULL DEFAULT '{}'::jsonb,
                    upload_timestamp TIMESTAMPTZ
                );
                CREATE TABLE IF NOT EXISTS batches (
                    batch_id TEXT PRIMARY KEY,
                    candidate_id TEXT NOT NULL,
                    application_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
                    status TEXT,
                    created_at TIMESTAMPTZ,
                    updated_at TIMESTAMPTZ
                );
                CREATE TABLE IF NOT EXISTS applications (
                    application_id TEXT PRIMARY KEY,
                    batch_id TEXT,
                    candidate_id TEXT NOT NULL,
                    resume_id TEXT,
                    supporting_document_id TEXT,
                    job_url TEXT NOT NULL,
                    application_status TEXT,
                    approval_status TEXT,
                    submission_confirmation TIMESTAMPTZ,
                    mapped_answers JSONB NOT NULL DEFAULT '[]'::jsonb,
                    missing_information JSONB NOT NULL DEFAULT '[]'::jsonb,
                    user_answers JSONB,
                    data JSONB NOT NULL DEFAULT '{}'::jsonb,
                    created_at TIMESTAMPTZ,
                    updated_at TIMESTAMPTZ
                );
                CREATE INDEX IF NOT EXISTS resumes_candidate_idx ON resumes(candidate_id);
                CREATE INDEX IF NOT EXISTS supporting_documents_candidate_idx ON supporting_documents(candidate_id);
                CREATE INDEX IF NOT EXISTS applications_candidate_idx ON applications(candidate_id);
                CREATE INDEX IF NOT EXISTS applications_batch_idx ON applications(batch_id);
                CREATE INDEX IF NOT EXISTS applications_resume_idx ON applications(resume_id);

                CREATE TABLE IF NOT EXISTS application_documents (
                    collection_name TEXT NOT NULL,
                    document_id TEXT NOT NULL,
                    document_json JSONB NOT NULL,
                    PRIMARY KEY (collection_name, document_id)
                );
                CREATE INDEX IF NOT EXISTS application_documents_collection_idx
                    ON application_documents (collection_name);
                CREATE INDEX IF NOT EXISTS application_documents_json_idx
                    ON application_documents USING GIN (document_json);
                """
            )

    async def get_portal_credential(
        self,
        candidate_id: str,
        portal_host: str,
    ) -> dict | None:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            row = await connection.fetchrow(
                """
                SELECT portal_host, email, password_encrypted, account_created
                FROM portal_credentials
                WHERE candidate_id=$1 AND portal_host=$2
                """,
                candidate_id,
                portal_host.lower().rstrip("."),
            )
        return dict(row) if row else None

    async def save_portal_credential(
        self,
        candidate_id: str,
        portal_host: str,
        email: str,
        password_encrypted: str,
        account_created: bool,
    ) -> None:
        await self.connect()
        assert self.pool is not None
        now = datetime.now(timezone.utc)
        async with self.pool.acquire() as connection:
            await connection.execute(
                """
                INSERT INTO portal_credentials
                    (candidate_id, portal_host, email, password_encrypted,
                     account_created, created_at, updated_at)
                VALUES ($1,$2,$3,$4,$5,$6,$6)
                ON CONFLICT (candidate_id, portal_host)
                DO UPDATE SET email=EXCLUDED.email,
                              password_encrypted=EXCLUDED.password_encrypted,
                              account_created=EXCLUDED.account_created,
                              updated_at=EXCLUDED.updated_at
                """,
                candidate_id,
                portal_host.lower().rstrip("."),
                email,
                password_encrypted,
                account_created,
                now,
            )

    async def command(self, command: str) -> dict:
        if command != "ping":
            raise ValueError(f"Unsupported PostgreSQL command: {command}")
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            await connection.fetchval("SELECT 1")
        return {"ok": 1}

    def _document_id(self, collection_name: str, document: dict) -> str:
        id_keys = {
            "resumes": "resume_id",
            "supporting_documents": "document_id",
            "candidates": "candidate_id",
            "applications": "application_id",
            "batches": "batch_id",
        }
        key = id_keys[collection_name]
        value = document.get(key)
        if not isinstance(value, str) or not value:
            raise ValueError(f"{key} is required")
        return value

    async def insert_one(self, collection_name: str, document: dict) -> None:
        await self.connect()
        assert self.pool is not None
        document_id = self._document_id(collection_name, document)
        file_data = document.get("file_data")
        async with self.pool.acquire() as connection:
            if collection_name == "candidates":
                await connection.execute(
                    """
                    INSERT INTO candidates
                        (candidate_id, structured_profile, created_at, updated_at)
                    VALUES ($1, $2::jsonb, $3, $4)
                    ON CONFLICT (candidate_id)
                    DO UPDATE SET structured_profile = EXCLUDED.structured_profile,
                                  updated_at = EXCLUDED.updated_at
                    """,
                    document["candidate_id"],
                    json.dumps(document.get("structured_profile") or {}, default=_json_default),
                    document.get("created_at"),
                    document.get("updated_at"),
                )
            elif collection_name == "resumes":
                await connection.execute(
                    """
                    INSERT INTO resumes
                        (resume_id, candidate_id, original_filename, file_path, mime_type,
                         file_data, extracted_text, parsed_profile, upload_timestamp)
                    VALUES ($1,$2,$3,$4,$5,$6,$7,$8::jsonb,$9)
                    ON CONFLICT (resume_id)
                    DO UPDATE SET candidate_id=EXCLUDED.candidate_id,
                                  original_filename=EXCLUDED.original_filename,
                                  file_path=EXCLUDED.file_path,
                                  mime_type=EXCLUDED.mime_type,
                                  file_data=COALESCE(EXCLUDED.file_data, resumes.file_data),
                                  extracted_text=EXCLUDED.extracted_text,
                                  parsed_profile=EXCLUDED.parsed_profile,
                                  upload_timestamp=EXCLUDED.upload_timestamp
                    """,
                    document["resume_id"],
                    document["candidate_id"],
                    document["original_filename"],
                    document.get("file_path"),
                    document.get("mime_type"),
                    file_data,
                    document.get("extracted_text"),
                    json.dumps(document.get("parsed_profile") or {}, default=_json_default),
                    document.get("upload_timestamp"),
                )
            elif collection_name == "supporting_documents":
                await connection.execute(
                    """
                    INSERT INTO supporting_documents
                        (document_id, candidate_id, document_type, original_filename,
                         file_path, file_data, extracted_text, parsed_profile, upload_timestamp)
                    VALUES ($1,$2,$3,$4,$5,$6,$7,$8::jsonb,$9)
                    ON CONFLICT (document_id)
                    DO UPDATE SET candidate_id=EXCLUDED.candidate_id,
                                  document_type=EXCLUDED.document_type,
                                  original_filename=EXCLUDED.original_filename,
                                  file_path=EXCLUDED.file_path,
                                  file_data=COALESCE(EXCLUDED.file_data, supporting_documents.file_data),
                                  extracted_text=EXCLUDED.extracted_text,
                                  parsed_profile=EXCLUDED.parsed_profile,
                                  upload_timestamp=EXCLUDED.upload_timestamp
                    """,
                    document["document_id"],
                    document["candidate_id"],
                    document.get("document_type"),
                    document["original_filename"],
                    document.get("file_path"),
                    file_data,
                    document.get("extracted_text"),
                    json.dumps(document.get("parsed_profile") or {}, default=_json_default),
                    document.get("upload_timestamp"),
                )
            elif collection_name == "batches":
                await connection.execute(
                    """
                    INSERT INTO batches
                        (batch_id,candidate_id,application_ids,status,created_at,updated_at)
                    VALUES ($1,$2,$3::jsonb,$4,$5,$6)
                    ON CONFLICT (batch_id)
                    DO UPDATE SET application_ids=EXCLUDED.application_ids,
                                  status=EXCLUDED.status,
                                  updated_at=EXCLUDED.updated_at
                    """,
                    document["batch_id"],
                    document["candidate_id"],
                    json.dumps(document.get("application_ids") or [], default=_json_default),
                    document.get("status"),
                    document.get("created_at"),
                    document.get("updated_at"),
                )
            elif collection_name == "applications":
                await connection.execute(
                    """
                    INSERT INTO applications
                        (application_id,batch_id,candidate_id,resume_id,supporting_document_id,
                         job_url,application_status,approval_status,submission_confirmation,
                         mapped_answers,missing_information,user_answers,data,created_at,updated_at)
                    VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10::jsonb,$11::jsonb,$12::jsonb,$13::jsonb,$14,$15)
                    ON CONFLICT (application_id)
                    DO UPDATE SET application_status=EXCLUDED.application_status,
                                  approval_status=EXCLUDED.approval_status,
                                  submission_confirmation=EXCLUDED.submission_confirmation,
                                  mapped_answers=EXCLUDED.mapped_answers,
                                  missing_information=EXCLUDED.missing_information,
                                  user_answers=EXCLUDED.user_answers,
                                  data=EXCLUDED.data,
                                  updated_at=EXCLUDED.updated_at
                    """,
                    document["application_id"],
                    document.get("batch_id"),
                    document["candidate_id"],
                    document.get("resume_id"),
                    document.get("supporting_document_id"),
                    document["job_url"],
                    document.get("application_status"),
                    document.get("approval_status"),
                    document.get("submission_confirmation"),
                    json.dumps(document.get("mapped_answers") or [], default=_json_default),
                    json.dumps(document.get("missing_information") or [], default=_json_default),
                    json.dumps(document.get("user_answers")) if document.get("user_answers") is not None else None,
                    json.dumps(document, default=_json_default),
                    document.get("created_at"),
                    document.get("updated_at"),
                )
            stored_document = dict(document)
            stored_document.pop("file_data", None)
            await connection.execute(
                """
                INSERT INTO application_documents
                    (collection_name, document_id, document_json)
                VALUES ($1, $2, $3::jsonb)
                ON CONFLICT (collection_name, document_id)
                DO UPDATE SET document_json = EXCLUDED.document_json
                """,
                collection_name,
                document_id,
                json.dumps(stored_document, default=_json_default),
            )

    async def find_one(
        self,
        collection_name: str,
        filter_document: dict,
        projection: dict | None = None,
    ) -> dict | None:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            rows = await connection.fetch(
                """
                SELECT document_json
                FROM application_documents
                WHERE collection_name = $1
                """,
                collection_name,
            )
        for row in rows:
            document = json.loads(row["document_json"]) if isinstance(row["document_json"], str) else row["document_json"]
            if _matches(document, filter_document):
                return _project(document, projection)
        return None

    async def find(
        self,
        collection_name: str,
        filter_document: dict,
        projection: dict | None,
    ) -> AsyncIterator[dict]:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            rows = await connection.fetch(
                """
                SELECT document_json
                FROM application_documents
                WHERE collection_name = $1
                """,
                collection_name,
            )
        for row in rows:
            document = json.loads(row["document_json"]) if isinstance(row["document_json"], str) else row["document_json"]
            if _matches(document, filter_document):
                yield _project(document, projection)

    async def get_document_file(
        self,
        collection_name: str,
        document_id: str,
    ) -> dict | None:
        await self.connect()
        assert self.pool is not None
        table = "resumes" if collection_name == "resume" else "supporting_documents"
        id_column = "resume_id" if collection_name == "resume" else "document_id"
        async with self.pool.acquire() as connection:
            row = await connection.fetchrow(
                f"""
                SELECT original_filename, file_path, mime_type, file_data, extracted_text
                FROM {table}
                WHERE {id_column} = $1
                """,
                document_id,
            )
        if not row:
            return None
        return dict(row)

    async def update_one(
        self,
        collection_name: str,
        filter_document: dict,
        update: dict,
        upsert: bool = False,
    ) -> UpdateResult:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            rows = await connection.fetch(
                """
                SELECT document_id, document_json
                FROM application_documents
                WHERE collection_name = $1
                FOR UPDATE
                """,
                collection_name,
            )
            for row in rows:
                document = json.loads(row["document_json"]) if isinstance(row["document_json"], str) else row["document_json"]
                if not _matches(document, filter_document):
                    continue
                set_document = update.get("$set", {})
                set_on_insert = update.get("$setOnInsert", {})
                for path, value in set_document.items():
                    _set_nested(document, path, value)
                for path, value in set_on_insert.items():
                    if _get_nested(document, path) is None:
                        _set_nested(document, path, value)
                if collection_name == "resumes" and "parsed_profile" in set_document:
                    await connection.execute(
                        "UPDATE resumes SET parsed_profile=$1::jsonb WHERE resume_id=$2",
                        json.dumps(set_document["parsed_profile"], default=_json_default),
                        document["resume_id"],
                    )
                elif collection_name == "candidates":
                    await connection.execute(
                        "UPDATE candidates SET structured_profile=$1::jsonb, updated_at=$2 WHERE candidate_id=$3",
                        json.dumps(document.get("structured_profile") or {}, default=_json_default),
                        set_document.get("updated_at") or document.get("updated_at"),
                        document["candidate_id"],
                    )
                elif collection_name == "supporting_documents" and "parsed_profile" in set_document:
                    await connection.execute(
                        "UPDATE supporting_documents SET parsed_profile=$1::jsonb WHERE document_id=$2",
                        json.dumps(set_document["parsed_profile"], default=_json_default),
                        document["document_id"],
                    )
                elif collection_name == "applications":
                    await connection.execute(
                        """
                        UPDATE applications
                        SET application_status=COALESCE($1, application_status),
                            approval_status=COALESCE($2, approval_status),
                            submission_confirmation=COALESCE($3, submission_confirmation),
                            mapped_answers=COALESCE($4::jsonb, mapped_answers),
                            missing_information=COALESCE($5::jsonb, missing_information),
                            user_answers=COALESCE($6::jsonb, user_answers),
                            data=$7::jsonb,
                            updated_at=$8
                        WHERE application_id=$9
                        """,
                        set_document.get("application_status"),
                        set_document.get("approval_status"),
                        set_document.get("submission_confirmation"),
                        json.dumps(set_document["mapped_answers"], default=_json_default) if "mapped_answers" in set_document else None,
                        json.dumps(set_document["missing_information"], default=_json_default) if "missing_information" in set_document else None,
                        json.dumps(set_document["user_answers"], default=_json_default) if "user_answers" in set_document else None,
                        json.dumps(document, default=_json_default),
                        set_document.get("updated_at"),
                        document["application_id"],
                    )
                await connection.execute(
                    """
                    UPDATE application_documents
                    SET document_json = $1::jsonb
                    WHERE collection_name = $2 AND document_id = $3
                    """,
                    json.dumps(document, default=_json_default),
                    collection_name,
                    row["document_id"],
                )
                return UpdateResult(1)

            if upsert:
                document = {
                    key: value
                    for key, value in update.get("$setOnInsert", {}).items()
                }
                for path, value in update.get("$set", {}).items():
                    _set_nested(document, path, value)
                document_id = self._document_id(collection_name, document)
                await connection.execute(
                    """
                    INSERT INTO application_documents
                        (collection_name, document_id, document_json)
                    VALUES ($1, $2, $3::jsonb)
                    """,
                    collection_name,
                    document_id,
                    json.dumps(document, default=_json_default),
                )
                return UpdateResult(1)
        return UpdateResult(0)


db = PostgreSQLStore()


async def initialize() -> None:
    await db.initialize()
