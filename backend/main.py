from contextlib import asynccontextmanager
from datetime import datetime, timezone
import ipaddress
import logging
from pathlib import Path
from uuid import uuid4
import asyncio, secrets
from fastapi import FastAPI, UploadFile, File, Form, Header, HTTPException, BackgroundTasks, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, HttpUrl
from playwright.async_api import Browser, Page, Playwright, async_playwright
from playwright.async_api import Error as PlaywrightError
from backend.config import DEMO_EMAIL, DEMO_PASSWORD, settings
from backend.database.mongo import db, initialize
from backend.browser.fill import advance_if_page_valid, fill_safe
from backend.browser.form_inspector import (
    fill_login_email,
    has_cookie_consent_banner,
    has_application_fields,
    inspect,
    open_application_form,
    wait_for_authentication,
    wait_for_authentication_or_application_fields,
    wait_for_application_fields,
    wait_for_cookie_consent,
)
from backend.browser.portal_detector import detect
from backend.services.resume_parser import extract, merge_profile, profile
from backend.services.field_mapper import LocalLLMError
from backend.utils.url_validation import validate_job_url

logger = logging.getLogger(__name__)
browser_sessions: dict[str, tuple[Playwright, Browser, Page]] = {}
queued_application_ids: set[str] = set()
running_application_ids: set[str] = set()
MANUAL_SUBMISSION_STATUSES = {
    "Ready for review",
    "Opened for manual entry",
    "Awaiting final approval",
    "Requires manual intervention",
}
@asynccontextmanager
async def lifespan(app):
    await initialize()
    Path(settings.upload_dir).mkdir(parents=True, exist_ok=True)
    try:
        yield
    finally:
        sessions = list(browser_sessions.values())
        browser_sessions.clear()
        for playwright, browser, _ in sessions:
            if browser.is_connected():
                await browser.close()
            await playwright.stop()
app=FastAPI(title="Job Application Assistant",version="0.1.0",lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["Authorization", "Content-Type"],
    allow_credentials=True,
)

@app.middleware("http")
async def use_local_api_cookie(request: Request, call_next):
    cookie_token=request.cookies.get("api_token")
    if cookie_token and not request.headers.get("authorization"):
        headers=list(request.scope["headers"])
        headers.append((b"authorization",f"Bearer {cookie_token}".encode()))
        request.scope["headers"]=headers
    return await call_next(request)

async def auth(authorization: str|None):
    if not settings.api_token or not secrets.compare_digest((authorization or "").removeprefix("Bearer "),settings.api_token): raise HTTPException(401,"Bearer token required")
    return "local-user"
class BatchIn(BaseModel): candidate_id:str; resume_id:str; urls:list[str]
class ProfileIn(BaseModel): profile:dict
class AnswersIn(BaseModel): answers:dict[str,str]
class ApprovalIn(BaseModel): approved:bool
class SessionLogin(BaseModel):
    email: str
    password: str

@app.get('/api/health')
async def health():
    try: await db.command("ping"); mongo=True
    except Exception: mongo=False
    return {"status":"ok" if mongo else "degraded","mongodb":mongo}
@app.post('/api/session/login')
async def session_login(body:SessionLogin,request:Request,response:Response):
    client_host=request.client.host if request.client else ""
    try:
        if not ipaddress.ip_address(client_host).is_loopback:
            raise HTTPException(403,"Demo login is available only from this machine")
    except ValueError:
        raise HTTPException(403,"Demo login is available only from this machine")
    email_matches=secrets.compare_digest(body.email.strip().casefold(),DEMO_EMAIL)
    password_matches=secrets.compare_digest(body.password.strip(),DEMO_PASSWORD)
    if not email_matches or not password_matches:
        raise HTTPException(401,"Invalid demo email or password. Use the credentials shown below the login form.")
    response.set_cookie(
        "api_token",
        settings.api_token,
        httponly=True,
        secure=request.url.scheme=="https",
        samesite="strict",
        path="/api",
    )
    return {"name":"Demo User"}
