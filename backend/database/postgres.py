import json
from datetime import date, datetime, timezone
from typing import Any, AsyncIterator
from uuid import uuid4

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
                CREATE TABLE IF NOT EXISTS app_users (
                    user_id TEXT PRIMARY KEY,
                    normalized_email TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL CHECK (
                        role IN ('candidate', 'employee', 'admin', 'super_admin')
                    ),
                    candidate_id TEXT UNIQUE,
                    display_name TEXT NOT NULL,
                    email_verified BOOLEAN NOT NULL DEFAULT FALSE,
                    is_active BOOLEAN NOT NULL DEFAULT TRUE,
                    created_at TIMESTAMPTZ NOT NULL
                );
                ALTER TABLE app_users ALTER COLUMN candidate_id DROP NOT NULL;
                ALTER TABLE app_users ADD COLUMN IF NOT EXISTS team_leader_id TEXT;
                ALTER TABLE app_users DROP CONSTRAINT IF EXISTS app_users_role_check;
                ALTER TABLE app_users ADD CONSTRAINT app_users_role_check
                    CHECK (role IN ('candidate', 'employee', 'team_leader', 'admin', 'super_admin'));
                CREATE TABLE IF NOT EXISTS auth_sessions (
                    session_hash TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES app_users(user_id) ON DELETE CASCADE,
                    expires_at TIMESTAMPTZ NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL,
                    last_seen_at TIMESTAMPTZ NOT NULL
                );
                CREATE INDEX IF NOT EXISTS auth_sessions_user_idx
                    ON auth_sessions(user_id);
                CREATE INDEX IF NOT EXISTS auth_sessions_expiry_idx
                    ON auth_sessions(expires_at);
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
                    email TEXT,
                    account_status TEXT NOT NULL DEFAULT 'pending',
                    structured_profile JSONB NOT NULL DEFAULT '{}'::jsonb,
                    created_at TIMESTAMPTZ,
                    updated_at TIMESTAMPTZ
                );
                ALTER TABLE candidates ADD COLUMN IF NOT EXISTS email TEXT;
                ALTER TABLE candidates
                    ADD COLUMN IF NOT EXISTS account_status TEXT NOT NULL DEFAULT 'pending';
                CREATE UNIQUE INDEX IF NOT EXISTS candidates_email_unique_idx
                    ON candidates (lower(email)) WHERE email IS NOT NULL;
                CREATE TABLE IF NOT EXISTS employee_candidates (
                    employee_id TEXT NOT NULL,
                    candidate_id TEXT NOT NULL REFERENCES candidates(candidate_id) ON DELETE CASCADE,
                    assigned_by TEXT NOT NULL,
                    permissions JSONB NOT NULL DEFAULT '{"manage_documents":true,"manage_applications":true}'::jsonb,
                    created_at TIMESTAMPTZ NOT NULL,
                    PRIMARY KEY (employee_id, candidate_id)
                );
                CREATE INDEX IF NOT EXISTS employee_candidates_candidate_idx
                    ON employee_candidates(candidate_id);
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
                CREATE TABLE IF NOT EXISTS candidate_invites (
                    invite_hash TEXT PRIMARY KEY,
                    candidate_id TEXT NOT NULL REFERENCES candidates(candidate_id) ON DELETE CASCADE,
                    normalized_email TEXT NOT NULL,
                    expires_at TIMESTAMPTZ NOT NULL,
                    consumed_at TIMESTAMPTZ,
                    created_at TIMESTAMPTZ NOT NULL
                );
                CREATE INDEX IF NOT EXISTS candidate_invites_candidate_idx
                    ON candidate_invites(candidate_id);
                CREATE TABLE IF NOT EXISTS oauth_states (
                    state_hash TEXT PRIMARY KEY,
                    provider TEXT NOT NULL,
                    purpose TEXT NOT NULL,
                    user_id TEXT,
                    employee_id TEXT,
                    candidate_id TEXT,
                    pkce_verifier_encrypted TEXT NOT NULL,
                    expires_at TIMESTAMPTZ NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL
                );
                CREATE INDEX IF NOT EXISTS oauth_states_expiry_idx
                    ON oauth_states(expires_at);
                CREATE TABLE IF NOT EXISTS candidate_mailboxes (
                    mailbox_id TEXT PRIMARY KEY,
                    candidate_id TEXT NOT NULL REFERENCES candidates(candidate_id) ON DELETE CASCADE,
                    provider TEXT NOT NULL,
                    normalized_email TEXT NOT NULL,
                    refresh_token_encrypted TEXT NOT NULL,
                    granted_scopes TEXT[] NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL DEFAULT 'connected',
                    connected_at TIMESTAMPTZ NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL,
                    UNIQUE (candidate_id, provider)
                );
                CREATE INDEX IF NOT EXISTS candidate_mailboxes_candidate_idx
                    ON candidate_mailboxes(candidate_id);
                CREATE TABLE IF NOT EXISTS mail_sender_accounts (
                    sender_key TEXT PRIMARY KEY,
                    normalized_email TEXT NOT NULL,
                    refresh_token_encrypted TEXT NOT NULL,
                    granted_scopes TEXT[] NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL DEFAULT 'connected',
                    connected_at TIMESTAMPTZ NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL
                );
                CREATE TABLE IF NOT EXISTS application_tasks (
                    task_id TEXT PRIMARY KEY,
                    application_id TEXT NOT NULL REFERENCES applications(application_id) ON DELETE CASCADE,
                    status TEXT NOT NULL DEFAULT 'pending',
                    attempt INTEGER NOT NULL DEFAULT 0,
                    worker_id TEXT,
                    lease_until TIMESTAMPTZ,
                    last_error TEXT,
                    created_at TIMESTAMPTZ NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL,
                    UNIQUE(application_id)
                );
                CREATE INDEX IF NOT EXISTS application_tasks_status_idx
                    ON application_tasks(status, created_at);
                CREATE TABLE IF NOT EXISTS otp_requests (
                    request_id TEXT PRIMARY KEY,
                    candidate_id TEXT NOT NULL REFERENCES candidates(candidate_id) ON DELETE CASCADE,
                    application_id TEXT NOT NULL REFERENCES applications(application_id) ON DELETE CASCADE,
                    mailbox_id TEXT NOT NULL REFERENCES candidate_mailboxes(mailbox_id) ON DELETE CASCADE,
                    sender_domain TEXT NOT NULL,
                    requested_at TIMESTAMPTZ NOT NULL,
                    status TEXT NOT NULL,
                    completed_at TIMESTAMPTZ
                );
                CREATE INDEX IF NOT EXISTS otp_requests_application_idx
                    ON otp_requests(application_id, requested_at);
                CREATE TABLE IF NOT EXISTS audit_logs (
                    audit_id TEXT PRIMARY KEY,
                    actor_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    candidate_id TEXT,
                    application_id TEXT,
                    details JSONB NOT NULL DEFAULT '{}'::jsonb,
                    created_at TIMESTAMPTZ NOT NULL
                );
                CREATE INDEX IF NOT EXISTS audit_logs_actor_idx
                    ON audit_logs(actor_id, created_at);
                CREATE TABLE IF NOT EXISTS application_events (
                    event_id TEXT PRIMARY KEY,
                    application_id TEXT NOT NULL REFERENCES applications(application_id) ON DELETE CASCADE,
                    candidate_id TEXT NOT NULL REFERENCES candidates(candidate_id) ON DELETE CASCADE,
                    actor_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    details JSONB NOT NULL DEFAULT '{}'::jsonb,
                    created_at TIMESTAMPTZ NOT NULL
                );
                CREATE INDEX IF NOT EXISTS application_events_candidate_idx
                    ON application_events(candidate_id, created_at);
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

    async def create_candidate_account(
        self,
        email: str,
        password_hash: str,
        display_name: str,
    ) -> dict | None:
        await self.connect()
        assert self.pool is not None
        user_id = str(uuid4())
        new_candidate_id = str(uuid4())
        now = datetime.now(timezone.utc)
        structured_profile = {"full_name": display_name, "email": email}
        candidate_document = {
            "candidate_id": new_candidate_id,
            "email": email,
            "account_status": "active",
            "structured_profile": structured_profile,
            "created_at": now,
            "updated_at": now,
        }
        async with self.pool.acquire() as connection:
            async with connection.transaction():
                await connection.execute(
                    "SELECT pg_advisory_xact_lock(hashtext($1))",
                    f"candidate-account:{email}",
                )
                candidate = await connection.fetchrow(
                    """
                    SELECT candidate_id
                    FROM candidates
                    WHERE lower(email)=$1
                    FOR UPDATE
                    """,
                    email,
                )
                created_candidate = False
                if candidate:
                    candidate_id = candidate["candidate_id"]
                else:
                    candidate = await connection.fetchrow(
                        """
                        INSERT INTO candidates
                            (candidate_id, email, account_status, structured_profile,
                             created_at, updated_at)
                        VALUES ($1, $2, 'active', $3::jsonb, $4, $4)
                        ON CONFLICT (lower(email)) WHERE email IS NOT NULL DO NOTHING
                        RETURNING candidate_id
                        """,
                        new_candidate_id,
                        email,
                        json.dumps(structured_profile),
                        now,
                    )
                    if candidate:
                        candidate_id = candidate["candidate_id"]
                        created_candidate = True
                    else:
                        candidate = await connection.fetchrow(
                            """
                            SELECT candidate_id
                            FROM candidates
                            WHERE lower(email)=$1
                            FOR UPDATE
                            """,
                            email,
                        )
                        if not candidate:
                            raise RuntimeError("Candidate record disappeared during registration")
                        candidate_id = candidate["candidate_id"]

                user = await connection.fetchrow(
                    """
                    INSERT INTO app_users
                        (user_id, normalized_email, password_hash, role, candidate_id,
                         display_name, email_verified, created_at)
                    VALUES ($1, $2, $3, 'candidate', $4, $5, FALSE, $6)
                    ON CONFLICT (normalized_email) DO NOTHING
                    RETURNING user_id
                    """,
                    user_id,
                    email,
                    password_hash,
                    candidate_id,
                    display_name,
                    now,
                )
                if not user:
                    if created_candidate:
                        await connection.execute(
                            "DELETE FROM candidates WHERE candidate_id=$1",
                            candidate_id,
                        )
                    return None
                await connection.execute(
                    """
                    UPDATE candidates
                    SET account_status='active',
                        structured_profile=COALESCE(structured_profile, '{}'::jsonb)
                            || jsonb_build_object('full_name', $2::text, 'email', $3::text),
                        updated_at=$4
                    WHERE candidate_id=$1
                    """,
                    candidate_id,
                    display_name,
                    email,
                    now,
                )
                stored_candidate = await connection.fetchrow(
                    """
                    SELECT document_json
                    FROM application_documents
                    WHERE collection_name='candidates' AND document_id=$1
                    FOR UPDATE
                    """,
                    candidate_id,
                )
                if stored_candidate:
                    stored_document = stored_candidate["document_json"]
                    if isinstance(stored_document, str):
                        stored_document = json.loads(stored_document)
                    stored_document["email"] = email
                    stored_document["account_status"] = "active"
                    stored_document.setdefault("structured_profile", {}).update(
                        structured_profile
                    )
                    stored_document["updated_at"] = now
                    await connection.execute(
                        """
                        UPDATE application_documents
                        SET document_json=$1::jsonb
                        WHERE collection_name='candidates' AND document_id=$2
                        """,
                        json.dumps(stored_document, default=_json_default),
                        candidate_id,
                    )
                else:
                    candidate_document["candidate_id"] = candidate_id
                    await connection.execute(
                        """
                        INSERT INTO application_documents
                            (collection_name, document_id, document_json)
                        VALUES ('candidates', $1, $2::jsonb)
                        """,
                        candidate_id,
                        json.dumps(candidate_document, default=_json_default),
                    )
                await connection.execute(
                    """
                    UPDATE candidate_invites
                    SET consumed_at=$2
                    WHERE candidate_id=$1 AND consumed_at IS NULL
                    """,
                    candidate_id,
                    now,
                )
        return {
            "user_id": user_id,
            "candidate_id": candidate_id,
            "email": email,
            "name": display_name,
            "role": "candidate",
        }

    async def create_pending_candidate(
        self,
        employee_id: str,
        email: str,
        display_name: str,
    ) -> dict | None:
        await self.connect()
        assert self.pool is not None
        candidate_id = str(uuid4())
        now = datetime.now(timezone.utc)
        structured_profile = {"full_name": display_name, "email": email}
        candidate_document = {
            "candidate_id": candidate_id,
            "email": email,
            "account_status": "pending",
            "structured_profile": structured_profile,
            "created_at": now,
            "updated_at": now,
        }
        async with self.pool.acquire() as connection:
            async with connection.transaction():
                candidate = await connection.fetchrow(
                    """
                    INSERT INTO candidates
                        (candidate_id, email, account_status, structured_profile, created_at, updated_at)
                    VALUES ($1, $2, 'pending', $3::jsonb, $4, $4)
                    ON CONFLICT (lower(email)) WHERE email IS NOT NULL DO NOTHING
                    RETURNING candidate_id
                    """,
                    candidate_id,
                    email,
                    json.dumps(structured_profile),
                    now,
                )
                if not candidate:
                    return None
                await connection.execute(
                    """
                    INSERT INTO employee_candidates
                        (employee_id, candidate_id, assigned_by, created_at)
                    VALUES ($1, $2, $1, $3)
                    """,
                    employee_id,
                    candidate_id,
                    now,
                )
                await connection.execute(
                    """
                    INSERT INTO application_documents
                        (collection_name, document_id, document_json)
                    VALUES ('candidates', $1, $2::jsonb)
                    """,
                    candidate_id,
                    json.dumps(candidate_document, default=_json_default),
                )
        return candidate_document

    async def is_candidate_assigned(
        self,
        employee_id: str,
        candidate_id: str,
    ) -> bool:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            assigned = await connection.fetchval(
                """
                SELECT EXISTS (
                    SELECT 1
                    FROM employee_candidates
                    WHERE employee_id=$1 AND candidate_id=$2
                )
                """,
                employee_id,
                candidate_id,
            )
        return bool(assigned)

    async def list_assigned_candidates(self, employee_id: str) -> list[dict]:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            rows = await connection.fetch(
                """
                SELECT c.candidate_id, c.email, c.account_status,
                       c.structured_profile, ec.created_at AS assigned_at
                FROM employee_candidates AS ec
                JOIN candidates AS c ON c.candidate_id=ec.candidate_id
                WHERE ec.employee_id=$1
                ORDER BY ec.created_at DESC
                """,
                employee_id,
            )
        candidates = []
        for row in rows:
            candidate = dict(row)
            if isinstance(candidate["structured_profile"], str):
                candidate["structured_profile"] = json.loads(candidate["structured_profile"])
            candidates.append(candidate)
        return candidates

    async def remove_candidate_assignment(
        self,
        employee_id: str,
        candidate_id: str,
    ) -> bool:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            result = await connection.execute(
                """
                DELETE FROM employee_candidates
                WHERE employee_id=$1 AND candidate_id=$2
                """,
                employee_id,
                candidate_id,
            )
        return result.endswith("1")

    async def list_audit_logs(self, limit: int = 100) -> list[dict]:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            rows = await connection.fetch(
                """
                SELECT audit_id, actor_id, action, candidate_id, application_id,
                       details, created_at
                FROM audit_logs
                ORDER BY created_at DESC
                LIMIT $1
                """,
                limit,
            )
        result = []
        for row in rows:
            entry = dict(row)
            if isinstance(entry["details"], str):
                entry["details"] = json.loads(entry["details"])
            result.append(entry)
        return result

    async def get_candidate_account(self, email: str) -> dict | None:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            row = await connection.fetchrow(
                """
                SELECT user_id, normalized_email, password_hash, candidate_id,
                       display_name, role, email_verified
                FROM app_users
                WHERE normalized_email = $1 AND is_active = TRUE
                """,
                email,
            )
        return dict(row) if row else None

    async def create_staff_account(
        self,
        email: str,
        password_hash: str,
        display_name: str,
        role: str,
    ) -> dict | None:
        if role not in {"employee", "team_leader", "admin", "super_admin"}:
            raise ValueError("Unsupported staff role")
        await self.connect()
        assert self.pool is not None
        user_id = str(uuid4())
        now = datetime.now(timezone.utc)
        async with self.pool.acquire() as connection:
            row = await connection.fetchrow(
                """
                INSERT INTO app_users
                    (user_id, normalized_email, password_hash, role, display_name,
                     email_verified, created_at)
                VALUES ($1,$2,$3,$4,$5,TRUE,$6)
                ON CONFLICT (normalized_email) DO NOTHING
                RETURNING user_id, role
                """,
                user_id,
                email,
                password_hash,
                role,
                display_name,
                now,
            )
        return dict(row) if row else None

    async def ensure_bootstrap_super_admin(
        self,
        email: str,
        password_hash: str,
    ) -> None:
        await self.connect()
        assert self.pool is not None
        now = datetime.now(timezone.utc)
        async with self.pool.acquire() as connection:
            await connection.execute(
                """
                INSERT INTO app_users
                    (user_id, normalized_email, password_hash, role, display_name,
                     email_verified, created_at)
                VALUES ($1,$2,$3,'super_admin',$2,TRUE,$4)
                ON CONFLICT (normalized_email) DO NOTHING
                """,
                str(uuid4()),
                email,
                password_hash,
                now,
            )

    async def remove_candidate_demo_account(self) -> None:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            demo = await connection.fetchrow(
                """
                SELECT candidate_id
                FROM app_users
                WHERE normalized_email='candidate.demo@example.com'
                  AND role='candidate'
                """
            )
            candidate_id = demo["candidate_id"] if demo else None
            if candidate_id:
                await connection.execute(
                    "DELETE FROM employee_candidates WHERE candidate_id=$1",
                    candidate_id,
                )
            await connection.execute(
                "DELETE FROM auth_sessions WHERE user_id IN "
                "(SELECT user_id FROM app_users WHERE normalized_email='candidate.demo@example.com')"
            )
            await connection.execute(
                "DELETE FROM app_users "
                "WHERE normalized_email='candidate.demo@example.com' "
                "AND role='candidate'"
            )
            if candidate_id:
                await connection.execute(
                    "DELETE FROM candidates WHERE candidate_id=$1",
                    candidate_id,
                )
            await connection.execute(
                "DELETE FROM candidates WHERE lower(email)='candidate.demo@example.com'"
            )

    async def assign_all_active_candidates_to_demo_employee(self) -> None:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            await connection.execute(
                """
                INSERT INTO employee_candidates
                    (employee_id, candidate_id, assigned_by, created_at)
                SELECT 'demo-employee', c.candidate_id, 'demo-employee', now()
                FROM candidates AS c
                JOIN app_users AS u
                  ON u.candidate_id=c.candidate_id
                 AND u.role='candidate'
                 AND u.is_active=TRUE
                WHERE c.account_status='active'
                  AND lower(c.email)<> 'candidate.demo@example.com'
                ON CONFLICT (employee_id, candidate_id) DO NOTHING
                """
            )

    async def assign_candidate(
        self,
        employee_id: str,
        candidate_id: str,
        assigned_by: str,
    ) -> bool:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            result = await connection.execute(
                """
                INSERT INTO employee_candidates
                    (employee_id, candidate_id, assigned_by, created_at)
                SELECT $1, c.candidate_id, $3, $4
                FROM candidates AS c
                JOIN app_users AS u ON u.user_id=$1 AND u.role='employee'
                WHERE c.candidate_id=$2
                ON CONFLICT (employee_id, candidate_id) DO NOTHING
                """,
                employee_id,
                candidate_id,
                assigned_by,
                datetime.now(timezone.utc),
            )
        return result.endswith("1")

    async def list_staff_accounts(self) -> list[dict]:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            rows = await connection.fetch(
                """
                SELECT user_id, normalized_email, display_name, role, team_leader_id,
                       is_active, created_at
                FROM app_users
                WHERE role IN ('employee', 'team_leader', 'admin', 'super_admin')
                ORDER BY created_at
                """
            )
        return [dict(row) for row in rows]

    async def assign_team_leader(
        self,
        employee_id: str,
        team_leader_id: str,
    ) -> bool:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            result = await connection.fetchrow(
                """
                UPDATE app_users
                SET team_leader_id=$2
                WHERE user_id=$1 AND role='employee'
                  AND EXISTS (
                      SELECT 1 FROM app_users
                      WHERE user_id=$2 AND role='team_leader'
                  )
                RETURNING user_id
                """,
                employee_id,
                team_leader_id,
            )
        return bool(result)

    async def list_team_leader_candidates(
        self,
        team_leader_id: str,
    ) -> list[dict]:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            rows = await connection.fetch(
                """
                SELECT c.candidate_id, c.email, c.account_status,
                       c.structured_profile, ec.created_at AS assigned_at,
                       ec.employee_id, u.display_name AS employee_name
                FROM app_users AS u
                JOIN employee_candidates AS ec ON ec.employee_id=u.user_id
                JOIN candidates AS c ON c.candidate_id=ec.candidate_id
                WHERE u.role='employee' AND u.team_leader_id=$1
                ORDER BY ec.created_at DESC
                """,
                team_leader_id,
            )
        candidates = []
        for row in rows:
            candidate = dict(row)
            if isinstance(candidate["structured_profile"], str):
                candidate["structured_profile"] = json.loads(candidate["structured_profile"])
            candidates.append(candidate)
        return candidates

    async def list_team_leader_applications(
        self,
        team_leader_id: str,
    ) -> list[dict]:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            rows = await connection.fetch(
                """
                SELECT a.*, ec.employee_id,
                       u.display_name AS employee_name
                FROM applications AS a
                JOIN employee_candidates AS ec ON ec.candidate_id=a.candidate_id
                JOIN app_users AS u ON u.user_id=ec.employee_id
                WHERE u.role='employee' AND u.team_leader_id=$1
                ORDER BY a.updated_at DESC NULLS LAST
                """,
                team_leader_id,
            )
        return [dict(row) for row in rows]

    async def list_all_candidates(self) -> list[dict]:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            rows = await connection.fetch(
                """
                SELECT candidate_id, email, account_status, structured_profile,
                       created_at, updated_at
                FROM candidates
                ORDER BY created_at DESC
                """
            )
        candidates = []
        for row in rows:
            candidate = dict(row)
            if isinstance(candidate["structured_profile"], str):
                candidate["structured_profile"] = json.loads(candidate["structured_profile"])
            candidates.append(candidate)
        return candidates

    async def write_audit_log(
        self,
        actor_id: str,
        action: str,
        candidate_id: str | None = None,
        application_id: str | None = None,
        details: dict | None = None,
    ) -> None:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            await connection.execute(
                """
                INSERT INTO audit_logs
                    (audit_id, actor_id, action, candidate_id, application_id, details, created_at)
                VALUES ($1,$2,$3,$4,$5,$6::jsonb,$7)
                """,
                str(uuid4()),
                actor_id,
                action,
                candidate_id,
                application_id,
                json.dumps(details or {}, default=_json_default),
                datetime.now(timezone.utc),
            )

    async def create_auth_session(
        self,
        session_hash: str,
        user_id: str,
        expires_at: datetime,
    ) -> None:
        await self.connect()
        assert self.pool is not None
        now = datetime.now(timezone.utc)
        async with self.pool.acquire() as connection:
            await connection.execute(
                """
                INSERT INTO auth_sessions
                    (session_hash, user_id, expires_at, created_at, last_seen_at)
                VALUES ($1, $2, $3, $4, $4)
                """,
                session_hash,
                user_id,
                expires_at,
                now,
            )

    async def get_auth_session(self, session_hash: str) -> dict | None:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            row = await connection.fetchrow(
                """
                SELECT s.user_id, u.normalized_email AS email, u.role,
                       u.candidate_id, u.display_name AS name,
                       (CASE WHEN u.role IN ('employee','admin','super_admin')
                             THEN u.user_id ELSE NULL END) AS employee_id,
                       u.email_verified
                FROM auth_sessions AS s
                JOIN app_users AS u ON u.user_id = s.user_id
                WHERE s.session_hash = $1
                  AND s.expires_at > now()
                  AND u.is_active = TRUE
                """,
                session_hash,
            )
        return dict(row) if row else None

    async def create_candidate_invite(
        self,
        invite_hash: str,
        candidate_id: str,
        normalized_email: str,
        expires_at: datetime,
    ) -> None:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            async with connection.transaction():
                locked_candidate = await connection.fetchval(
                    "SELECT candidate_id FROM candidates WHERE candidate_id=$1 FOR UPDATE",
                    candidate_id,
                )
                if not locked_candidate:
                    raise ValueError("Cannot invite a candidate that does not exist")
                now = datetime.now(timezone.utc)
                await connection.execute(
                    """
                    UPDATE candidate_invites
                    SET consumed_at=$2
                    WHERE candidate_id=$1 AND consumed_at IS NULL
                    """,
                    candidate_id,
                    now,
                )
                await connection.execute(
                    """
                    INSERT INTO candidate_invites
                        (invite_hash, candidate_id, normalized_email, expires_at, created_at)
                    VALUES ($1, $2, $3, $4, $5)
                    """,
                    invite_hash,
                    candidate_id,
                    normalized_email,
                    expires_at,
                    now,
                )

    async def revoke_candidate_invite(self, invite_hash: str) -> None:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            await connection.execute(
                "DELETE FROM candidate_invites WHERE invite_hash=$1 AND consumed_at IS NULL",
                invite_hash,
            )

    async def get_candidate_invite(self, invite_hash: str) -> dict | None:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            row = await connection.fetchrow(
                """
                SELECT i.candidate_id, i.normalized_email,
                       c.structured_profile
                FROM candidate_invites AS i
                JOIN candidates AS c ON c.candidate_id=i.candidate_id
                WHERE i.invite_hash=$1
                  AND i.expires_at > now()
                  AND i.consumed_at IS NULL
                """,
                invite_hash,
            )
        if not row:
            return None
        invite = dict(row)
        if isinstance(invite["structured_profile"], str):
            invite["structured_profile"] = json.loads(invite["structured_profile"])
        return invite

    async def get_candidate_email(self, candidate_id: str) -> str | None:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            return await connection.fetchval(
                "SELECT email FROM candidates WHERE candidate_id=$1",
                candidate_id,
            )

    async def mark_candidate_email_verified(self, candidate_id: str) -> bool:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            result = await connection.execute(
                """
                UPDATE app_users
                SET email_verified=TRUE
                WHERE candidate_id=$1 AND role='candidate'
                """,
                candidate_id,
            )
        return result.endswith("1")

    async def get_candidate_mailbox_by_provider(
        self,
        candidate_id: str,
        provider: str,
    ) -> dict | None:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            row = await connection.fetchrow(
                """
                SELECT mailbox_id, candidate_id, provider, normalized_email,
                       refresh_token_encrypted, granted_scopes, status
                FROM candidate_mailboxes
                WHERE candidate_id=$1 AND provider=$2 AND status='connected'
                """,
                candidate_id,
                provider,
            )
        return dict(row) if row else None

    async def create_otp_request(
        self,
        request_id: str,
        candidate_id: str,
        application_id: str,
        mailbox_id: str,
        sender_domain: str,
        requested_at: datetime,
    ) -> None:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            await connection.execute(
                """
                INSERT INTO otp_requests
                    (request_id, candidate_id, application_id, mailbox_id,
                     sender_domain, requested_at, status)
                VALUES ($1,$2,$3,$4,$5,$6,'pending')
                """,
                request_id,
                candidate_id,
                application_id,
                mailbox_id,
                sender_domain,
                requested_at,
            )

    async def update_otp_request_status(
        self,
        request_id: str,
        status: str,
        completed_at: datetime | None = None,
    ) -> None:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            await connection.execute(
                """
                UPDATE otp_requests
                SET status=$2, completed_at=$3
                WHERE request_id=$1
                """,
                request_id,
                status,
                completed_at,
            )

    async def complete_candidate_invite(
        self,
        invite_hash: str,
        normalized_email: str,
        password_hash: str,
        display_name: str,
    ) -> dict | None:
        await self.connect()
        assert self.pool is not None
        user_id = str(uuid4())
        now = datetime.now(timezone.utc)
        async with self.pool.acquire() as connection:
            async with connection.transaction():
                invite = await connection.fetchrow(
                    """
                    SELECT i.candidate_id, i.normalized_email
                    FROM candidate_invites AS i
                    WHERE i.invite_hash=$1
                      AND i.normalized_email=$2
                      AND i.expires_at > now()
                      AND i.consumed_at IS NULL
                    FOR UPDATE
                    """,
                    invite_hash,
                    normalized_email,
                )
                if not invite:
                    return None
                candidate_id = invite["candidate_id"]
                user = await connection.fetchrow(
                    """
                    INSERT INTO app_users
                        (user_id, normalized_email, password_hash, role, candidate_id,
                         display_name, email_verified, created_at)
                    VALUES ($1, $2, $3, 'candidate', $4, $5, TRUE, $6)
                    ON CONFLICT (normalized_email) DO NOTHING
                    RETURNING user_id
                    """,
                    user_id,
                    normalized_email,
                    password_hash,
                    candidate_id,
                    display_name,
                    now,
                )
                if not user:
                    return None
                await connection.execute(
                    """
                    UPDATE candidates
                    SET account_status='active',
                        structured_profile=COALESCE(structured_profile, '{}'::jsonb)
                            || jsonb_build_object('email', $2::text),
                        updated_at=$3
                    WHERE candidate_id=$1
                    """,
                    candidate_id,
                    normalized_email,
                    now,
                )
                stored_candidate = await connection.fetchrow(
                    """
                    SELECT document_json
                    FROM application_documents
                    WHERE collection_name='candidates' AND document_id=$1
                    FOR UPDATE
                    """,
                    candidate_id,
                )
                if stored_candidate:
                    candidate_document = stored_candidate["document_json"]
                    if isinstance(candidate_document, str):
                        candidate_document = json.loads(candidate_document)
                    candidate_document["account_status"] = "active"
                    candidate_document.setdefault("structured_profile", {})["email"] = normalized_email
                    candidate_document["updated_at"] = now
                    await connection.execute(
                        """
                        UPDATE application_documents
                        SET document_json=$1::jsonb
                        WHERE collection_name='candidates' AND document_id=$2
                        """,
                        json.dumps(candidate_document, default=_json_default),
                        candidate_id,
                    )
                await connection.execute(
                    """
                    UPDATE candidate_invites
                    SET consumed_at=$2
                    WHERE invite_hash=$1
                    """,
                    invite_hash,
                    now,
                )
        return {
            "user_id": user_id,
            "candidate_id": candidate_id,
            "email": normalized_email,
            "name": display_name,
            "role": "candidate",
        }

    async def create_oauth_state(
        self,
        state_hash: str,
        provider: str,
        purpose: str,
        user_id: str | None,
        employee_id: str | None,
        candidate_id: str | None,
        encrypted_verifier: str,
        expires_at: datetime,
    ) -> None:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            await connection.execute(
                """
                INSERT INTO oauth_states
                    (state_hash, provider, purpose, user_id, employee_id, candidate_id,
                     pkce_verifier_encrypted, expires_at, created_at)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)
                """,
                state_hash,
                provider,
                purpose,
                user_id,
                employee_id,
                candidate_id,
                encrypted_verifier,
                expires_at,
                datetime.now(timezone.utc),
            )

    async def consume_oauth_state(self, state_hash: str) -> dict | None:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            row = await connection.fetchrow(
                """
                DELETE FROM oauth_states
                WHERE state_hash=$1 AND expires_at > now()
                RETURNING provider, purpose, user_id, employee_id, candidate_id,
                          pkce_verifier_encrypted
                """,
                state_hash,
            )
        return dict(row) if row else None

    async def save_candidate_mailbox(
        self,
        mailbox_id: str,
        candidate_id: str,
        provider: str,
        email: str,
        encrypted_refresh_token: str,
        scopes: list[str],
    ) -> None:
        await self.connect()
        assert self.pool is not None
        now = datetime.now(timezone.utc)
        async with self.pool.acquire() as connection:
            await connection.execute(
                """
                INSERT INTO candidate_mailboxes
                    (mailbox_id, candidate_id, provider, normalized_email,
                     refresh_token_encrypted, granted_scopes, status, connected_at, updated_at)
                VALUES ($1,$2,$3,$4,$5,$6,'connected',$7,$7)
                ON CONFLICT (candidate_id, provider)
                DO UPDATE SET mailbox_id=EXCLUDED.mailbox_id,
                              normalized_email=EXCLUDED.normalized_email,
                              refresh_token_encrypted=EXCLUDED.refresh_token_encrypted,
                              granted_scopes=EXCLUDED.granted_scopes,
                              status='connected',
                              updated_at=EXCLUDED.updated_at
                """,
                mailbox_id,
                candidate_id,
                provider,
                email,
                encrypted_refresh_token,
                scopes,
                now,
            )

    async def list_candidate_mailboxes(self, candidate_id: str) -> list[dict]:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            rows = await connection.fetch(
                """
                SELECT mailbox_id, provider, normalized_email, granted_scopes,
                       status, connected_at, updated_at
                FROM candidate_mailboxes
                WHERE candidate_id=$1
                ORDER BY provider
                """,
                candidate_id,
            )
        return [dict(row) for row in rows]

    async def get_candidate_mailbox(
        self,
        candidate_id: str,
        mailbox_id: str,
    ) -> dict | None:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            row = await connection.fetchrow(
                """
                SELECT mailbox_id, candidate_id, provider, normalized_email,
                       refresh_token_encrypted, granted_scopes, status
                FROM candidate_mailboxes
                WHERE candidate_id=$1 AND mailbox_id=$2 AND status='connected'
                """,
                candidate_id,
                mailbox_id,
            )
        return dict(row) if row else None

    async def disconnect_candidate_mailbox(
        self,
        candidate_id: str,
        mailbox_id: str,
    ) -> bool:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            result = await connection.execute(
                """
                UPDATE candidate_mailboxes
                SET status='revoked', refresh_token_encrypted='', updated_at=$3
                WHERE candidate_id=$1 AND mailbox_id=$2
                """,
                candidate_id,
                mailbox_id,
                datetime.now(timezone.utc),
            )
        return result.endswith("1")

    async def save_mail_sender_account(
        self,
        sender_key: str,
        email: str,
        encrypted_refresh_token: str,
        scopes: list[str],
    ) -> None:
        await self.connect()
        assert self.pool is not None
        now = datetime.now(timezone.utc)
        async with self.pool.acquire() as connection:
            await connection.execute(
                """
                INSERT INTO mail_sender_accounts
                    (sender_key, normalized_email, refresh_token_encrypted,
                     granted_scopes, status, connected_at, updated_at)
                VALUES ($1,$2,$3,$4,'connected',$5,$5)
                ON CONFLICT (sender_key)
                DO UPDATE SET normalized_email=EXCLUDED.normalized_email,
                              refresh_token_encrypted=EXCLUDED.refresh_token_encrypted,
                              granted_scopes=EXCLUDED.granted_scopes,
                              status='connected',
                              updated_at=EXCLUDED.updated_at
                """,
                sender_key,
                email,
                encrypted_refresh_token,
                scopes,
                now,
            )

    async def get_mail_sender_account(self, sender_key: str) -> dict | None:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            row = await connection.fetchrow(
                """
                SELECT sender_key, normalized_email, refresh_token_encrypted,
                       granted_scopes, status
                FROM mail_sender_accounts
                WHERE sender_key=$1 AND status='connected'
                """,
                sender_key,
            )
        return dict(row) if row else None

    async def revoke_auth_session(self, session_hash: str) -> None:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            await connection.execute(
                "DELETE FROM auth_sessions WHERE session_hash = $1",
                session_hash,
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

    async def delete_resume(self, resume_id: str, candidate_id: str) -> bool:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            # Delete from the dedicated resumes table
            result = await connection.execute(
                "DELETE FROM resumes WHERE resume_id = $1 AND candidate_id = $2",
                resume_id,
                candidate_id,
            )
            # Also delete from the application_documents JSON store
            await connection.execute(
                """
                DELETE FROM application_documents
                WHERE collection_name = 'resumes'
                  AND document_json->>'resume_id' = $1
                """,
                resume_id,
            )
        return result.endswith("1")

    async def delete_supporting_document(self, document_id: str, candidate_id: str) -> bool:
        await self.connect()
        assert self.pool is not None
        async with self.pool.acquire() as connection:
            # Delete from the dedicated supporting_documents table
            result = await connection.execute(
                "DELETE FROM supporting_documents WHERE document_id = $1 AND candidate_id = $2",
                document_id,
                candidate_id,
            )
            # Also delete from the application_documents JSON store
            await connection.execute(
                """
                DELETE FROM application_documents
                WHERE collection_name = 'supporting_documents'
                  AND document_json->>'document_id' = $1
                """,
                document_id,
            )
        return result.endswith("1")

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