@app.post('/api/session/logout')
async def session_logout(request:Request,response:Response):
    response.delete_cookie(
        "api_token",
        httponly=True,
        secure=request.url.scheme=="https",
        samesite="strict",
        path="/api",
    )
    return {"status":"ok"}
@app.post('/api/resume/upload')
async def upload(file:UploadFile=File(...),authorization:str|None=Header(None)):
    owner=await auth(authorization)
    name=Path(file.filename or "resume").name
    if Path(name).suffix.lower() not in {'.pdf','.docx'}: raise HTTPException(415,"PDF or DOCX required")
    data=await file.read(settings.max_upload_mb*1024*1024+1)
    if len(data)>settings.max_upload_mb*1024*1024: raise HTTPException(413,"Resume exceeds size limit")
    rid=str(uuid4()); path=Path(settings.upload_dir)/f"{rid}{Path(name).suffix.lower()}"; path.write_bytes(data)
    try: text=extract(path)
    except Exception as e: path.unlink(missing_ok=True); raise HTTPException(422,f"Could not parse resume: {e}")
    doc={"resume_id":rid,"candidate_id":owner,"original_filename":name,"file_path":str(path),"extracted_text":text,"parsed_profile":profile(text),"upload_timestamp":datetime.now(timezone.utc)}
    await db.resumes.insert_one(doc); return {k:v for k,v in doc.items() if k not in ('_id','file_path','extracted_text')}
@app.get('/api/resume/{resume_id}')
async def get_resume(resume_id:str,authorization:str|None=Header(None)):
    owner=await auth(authorization); d=await db.resumes.find_one({"resume_id":resume_id,"candidate_id":owner},{"_id":0,"file_path":0,"extracted_text":0})
    if not d: raise HTTPException(404,"Resume not found")
    return d
@app.put('/api/resume/{resume_id}/profile')
async def edit_resume(resume_id:str,body:ProfileIn,authorization:str|None=Header(None)):
    owner=await auth(authorization); r=await db.resumes.update_one({"resume_id":resume_id,"candidate_id":owner},{"$set":{"parsed_profile":body.profile}})
    if not r.matched_count: raise HTTPException(404,"Resume not found")
    return {"resume_id":resume_id,"profile":body.profile}
@app.post('/api/candidate/profile')
async def candidate(body:ProfileIn,authorization:str|None=Header(None)):
    owner=await auth(authorization); await db.candidates.update_one({"candidate_id":owner},{"$set":{"candidate_id":owner,"structured_profile":body.profile,"updated_at":datetime.now(timezone.utc)},"$setOnInsert":{"created_at":datetime.now(timezone.utc)}},upsert=True); return {"candidate_id":owner,"profile":body.profile}
@app.get('/api/candidate/profile/{candidate_id}')
async def candidate_get(candidate_id:str,authorization:str|None=Header(None)):
    owner=await auth(authorization)
    if owner!=candidate_id: raise HTTPException(403,"Forbidden")
    d=await db.candidates.find_one({"candidate_id":owner},{"_id":0}); return d or {"candidate_id":owner,"structured_profile":{}}
@app.put('/api/candidate/profile/{candidate_id}')
async def candidate_put(candidate_id:str,body:ProfileIn,authorization:str|None=Header(None)):
    owner=await auth(authorization)
    if owner!=candidate_id: raise HTTPException(403,"Forbidden")
    return await candidate(body,authorization)

@app.get('/api/candidates/summary')
async def candidate_summaries(authorization:str|None=Header(None)):
    owner=await auth(authorization)
    application_counts={}
    async for application in db.applications.find(
        {"candidate_id":owner},
        {"resume_id":1,"application_status":1,"submission_confirmation":1},
    ):
        counts=application_counts.setdefault(
            application["resume_id"],
            {"applications_sent":0,"pending_count":0,"successful_count":0},
        )
        status=application.get("application_status")
        if status in {"Submitting","Submitted"}:
            counts["applications_sent"]+=1
        if status=="Submitted" and application.get("submission_confirmation"):
            counts["successful_count"]+=1
        elif status in {
            "Pending",
            "Opening application page",
            "Waiting for manual consent",
            "Waiting for manual login",
            "Matching application fields with AI",
            "Ready for review",
            "Opened for manual entry",
            "Awaiting final approval",
            "Requires manual intervention",
        }:
            counts["pending_count"]+=1

    summaries={}
    async for resume in db.resumes.find(
        {"candidate_id":owner},
        {"resume_id":1,"parsed_profile.full_name":1},
    ):
        profile=resume.get("parsed_profile") or {}
        name=str(profile.get("full_name") or "Unnamed candidate").strip() or "Unnamed candidate"
        key=name.casefold()
        summary=summaries.setdefault(key,{
            "name":name,
            "applications_sent":0,
            "pending_count":0,
            "successful_count":0,
        })
        for field,count in application_counts.get(resume["resume_id"],{}).items():
            summary[field]+=count

    candidates=sorted(summaries.values(),key=lambda item:item["name"].casefold())
    return {"candidates":candidates}

def queue_application(aid: str, background: BackgroundTasks) -> bool:
    if aid in queued_application_ids or aid in running_application_ids:
        return False
    queued_application_ids.add(aid)
    background.add_task(run_application, aid)
    return True


async def run_application(aid:str):
    queued_application_ids.discard(aid)
    if aid in running_application_ids:
        return
    running_application_ids.add(aid)
    try:
        await _run_application(aid)
    finally:
        running_application_ids.discard(aid)


async def _run_application(aid:str):
    a=await db.applications.find_one({"application_id":aid})
    if not a: return
    await db.applications.update_one({"application_id":aid},{"$set":{"application_status":"Opening application page","updated_at":datetime.now(timezone.utc)}})
    playwright = None
    browser = None
    keep_browser_open = False
    try:
        resume = await db.resumes.find_one(
            {"resume_id": a["resume_id"], "candidate_id": a["candidate_id"]},
            {"parsed_profile": 1, "extracted_text": 1, "file_path": 1},
        )
        if not resume:
            raise RuntimeError("The reviewed resume profile could not be found.")
        resume_text = resume.get("extracted_text") or ""
        resume_profile = merge_profile(
            resume_text,
            resume.get("parsed_profile") or {},
        )

        playwright = await async_playwright().start()
        browser = await playwright.chromium.launch(headless=False)
        context = await browser.new_context()

        async def guard_navigation(route, request):
            if request.is_navigation_request():
                try:
                    await asyncio.to_thread(validate_job_url, request.url)
                except HTTPException:
                    await route.abort()
                    return
            await route.continue_()

        await context.route("**/*", guard_navigation)
        page = await context.new_page()
        await page.goto(a["job_url"], wait_until="domcontentloaded", timeout=30000)
        await page.bring_to_front()

        async def mark_page_closed(stage: str):
            await db.applications.update_one(
                {"application_id": aid},
                {"$set": {
                    "application_status": "Opened for manual entry",
                    "error_details": (
                        f"The Playwright page was closed during {stage}. "
                        "Start a new attempt to continue; no credentials were stored."
                    ),
                    "updated_at": datetime.now(timezone.utc),
                }},
            )

        async def wait_for_manual_cookie_consent(current_page: Page) -> bool:
            if current_page.is_closed():
                await mark_page_closed("cookie consent")
                return False
            if not await has_cookie_consent_banner(current_page):
                return not current_page.is_closed()

            await db.applications.update_one(
                {"application_id": aid},
                {"$set": {
                    "application_status": "Waiting for manual consent",
                    "error_details": (
                        "Choose Accept All or Reject All in the Playwright window. "
                        "Automation will continue when the cookie banner closes."
                    ),
                    "updated_at": datetime.now(timezone.utc),
                }},
            )
            await current_page.bring_to_front()
            if await wait_for_cookie_consent(current_page):
                return True
            await mark_page_closed("cookie consent")
            return False

        async def open_application_page(current_page: Page) -> Page | None:
            try:
                opened_page = await open_application_form(current_page)
            except PlaywrightError:
                if current_page.is_closed():
                    await mark_page_closed("application navigation")
                    return None
                raise
            if opened_page.is_closed():
                await mark_page_closed("application navigation")
                return None
            return opened_page

        if not await wait_for_manual_cookie_consent(page):
            return
        opened_page = await open_application_page(page)
        if opened_page is None:
            return
        page = opened_page

        async def continue_after_login_check(current_page: Page) -> tuple[bool, list[dict]]:
            if not await wait_for_manual_cookie_consent(current_page):
                return False, []
            manual_login_required, current_fields = (
                await wait_for_authentication_or_application_fields(current_page)
            )
            if current_page.is_closed():
                await mark_page_closed("application preparation")
                return False, []
            if not manual_login_required:
                return True, current_fields

            await fill_login_email(
                current_page,
                str(resume_profile.get("email") or "").strip(),
            )
            if current_page.is_closed():
                await mark_page_closed("sign-in")
                return False, []
            await db.applications.update_one(
                {"application_id": aid},
                {"$set": {
                    "application_status": "Waiting for manual login",
                    "error_details": (
                        "The resume email was filled when available. Enter any password or "
                        "verification code manually in the Playwright window. These credentials "
                        "are not collected or stored; automation will continue after sign-in."
                    ),
                    "updated_at": datetime.now(timezone.utc),
                }},
            )
            await current_page.bring_to_front()
            if not await wait_for_authentication(current_page):
                await db.applications.update_one(
                    {"application_id": aid},
                    {"$set": {
                        "application_status": "Opened for manual entry",
                        "error_details": (
                            "The Playwright page was closed before sign-in completed. "
                            "Start a new attempt to continue; no credentials were stored."
                        ),
                        "updated_at": datetime.now(timezone.utc),
                    }},
                )
                return False, []
            if not await wait_for_manual_cookie_consent(current_page):
                return False, []
            current_fields = await wait_for_application_fields(
                current_page,
                timeout_ms=15000,
            )
            if current_page.is_closed():
                await mark_page_closed("application preparation")
                return False, []
            return True, current_fields

        authentication_complete, fields = await continue_after_login_check(page)
        if not authentication_complete:
            return
        if not has_application_fields(fields):
            opened_page = await open_application_page(page)
            if opened_page is None:
                return
            page = opened_page
            authentication_complete, fields = await continue_after_login_check(page)
            if not authentication_complete:
                return
            if not has_application_fields(fields):
                fields = await wait_for_application_fields(page, timeout_ms=15000)
        await db.applications.update_one(
            {"application_id":aid},
            {"$set":{
                "application_status":"Matching application fields with AI",
                "updated_at":datetime.now(timezone.utc),
            }},
        )
        advanced_pages = 0
        try:
            filled = []
            llm_message = ""
            for _ in range(5):
                if not has_application_fields(fields):
                    break
                page_filled = await fill_safe(
                    page,
                    fields,
                    resume_text,
                    resume_profile,
                    resume_path=str(resume.get("file_path") or ""),
                )
                filled.extend(page_filled)
                advanced = await advance_if_page_valid(page)
                if not advanced:
                    break
                advanced_pages += 1
                try:
                    fields = await inspect(page)
                except PlaywrightError:
                    break
                if not has_application_fields(fields):
                    break
        except LocalLLMError as error:
            filled = []
            llm_message = f" Local LLM unavailable: {error}"
        await page.bring_to_front()
        status = "Ready for review" if filled else "Opened for manual entry"
        if not has_application_fields(fields):
            details = (
                "The job page opened, but no application fields appeared after checking "
                "for an Apply link. Open the application form manually. Nothing was submitted."
            )
        elif filled:
            details = (
                f"Found {len(fields)} fields and filled {len(filled)} with matching resume "
                f"facts. Page validation completed"
                + (f" and {advanced_pages} validated Next/Continue step(s) were opened." if advanced_pages else "; Next/Continue was not activated.")
                + f" Review the form; nothing was submitted.{llm_message}"
            )
        else:
            details = (
                f"Found {len(fields)} fields, but none had a verified resume match. "
                f"Complete the remaining fields manually; nothing was submitted.{llm_message}"
            )
        await db.applications.update_one(
            {"application_id": aid},
            {"$set": {
                "portal_type": detect(page.url),
                "application_status": status,
                "filled_field_count": len(filled),
                "field_count": len(fields),
                "filled_field_labels": [item["label"] for item in filled],
                "error_details": details,
                "updated_at": datetime.now(timezone.utc),
            }},
        )
        browser_sessions[aid] = (playwright, browser, page)

        def release_browser_session():
            session = browser_sessions.pop(aid, None)
            if session:
                asyncio.create_task(session[0].stop())

        page.on("close", release_browser_session)
        browser.on("disconnected", release_browser_session)
        keep_browser_open = True
    except Exception as e:
        logger.exception("Could not open or fill application %s", aid)
        await db.applications.update_one({"application_id":aid},{"$set":{"application_status":"Failed","error_details":str(e),"updated_at":datetime.now(timezone.utc)}})
    finally:
        if not keep_browser_open:
            if browser and browser.is_connected():
                await browser.close()
            if playwright:
                await playwright.stop()

@app.post('/api/applications/start')
async def start(body:BatchIn,background:BackgroundTasks,authorization:str|None=Header(None)):
    owner=await auth(authorization)
    if body.candidate_id!=owner: raise HTTPException(403,"Forbidden")
    if not body.urls or len(body.urls)>20: raise HTTPException(422,"Provide 1–20 job URLs")
    resume=await db.resumes.find_one({"resume_id":body.resume_id,"candidate_id":owner})
    if not resume: raise HTTPException(404,"Resume not found")
    urls=list(dict.fromkeys(validate_job_url(url) for url in body.urls))
    bid=str(uuid4()); now=datetime.now(timezone.utc); ids=[]
    for url in urls:
        aid=str(uuid4())
        ids.append(aid)
        await db.applications.insert_one({
            "application_id":aid,
            "batch_id":bid,
            "candidate_id":owner,
            "resume_id":body.resume_id,
            "job_url":url,
            "company_name":None,
            "job_title":None,
            "portal_type":None,
            "application_status":"Pending",
            "extracted_questions":[],
            "mapped_answers":[],
            "missing_information":[],
            "approval_status":"Not requested",
            "submission_confirmation":None,
            "created_at":now,
            "updated_at":now,
        })
        queue_application(aid,background)

    await db.batches.insert_one({
        "batch_id":bid,
        "candidate_id":owner,
        "application_ids":ids,
        "total_applications":len(ids),
        "completed_applications":0,
        "failed_applications":0,
        "overall_status":"Processing",
        "created_at":now,
    })
    return {
        "batch_id":bid,
        "application_ids":ids,
        "status":"Processing",
    }
@app.get('/api/applications/batch/{batch_id}')
async def batch_get(batch_id:str,authorization:str|None=Header(None)):
    owner=await auth(authorization); b=await db.batches.find_one({"batch_id":batch_id,"candidate_id":owner},{"_id":0})
    if not b: raise HTTPException(404,"Batch not found")
    application_ids=b.get("application_ids",[])
    b['applications']=[{k:v for k,v in x.items() if k!='_id'} async for x in db.applications.find({"candidate_id":owner,"application_id":{"$in":application_ids}})]; return b
@app.get('/api/applications/{application_id}')
async def application_get(application_id:str,authorization:str|None=Header(None)):
    owner=await auth(authorization); d=await db.applications.find_one({"application_id":application_id,"candidate_id":owner},{"_id":0})
    if not d: raise HTTPException(404,"Application not found")
    return d
@app.post('/api/applications/{application_id}/cancel')
async def cancel(application_id:str,authorization:str|None=Header(None)):
    owner=await auth(authorization); r=await db.applications.update_one({"application_id":application_id,"candidate_id":owner,"application_status":{"$nin":["Submitted","Submitting"]}},{"$set":{"application_status":"Cancelled","updated_at":datetime.now(timezone.utc)}})
    if not r.matched_count: raise HTTPException(409,"Cannot cancel; application missing or already submitting")
    return {"status":"Cancelled"}
@app.post('/api/applications/{application_id}/confirm-submission')
async def confirm_submission(application_id:str,authorization:str|None=Header(None)):
    owner=await auth(authorization)
    application=await db.applications.find_one({"application_id":application_id,"candidate_id":owner})
    if not application: raise HTTPException(404,"Application not found")
    if application.get("application_status")=="Submitted" and application.get("submission_confirmation"):
        return {"status":"Submitted","already_confirmed":True}
    if application.get("application_status") not in MANUAL_SUBMISSION_STATUSES:
        raise HTTPException(409,"Only an opened application can be marked as manually submitted")
    confirmed_at=datetime.now(timezone.utc)
    result=await db.applications.update_one(
        {
            "application_id":application_id,
            "candidate_id":owner,
            "application_status":{"$in":list(MANUAL_SUBMISSION_STATUSES)},
        },
        {"$set":{
            "application_status":"Submitted",
            "submission_confirmation":confirmed_at,
            "approval_status":"Manually confirmed",
            "updated_at":confirmed_at,
        }},
    )
    if not result.matched_count:
        raise HTTPException(409,"Application status changed; refresh and try again")
    return {"status":"Submitted","already_confirmed":False}
@app.get('/api/applications/{application_id}/questions')
async def questions(application_id:str,authorization:str|None=Header(None)):
    a=await application_get(application_id,authorization); return {"questions":a.get("missing_information",[])}
@app.post('/api/applications/{application_id}/answers')
async def answers(application_id:str,body:AnswersIn,authorization:str|None=Header(None)):
    owner=await auth(authorization); a=await db.applications.find_one({"application_id":application_id,"candidate_id":owner})
    if not a: raise HTTPException(404,"Application not found")
    await db.applications.update_one({"application_id":application_id},{"$set":{"user_answers":body.answers,"application_status":"Awaiting final approval","updated_at":datetime.now(timezone.utc)}})
    return {"status":"Awaiting final approval"}
@app.get('/api/applications/{application_id}/review')
async def review(application_id:str,authorization:str|None=Header(None)):
    a=await application_get(application_id,authorization)
    return {"company_name":a.get("company_name"),"job_title":a.get("job_title"),"job_url":a["job_url"],"resume_id":a["resume_id"],"answers":a.get("mapped_answers",[]),"user_answers":a.get("user_answers",{}),"missing_fields":a.get("missing_information",[]),"warnings":a.get("warnings",[]),"status":a["application_status"]}
@app.post('/api/applications/{application_id}/approve')
async def approve(application_id:str,authorization:str|None=Header(None)):
    owner=await auth(authorization); a=await db.applications.find_one({"application_id":application_id,"candidate_id":owner})
    if not a: raise HTTPException(404,"Application not found")
    if a["application_status"]!="Awaiting final approval": raise HTTPException(409,"Application is not ready for approval")
    # Approval is recorded, but the submitter remains disabled until a portal-specific verified submit flow exists.
    await db.applications.update_one({"application_id":application_id},{"$set":{"approval_status":"Approved","application_status":"Requires manual intervention","error_details":"Submission adapter is not configured; no submission was attempted.","updated_at":datetime.now(timezone.utc)}})
    return {"status":"Requires manual intervention","submitted":False}
@app.post('/api/applications/{application_id}/reject')
async def reject(application_id:str,authorization:str|None=Header(None)):
    owner=await auth(authorization); r=await db.applications.update_one({"application_id":application_id,"candidate_id":owner,"application_status":"Awaiting final approval"},{"$set":{"approval_status":"Rejected","application_status":"Cancelled","updated_at":datetime.now(timezone.utc)}})
    if not r.matched_count: raise HTTPException(409,"Application is not awaiting approval")
    return {"status":"Cancelled"}
@app.get('/api/applications/{application_id}/status')
async def status(application_id:str,authorization:str|None=Header(None)):
    a=await application_get(application_id,authorization); return {"application_id":application_id,"status":a["application_status"],"error_details":a.get("error_details")}
@app.get('/api/applications/batch/{batch_id}/status')
async def batch_status(batch_id:str,authorization:str|None=Header(None)):
    b=await batch_get(batch_id,authorization); return {"batch_id":batch_id,"applications":[{"application_id":a["application_id"],"status":a["application_status"]} for a in b["applications"]]}
