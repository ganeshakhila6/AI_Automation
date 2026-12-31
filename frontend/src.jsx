import React, { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import './style.css';

const API_BASE = '/api';
const MIN_PASSWORD_LENGTH = 6;

/* ── Helpers ────────────────────────────────────────── */
function splitName(value) {
  const parts = value.trim().split(/\s+/).filter(Boolean);
  return {
    first_name: parts[0] || null,
    last_name: parts.length > 1 ? parts.slice(1).join(' ') : null,
  };
}

function getInitials(name) {
  const parts = (name || '').trim().split(/\s+/);
  if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase();
  return (parts[0]?.[0] || '?').toUpperCase();
}

function roleLabel(role) {
  if (!role) return '';
  return role.replace('_', ' ');
}

/* ── Inline SVG icons ───────────────────────────────── */
const Icons = {
  Logo: () => (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M20 7H4a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V9a2 2 0 0 0-2-2Z"/>
      <path d="M16 21V5a2 2 0 0 0-2-2h-4a2 2 0 0 0-2 2v16"/>
    </svg>
  ),
  Apply: () => (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <rect x="8" y="2" width="8" height="4" rx="1" ry="1"/>
      <path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/>
      <path d="m9 14 2 2 4-4"/>
    </svg>
  ),
  Candidates: () => (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/>
      <circle cx="9" cy="7" r="4"/>
      <path d="M23 21v-2a4 4 0 0 0-3-3.87"/>
      <path d="M16 3.13a4 4 0 0 1 0 7.75"/>
    </svg>
  ),
  Admin: () => (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>
    </svg>
  ),
  Logout: () => (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/>
      <polyline points="16 17 21 12 16 7"/>
      <line x1="21" y1="12" x2="9" y2="12"/>
    </svg>
  ),
  User: () => (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/>
      <circle cx="12" cy="7" r="4"/>
    </svg>
  ),
  Mail: () => (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <rect x="2" y="4" width="20" height="16" rx="2"/>
      <path d="m22 7-8.97 5.7a1.94 1.94 0 0 1-2.06 0L2 7"/>
    </svg>
  ),
  File: () => (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>
      <polyline points="14 2 14 8 20 8"/>
    </svg>
  ),
  Link: () => (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/>
      <path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/>
    </svg>
  ),
  Refresh: () => (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <polyline points="23 4 23 10 17 10"/>
      <path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/>
    </svg>
  ),
  Plus: () => (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <line x1="12" y1="5" x2="12" y2="19"/>
      <line x1="5" y1="12" x2="19" y2="12"/>
    </svg>
  ),
  Trash: () => (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <polyline points="3 6 5 6 21 6"/>
      <path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/>
    </svg>
  ),
  Check: () => (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
      <polyline points="20 6 9 17 4 12"/>
    </svg>
  ),
  X: () => (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <line x1="18" y1="6" x2="6" y2="18"/>
      <line x1="6" y1="6" x2="18" y2="18"/>
    </svg>
  ),
};

/* ── Status pill helper ─────────────────────────────── */
function statusClass(status) {
  if (!status) return '';
  const s = status.toLowerCase();
  if (s.includes('success') || s.includes('submitted') || s.includes('approved') || s.includes('confirmed')) return 'success';
  if (s.includes('error') || s.includes('fail') || s.includes('reject')) return 'error';
  if (s.includes('pending') || s.includes('review') || s.includes('manual')) return 'pending';
  if (s.includes('approval')) return 'waiting';
  if (s.includes('matching') || s.includes('opening') || s.includes('starting')) return 'processing';
  return '';
}

/* ════════════════════════════════════════════════════════
   MAIN APP
   ════════════════════════════════════════════════════════ */
function App() {
  const [loggedIn, setLoggedIn] = useState(false);
  const [role, setRole] = useState(null);
  const [isDemoAccount, setIsDemoAccount] = useState(false);
  const [authMode, setAuthMode] = useState('employee');
  const [registeringCandidate, setRegisteringCandidate] = useState(false);
  const [inviteToken, setInviteToken] = useState(() => (
    new URLSearchParams(window.location.search).get('invite') || ''
  ));
  const [candidateDashboard, setCandidateDashboard] = useState(null);
  const [mailboxes, setMailboxes] = useState([]);
  const [adminUsers, setAdminUsers] = useState([]);
  const [adminCandidates, setAdminCandidates] = useState([]);
  const [auditEvents, setAuditEvents] = useState([]);
  const [teamLeaderDashboard, setTeamLeaderDashboard] = useState(null);
  const [adminApplications, setAdminApplications] = useState([]);
  const [staffForm, setStaffForm] = useState({ name: '', email: '', password: '', role: 'employee' });
  const [assignmentForm, setAssignmentForm] = useState({ employee_id: '', candidate_id: '' });
  const [teamLeaderAssignment, setTeamLeaderAssignment] = useState({
    employee_id: '',
    team_leader_id: '',
  });
  const [name, setName] = useState('');
  const [candidateName, setCandidateName] = useState('');
  const [firstName, setFirstName] = useState('');
  const [lastName, setLastName] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [resume, setResume] = useState('');
  const [resumeDetails, setResumeDetails] = useState(null);
  const [supportingDocument, setSupportingDocument] = useState('');
  const [supportingDocumentDetails, setSupportingDocumentDetails] = useState(null);
  const [profile, setProfile] = useState(null);
  const [urls, setUrls] = useState(['']);
  const [batch, setBatch] = useState(null);
  const [batchStatus, setBatchStatus] = useState(null);
  const [apps, setApps] = useState([]);
  const [candidates, setCandidates] = useState([]);
  const [assignedCandidates, setAssignedCandidates] = useState([]);
  const [selectedCandidateId, setSelectedCandidateId] = useState('');
  const [message, setMessage] = useState('');
  const [starting, setStarting] = useState(false);
  const [activePage, setActivePage] = useState('apply');
  const hasJobUrls = urls.some((url) => url.trim());

  /* ── API helper ─────────────────────────────────── */
  const api = async (path, options = {}) => {
    let response;
    try {
      response = await fetch(`${API_BASE}${path}`, {
        ...options,
        credentials: 'include',
        headers: {
          ...(options.body instanceof FormData ? {} : { 'Content-Type': 'application/json' }),
          ...options.headers,
        },
      });
    } catch {
      throw Error('Cannot reach the API. Start the backend in a second terminal and try again.');
    }
    let data;
    try {
      data = await response.json();
    } catch {
      if (response.status >= 500)
        throw Error('API backend is unavailable. Start it with: python -m uvicorn backend.main:app --host 127.0.0.1 --port 8001');
      throw Error('The API returned an invalid response. Check that the backend is running.');
    }
    if (!response.ok) {
      const error = Error(data.detail || 'Request failed');
      error.status = response.status;
      throw error;
    }
    return data;
  };

  /* ── Data fetchers ──────────────────────────────── */
  async function refreshCandidates(candidateName = name) {
    try {
      const data = await api('/candidates/summary');
      if (!Array.isArray(data.candidates)) throw Error('Candidate summary response was invalid.');
      const displayName = candidateName.trim();
      const listed = data.candidates.some(
        (c) => c.name.toLocaleLowerCase() === displayName.toLocaleLowerCase(),
      );
      setCandidates(
        displayName && !listed
          ? [{ name: displayName, applications_sent: 0, pending_count: 0, successful_count: 0 }, ...data.candidates]
          : data.candidates,
      );
    } catch (error) {
      setMessage(error.message);
    }
  }

  async function refreshAssignedCandidates() {
    try {
      const data = await api('/employee/candidates');
      const filtered = (data.candidates || []).filter(
        (c) =>
          c.candidate_id !== 'local-user' &&
          c.candidate_id !== 'candidate-demo-id' &&
          (c.email || '').toLocaleLowerCase() !== 'candidate.demo@example.com',
      );
      setAssignedCandidates(filtered);
      if (!filtered.some((c) => c.candidate_id === selectedCandidateId)) {
        setSelectedCandidateId(filtered[0]?.candidate_id || '');
        if (filtered[0]) {
          await loadEmployeeCandidate(filtered[0].candidate_id);
        } else {
          setName(''); setFirstName(''); setLastName('');
          setResume(''); setResumeDetails(null);
          setSupportingDocument(''); setSupportingDocumentDetails(null);
          setProfile(null); setBatch(null); setApps([]);
        }
      }
    } catch (error) {
      setMessage(error.message);
    }
  }

  async function refreshCandidateDashboard() {
    try {
      const data = await api('/candidate/dashboard');
      setCandidateDashboard(data);
      const mailboxData = await api('/candidate/mailboxes');
      setMailboxes(mailboxData.mailboxes || []);
    } catch (error) {
      setMessage(error.message);
    }
  }

  async function connectMailbox(provider) {
    try {
      const data = await api(`/candidate/mailboxes/${provider}/authorize`, { method: 'POST' });
      window.location.assign(data.authorization_url);
    } catch (error) {
      setMessage(error.message);
    }
  }

  async function refreshAdminData() {
    try {
      const [users, candidateData, auditData, applicationData] = await Promise.all([
        api('/admin/users'),
        api('/admin/candidates'),
        api('/admin/audit?limit=100'),
        api('/admin/applications'),
      ]);
      setAdminUsers(users.users);
      setAdminCandidates(candidateData.candidates);
      setAuditEvents(auditData.events);
      setAdminApplications(applicationData.applications);
    } catch (error) {
      setMessage(error.message);
    }
  }

  async function refreshTeamLeaderDashboard() {
    try {
      const data = await api('/team-leader/dashboard');
      setTeamLeaderDashboard(data);
    } catch (error) {
      setMessage(error.message);
    }
  }

  async function createStaff() {
    try {
      await api('/admin/users', { method: 'POST', body: JSON.stringify(staffForm) });
      setStaffForm({ name: '', email: '', password: '', role: 'employee' });
      setMessage('Staff account created.');
      await refreshAdminData();
    } catch (error) {
      setMessage(error.message);
    }
  }

  async function assignCandidate() {
    try {
      await api('/admin/assignments', { method: 'POST', body: JSON.stringify(assignmentForm) });
      setMessage('Candidate assignment updated.');
      await refreshAdminData();
    } catch (error) {
      setMessage(error.message);
    }
  }

  async function assignTeamLeader() {
    try {
      await api('/admin/team-leaders/assign', {
        method: 'POST',
        body: JSON.stringify(teamLeaderAssignment),
      });
      setMessage('Team leader assignment updated.');
      await refreshAdminData();
    } catch (error) {
      setMessage(error.message);
    }
  }

  async function loadEmployeeCandidate(candidateId) {
    setSelectedCandidateId(candidateId);
    setResume(''); setResumeDetails(null);
    setSupportingDocument(''); setSupportingDocumentDetails(null);
    setProfile(null); setBatch(null); setApps([]);
    if (!candidateId) { setName(''); setFirstName(''); setLastName(''); return; }
    try {
      const data = await api(`/employee/candidates/${candidateId}`);
      const cp = data.candidate?.structured_profile || {};
      const displayName = cp.full_name || data.candidate?.email || '';
      const nameParts = splitName(displayName);
      setName(displayName);
      setFirstName(nameParts.first_name || '');
      setLastName(nameParts.last_name || '');
      setProfile(cp);
      setResume(data.resume?.resume_id || '');
      setResumeDetails(data.resume || null);
      setSupportingDocument(data.supporting_document?.document_id || '');
      setSupportingDocumentDetails(data.supporting_document || null);
      if (data.supporting_document?.parsed_profile) {
        setProfile((cur) => ({
          ...(cur || {}),
          ...data.supporting_document.parsed_profile,
          supporting_document: {
            document_id: data.supporting_document.document_id,
            original_filename: data.supporting_document.original_filename,
            parsed_profile: data.supporting_document.parsed_profile,
          },
        }));
      }
    } catch (error) {
      setMessage(error.message);
    }
  }

  /* ── Auth ───────────────────────────────────────── */
  async function login() {
    if (!email.trim() || !password) { setMessage('Enter your email and password.'); return; }
    try {
      const path =
        authMode === 'candidate' && registeringCandidate ? '/session/register' : '/session/login';
      const session = await api(path, {
        method: 'POST',
        body: JSON.stringify({
          email: email.trim(),
          password,
          login_role: authMode,
          ...(path === '/session/register' ? { name: candidateName.trim() } : {}),
        }),
      });
      const displayName = session.name;
      const parts = splitName(displayName);
      setName(displayName);
      setFirstName(parts.first_name || '');
      setLastName(parts.last_name || '');
      setEmail(session.email);
      setRole(session.role);
      setIsDemoAccount(Boolean(session.is_demo_account));
      setLoggedIn(true);
      setMessage('');
      setPassword('');
      if (path === '/session/register') {
        setInviteToken('');
        window.history.replaceState({}, '', window.location.pathname);
      }
      if (session.role === 'employee') {
        await Promise.all([refreshCandidates(displayName), refreshAssignedCandidates()]);
      } else if (session.role === 'candidate') {
        await refreshCandidateDashboard();
      } else if (session.role === 'team_leader') {
        await refreshTeamLeaderDashboard();
      } else if (session.role === 'admin' || session.role === 'super_admin') {
        await refreshAdminData();
      }
    } catch (error) {
      setMessage(error.message);
    }
  }

  /* ── On mount ───────────────────────────────────── */
  useEffect(() => {
    if (inviteToken) {
      setAuthMode('candidate');
      setRegisteringCandidate(true);
      api(`/session/invitation?token=${encodeURIComponent(inviteToken)}`)
        .then((invite) => { setEmail(invite.email || ''); setCandidateName(invite.name || ''); })
        .catch((error) => setMessage(error.message));
    }
    const oauthResult = new URLSearchParams(window.location.search);
    if (oauthResult.has('mailbox') || oauthResult.has('sender')) {
      setMessage(
        oauthResult.get('mailbox') === 'connected' || oauthResult.get('sender') === 'connected'
          ? 'Mailbox connection completed.'
          : 'Mailbox connection did not complete. Check provider configuration and try again.',
      );
      window.history.replaceState({}, '', window.location.pathname);
    }
    api('/session/me')
      .then((session) => {
        const displayName = session.name || '';
        const parts = splitName(displayName);
        setLoggedIn(true);
        setRole(session.role);
        setIsDemoAccount(Boolean(session.is_demo_account));
        setEmail(session.email || '');
        setName(displayName);
        setFirstName(parts.first_name || '');
        setLastName(parts.last_name || '');
        if (session.role === 'employee') {
          refreshCandidates(displayName);
          refreshAssignedCandidates();
        } else if (session.role === 'candidate') {
          refreshCandidateDashboard();
        } else if (session.role === 'team_leader') {
          refreshTeamLeaderDashboard();
        } else if (session.role === 'admin' || session.role === 'super_admin') {
          refreshAdminData();
        }
      })
      .catch((error) => { if (error.status !== 401) setMessage(error.message); });
  }, []);

  useEffect(() => {
    if (!loggedIn) return undefined;
    const refresh = () => {
      if (role === 'team_leader') refreshTeamLeaderDashboard();
      if (role === 'admin' || role === 'super_admin') refreshAdminData();
      if (role === 'candidate') refreshCandidateDashboard();
    };
    const interval = window.setInterval(refresh, 15000);
    return () => window.clearInterval(interval);
  }, [loggedIn, role]);

  async function logout() {
    try { await api('/session/logout', { method: 'POST' }); } catch (error) { setMessage(error.message); }
    finally {
      setLoggedIn(false); setRole(null); setIsDemoAccount(false);
      setResume(''); setResumeDetails(null);
      setSupportingDocument(''); setSupportingDocumentDetails(null);
      setProfile(null); setBatch(null); setApps([]);
      setCandidates([]); setAssignedCandidates([]); setSelectedCandidateId('');
      setUrls(['']); setName(''); setFirstName(''); setLastName('');
      setEmail(''); setCandidateName('');
    }
  }

  /* ── File uploads ───────────────────────────────── */
  async function upload(file) {
    try {
      const form = new FormData();
      form.append('file', file);
      form.append('candidate_id', role === 'candidate' ? '' : selectedCandidateId);
      const data = await api('/resume/upload', { method: 'POST', body: form });
      setResume(data.resume_id);
      setResumeDetails({ resume_id: data.resume_id, original_filename: data.original_filename, upload_timestamp: data.upload_timestamp });
      const parsedProfile = { ...data.parsed_profile };
      const cName = [firstName.trim(), lastName.trim()].filter(Boolean).join(' ').trim() || name.trim() || parsedProfile.full_name || '';
      if (cName) Object.assign(parsedProfile, { full_name: cName, ...splitName(cName) });
      setProfile((cur) => {
        const sd = cur?.supporting_document;
        return { ...parsedProfile, ...(sd?.parsed_profile || {}), ...(sd ? { supporting_document: sd } : {}) };
      });
      const cParts = splitName(cName);
      if (cName) { setName(cName); setFirstName(cParts.first_name || ''); setLastName(cParts.last_name || ''); }
      if (role === 'candidate') await refreshCandidateDashboard();
      setMessage('Resume parsed — review and correct the fields below.');
    } catch (error) {
      setMessage(error.message);
    }
  }

  async function uploadSupportingDocument(file) {
    try {
      const form = new FormData();
      form.append('file', file);
      form.append('candidate_id', role === 'candidate' ? '' : selectedCandidateId);
      const data = await api('/supporting-document/upload', { method: 'POST', body: form });
      setSupportingDocument(data.document_id);
      setSupportingDocumentDetails({ document_id: data.document_id, original_filename: data.original_filename, upload_timestamp: data.upload_timestamp });
      setProfile((cur) => ({
        ...(cur || {}),
        ...(data.parsed_profile || {}),
        supporting_document: {
          document_id: data.document_id,
          original_filename: data.original_filename,
          parsed_profile: data.parsed_profile || {},
          extracted_text: data.extracted_text || '',
        },
      }));
      if (role === 'candidate') await refreshCandidateDashboard();
      setMessage('Supporting candidate document parsed and stored.');
    } catch (error) {
      setMessage(error.message);
    }
  }

  async function save() {
    try {
      await api(`/resume/${resume}/profile`, { method: 'PUT', body: JSON.stringify({ profile }) });
      setMessage('Reviewed profile saved.');
      await refreshCandidates();
    } catch (error) {
      setMessage(error.message);
    }
  }

  /* ── Applications ───────────────────────────────── */
  async function refresh(id = batch) {
    if (!id) return;
    try {
      const data = await api(`/applications/batch/${id}`);
      setApps(data.applications);
      setBatch(id);
      setBatchStatus(data.overall_status || 'Processing');
    } catch (error) {
      setMessage(error.message);
    }
  }

  useEffect(() => {
    if (!batch) return undefined;
    const interval = window.setInterval(() => { refresh(batch); }, 2000);
    return () => window.clearInterval(interval);
  }, [batch]);

  async function start() {
    const jobUrls = urls.map((u) => u.trim()).filter(Boolean);
    if (!selectedCandidateId) { setMessage('Select a real candidate before starting applications.'); return; }
    if (!resume) { setMessage('Upload a candidate resume before starting.'); return; }
    if (!jobUrls.length) { setMessage('Enter at least one HTTPS job application URL.'); return; }
    setStarting(true);
    setMessage('Opening the job page and matching empty fields to resume facts with the local LLM…');
    try {
      await api(`/resume/${resume}/profile`, { method: 'PUT', body: JSON.stringify({ profile }) });
      const data = await api('/applications/start', {
        method: 'POST',
        body: JSON.stringify({ candidate_id: selectedCandidateId, resume_id: resume, supporting_document_id: supportingDocument, urls: jobUrls }),
      });
      setBatch(data.batch_id);
      setBatchStatus(data.status || 'Processing');
      await refresh(data.batch_id);
      await refreshCandidates();
      const skipped = [];
      if (data.duplicate_url_count) {
        skipped.push(`${data.duplicate_url_count} duplicate link${data.duplicate_url_count === 1 ? '' : 's'} skipped`);
      }
      const emptyUrlCount = urls.length - jobUrls.length;
      if (emptyUrlCount) {
        skipped.push(`${emptyUrlCount} empty URL field${emptyUrlCount === 1 ? '' : 's'} ignored`);
      }
      setMessage(
        `Queued ${data.total_applications} unique application${data.total_applications === 1 ? '' : 's'} from ${jobUrls.length} non-empty link${jobUrls.length === 1 ? '' : 's'}. ` +
        `${skipped.length ? `${skipped.join('; ')}. ` : ''}` +
        'Pages run sequentially; a manual step on one application will not block the remaining links.',
      );
    } catch (error) {
      setMessage(error.message);
    } finally {
      setStarting(false);
    }
  }

  async function act(id, suffix) {
    try {
      const data = await api(`/applications/${id}/${suffix}`, { method: 'POST', body: JSON.stringify({}) });
      setMessage(suffix === 'confirm-submission' ? 'Manual submission recorded.' : JSON.stringify(data));
      await refresh();
      await refreshCandidates();
    } catch (error) {
      setMessage(error.message);
    }
  }

  /* ══════════════════════════════════════════════════
     LOGIN PAGE
     ══════════════════════════════════════════════════ */
  if (!loggedIn) {
    return (
      <div className="login-centered">
        <div className="login-shell">
          <div className="login-card">
          {/* Logo mark */}
          <div className="login-logo">
            <div className="login-logo-icon"><Icons.Logo /></div>
            <span className="login-logo-name">Job Assistant</span>
          </div>

          {/* Role tabs */}
          <div className="login-tabs">
            <button
              className={`login-tab${authMode === 'employee' ? ' active' : ''}`}
              type="button"
              onClick={() => { setAuthMode('employee'); setRegisteringCandidate(false); setMessage(''); }}
            >
              Employee
            </button>
            <button
              className={`login-tab${authMode === 'team_leader' ? ' active' : ''}`}
              type="button"
              onClick={() => { setAuthMode('team_leader'); setRegisteringCandidate(false); setMessage(''); }}
            >
              Team Leader
            </button>
            <button
              className={`login-tab${authMode === 'admin' ? ' active' : ''}`}
              type="button"
              onClick={() => { setAuthMode('admin'); setRegisteringCandidate(false); setMessage(''); }}
            >
              Admin
            </button>
            <button
              className={`login-tab${authMode === 'candidate' ? ' active' : ''}`}
              type="button"
              onClick={() => { setAuthMode('candidate'); setMessage(''); }}
            >
              Candidate
            </button>
          </div>

          {/* Title */}
          <h2 className="login-title">
            {authMode === 'employee' || authMode === 'team_leader' || authMode === 'admin'
              ? 'Welcome back'
              : registeringCandidate ? 'Create account' : 'Sign in'}
          </h2>
          <p className="login-subtitle">
            {authMode === 'candidate' && registeringCandidate
              ? 'Create your candidate account to continue.'
              : 'Sign in to continue to your account.'}
          </p>

          {/* Form */}
          <form className="login-form" autoComplete="off" onSubmit={(e) => { e.preventDefault(); login(); }}>
            {authMode === 'candidate' && registeringCandidate && (
              <label>
                Full name
                <input type="text" autoComplete="name" maxLength={120} placeholder="Your full name"
                  value={candidateName} onChange={(e) => setCandidateName(e.target.value)} required />
              </label>
            )}
            <label>
              Email
              <input type="email" autoComplete="username" autoFocus
                placeholder="you@example.com"
                value={email} onChange={(e) => setEmail(e.target.value)} required />
            </label>
            <label>
              Password
              <input type="password"
                autoComplete={registeringCandidate ? 'new-password' : 'current-password'}
                minLength={authMode === 'candidate' && registeringCandidate ? MIN_PASSWORD_LENGTH : undefined}
                maxLength={1024} placeholder="Enter your password"
                value={password} onChange={(e) => setPassword(e.target.value)} required />
            </label>

            <button className="login-submit" type="submit"
              disabled={!email.trim() || !password || (authMode === 'candidate' && registeringCandidate && !candidateName.trim())}>
              {authMode === 'candidate' && registeringCandidate ? 'Create account' : 'Sign in'}
            </button>
          </form>

          {/* Secondary actions */}
          <div className="login-footer-actions">
            {authMode === 'employee' || authMode === 'team_leader' ? (
              <button type="button" className="login-ghost"
                onClick={() => { setEmail('demo@example.com'); setPassword('DemoPass123!'); setMessage(''); }}>
                Use demo credentials
              </button>
            ) : authMode === 'candidate' ? (
              <button type="button" className="login-ghost"
                onClick={() => { setRegisteringCandidate(!registeringCandidate); setMessage(''); }}>
                {registeringCandidate ? 'Already have an account? Sign in' : "Don't have an account? Register"}
              </button>
            ) : (
              <p className="login-admin-note">
                To enable the first Super Admin, set <code>BOOTSTRAP_SUPER_ADMIN_EMAIL</code> and
                {' '}<code>BOOTSTRAP_SUPER_ADMIN_PASSWORD</code> in the backend <code>.env</code>,
                then restart the API. Credentials are never displayed here.
              </p>
            )}
          </div>
          </div>

          <section className="login-showcase" aria-label="Job Application Assistant">
            <span className="login-showcase-eyebrow">SMARTER APPLICATION WORKFLOW</span>
            <h2>Your next role starts here.</h2>
            <p>Build your profile, automate job applications, and track every submission in one workspace.</p>
          </section>
        </div>

        {message && <aside className="login-feedback">{message}</aside>}
      </div>
    );
  }

  /* ══════════════════════════════════════════════════
     ADMIN / SUPER_ADMIN VIEW
     ══════════════════════════════════════════════════ */
  if (role === 'admin' || role === 'super_admin') {
    const employees = adminUsers.filter((u) => u.role === 'employee');
    return (
      <div className="app-shell">
        <Sidebar name={name} role={role} onLogout={logout} activePage="admin" />
        <main className="main-content">
          <div className="page-header">
            <div className="page-eyebrow"><Icons.Admin /> Administration</div>
            <h1>Admin Dashboard</h1>
            <p>Manage staff accounts, candidate assignments, and review audit history.</p>
          </div>

          {/* Create staff (super_admin only) */}
          {role === 'super_admin' && (
            <div className="card">
              <div className="card-header">
                <div className="card-header-left">
                  <div className="card-icon"><Icons.User /></div>
                  <div>
                    <h2 className="card-title">Create staff account</h2>
                    <p className="card-subtitle">Add an employee, team leader, or admin to the system.</p>
                  </div>
                </div>
              </div>
              <form onSubmit={(e) => { e.preventDefault(); createStaff(); }}>
                <div className="form-row form-row-3">
                  <label>Name<input value={staffForm.name} required
                    onChange={(e) => setStaffForm({ ...staffForm, name: e.target.value })} /></label>
                  <label>Email<input type="email" value={staffForm.email} required
                    onChange={(e) => setStaffForm({ ...staffForm, email: e.target.value })} /></label>
                  <label>Initial password (6+ chars)
                    <input type="password" minLength={MIN_PASSWORD_LENGTH} value={staffForm.password} required
                      onChange={(e) => setStaffForm({ ...staffForm, password: e.target.value })} /></label>
                </div>
                <div className="form-row" style={{ maxWidth: 320, marginTop: 0 }}>
                  <label>Role
                    <select value={staffForm.role} onChange={(e) => setStaffForm({ ...staffForm, role: e.target.value })}>
                      <option value="employee">Employee</option>
                      <option value="team_leader">Team leader</option>
                      <option value="admin">Admin</option>
                    </select>
                  </label>
                </div>
                <div className="form-actions mt-4">
                  <button type="submit">Create account</button>
                </div>
              </form>
            </div>
          )}

          <div className="card">
            <div className="card-header">
              <div>
                <h2 className="card-title">Assign employee to team leader</h2>
                <p className="card-subtitle">Define organizational scope for team dashboards.</p>
              </div>
            </div>
            <form onSubmit={(e) => { e.preventDefault(); assignTeamLeader(); }}>
              <div className="form-row">
                <label>Employee
                  <select
                    value={teamLeaderAssignment.employee_id}
                    required
                    onChange={(e) => setTeamLeaderAssignment({
                      ...teamLeaderAssignment,
                      employee_id: e.target.value,
                    })}
                  >
                    <option value="">Select employee</option>
                    {adminUsers.filter((u) => u.role === 'employee').map((u) => (
                      <option key={u.user_id} value={u.user_id}>{u.display_name}</option>
                    ))}
                  </select>
                </label>
                <label>Team leader
                  <select
                    value={teamLeaderAssignment.team_leader_id}
                    required
                    onChange={(e) => setTeamLeaderAssignment({
                      ...teamLeaderAssignment,
                      team_leader_id: e.target.value,
                    })}
                  >
                    <option value="">Select team leader</option>
                    {adminUsers.filter((u) => u.role === 'team_leader').map((u) => (
                      <option key={u.user_id} value={u.user_id}>{u.display_name}</option>
                    ))}
                  </select>
                </label>
              </div>
              <div className="form-actions">
                <button type="submit">Assign</button>
              </div>
            </form>
          </div>

          {/* Assign candidate */}
          <div className="card">
            <div className="card-header">
              <div className="card-header-left">
                <div className="card-icon"><Icons.Candidates /></div>
                <div>
                  <h2 className="card-title">Assign candidate to employee</h2>
                  <p className="card-subtitle">Link a candidate's applications to a specific employee.</p>
                </div>
              </div>
            </div>
            <form onSubmit={(e) => { e.preventDefault(); assignCandidate(); }}>
              <div className="form-row">
                <label>Employee
                  <select value={assignmentForm.employee_id} required
                    onChange={(e) => setAssignmentForm({ ...assignmentForm, employee_id: e.target.value })}>
                    <option value="">Select employee</option>
                    {employees.map((u) => (
                      <option key={u.user_id} value={u.user_id}>{u.display_name} — {u.normalized_email}</option>
                    ))}
                  </select>
                </label>
                <label>Candidate
                  <select value={assignmentForm.candidate_id} required
                    onChange={(e) => setAssignmentForm({ ...assignmentForm, candidate_id: e.target.value })}>
                    <option value="">Select candidate</option>
                    {adminCandidates.map((c) => (
                      <option key={c.candidate_id} value={c.candidate_id}>
                        {(c.structured_profile || {}).full_name || c.email || c.candidate_id}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
              <div className="form-actions">
                <button type="submit">Assign</button>
              </div>
            </form>
          </div>

          {/* Staff list */}
          <div className="card">
            <div className="card-header">
              <div className="card-header-left">
                <div className="card-icon"><Icons.User /></div>
                <div>
                  <h2 className="card-title">Staff accounts</h2>
                  <p className="card-subtitle">{adminUsers.length} total accounts</p>
                </div>
              </div>
              <button className="button-secondary btn-sm" onClick={refreshAdminData}><Icons.Refresh /> Refresh</button>
            </div>
            <ul className="staff-list">
              {adminUsers.map((u) => (
                <li key={u.user_id} className="staff-item">
                  <div className="sidebar-avatar" style={{ width: 28, height: 28, fontSize: '0.7rem' }}>
                    {getInitials(u.display_name)}
                  </div>
                  <div>
                    <div className="staff-name">{u.display_name}</div>
                    <div style={{ fontSize: '0.78rem', color: 'var(--text-muted)' }}>{u.normalized_email}</div>
                  </div>
                  <span className="staff-role">{u.role.replace('_', ' ')}</span>
                </li>
              ))}
            </ul>
          </div>

          <div className="card">
            <div className="card-header">
              <div>
                <h2 className="card-title">Company application records</h2>
                <p className="card-subtitle">{adminApplications.length} centralized records</p>
              </div>
            </div>
            <table className="data-table">
              <thead><tr><th>Application</th><th>Candidate</th><th>Status</th><th>Updated</th></tr></thead>
              <tbody>
                {adminApplications.slice(0, 100).map((application) => (
                  <tr key={application.application_id}>
                    <td>{application.application_id}</td>
                    <td>{application.candidate_id}</td>
                    <td>{application.application_status || 'Unknown'}</td>
                    <td>{application.updated_at ? new Date(application.updated_at).toLocaleString() : '-'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {/* Audit log */}
          <div className="card">
            <div className="card-header">
              <div className="card-header-left">
                <div className="card-icon"><Icons.File /></div>
                <div>
                  <h2 className="card-title">Audit history</h2>
                  <p className="card-subtitle">Last 100 events</p>
                </div>
              </div>
            </div>
            <ul className="audit-list">
              {auditEvents.map((ev) => (
                <li key={ev.audit_id} className="audit-item">
                  <span>{ev.action}</span>
                  <span className="audit-time">{new Date(ev.created_at).toLocaleString()}</span>
                </li>
              ))}
              {auditEvents.length === 0 && <li className="audit-item" style={{ color: 'var(--text-muted)' }}>No events recorded yet.</li>}
            </ul>
          </div>
        </main>
        {message && <aside>{message}</aside>}
      </div>
    );
  }

  if (role === 'team_leader') {
    const candidates = teamLeaderDashboard?.candidates || [];
    const applications = teamLeaderDashboard?.applications || [];
    const statusCounts = teamLeaderDashboard?.status_counts || {};
    return (
      <div className="app-shell">
        <Sidebar name={name} role={role} onLogout={logout} activePage="team-leader" />
        <main className="main-content">
          <div className="page-header">
            <div className="page-eyebrow"><Icons.Candidates /> Team leadership</div>
            <h1>Team Leader Dashboard</h1>
            <p>Existing candidates and applications for employees assigned to your team.</p>
          </div>
          <div className="info-row">
            Team Leader access is view-only. Contact an Admin to create accounts or assign candidates.
            Candidates can create their own login from the Candidate sign-in tab.
          </div>
          <div className="card">
            <div className="card-header">
              <div>
                <h2 className="card-title">Team summary</h2>
                <p className="card-subtitle">
                  {candidates.length} candidates · {applications.length} applications
                </p>
              </div>
              <button className="button-secondary btn-sm" onClick={refreshTeamLeaderDashboard}>
                <Icons.Refresh /> Refresh
              </button>
            </div>
            <div className="form-row">
              {Object.entries(statusCounts).map(([status, count]) => (
                <div key={status} className="card" style={{ margin: 0 }}>
                  <strong>{count}</strong>
                  <div className="card-subtitle">{status}</div>
                </div>
              ))}
            </div>
          </div>
          <div className="card">
            <div className="card-header">
              <h2 className="card-title">Team candidates</h2>
            </div>
            <table className="data-table">
              <thead><tr><th>Candidate</th><th>Email</th><th>Employee</th><th>Applications</th></tr></thead>
              <tbody>
                {candidates.map((candidate) => {
                  const count = applications.filter(
                    (application) => application.candidate_id === candidate.candidate_id,
                  ).length;
                  return (
                    <tr key={candidate.candidate_id}>
                      <td>{(candidate.structured_profile || {}).full_name || candidate.candidate_id}</td>
                      <td>{candidate.email || '-'}</td>
                      <td>{candidate.employee_name || candidate.employee_id}</td>
                      <td>{count}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </main>
      </div>
    );
  }

  /* ══════════════════════════════════════════════════
     CANDIDATE VIEW
     ══════════════════════════════════════════════════ */
  if (role === 'candidate') {
    return (
      <div className="app-shell">
        <Sidebar name={name} role={role} onLogout={logout} activePage="candidate" />
        <main className="main-content">
          <div className="page-header">
            <div className="page-eyebrow"><Icons.User /> Candidate</div>
            <h1>Your account</h1>
            <p>Manage your documents, mailbox connections, and view application history.</p>
          </div>

          {/* Account summary */}
          <div className="card">
            <div className="card-header">
              <div className="card-header-left">
                <div className="sidebar-avatar" style={{ width: 48, height: 48, fontSize: '1rem', borderRadius: '50%' }}>
                  {getInitials(name)}
                </div>
                <div>
                  <h2 className="card-title" style={{ marginBottom: 2 }}>{name}</h2>
                  <p className="card-subtitle">{email}</p>
                </div>
              </div>
              <span className={`status-pill ${candidateDashboard?.email_verified ? 'success' : 'pending'}`}>
                {candidateDashboard?.email_verified ? 'Email verified' : 'Email unverified'}
              </span>
            </div>
            <p style={{ fontSize: '0.88rem', marginBottom: 0 }}>
              Your profile, documents, and applications are private to this account. Final applications are <strong>never submitted automatically</strong> — employee review and your own action are required.
            </p>
          </div>

          {/* Upload documents */}
          <div className="card">
            <div className="card-header">
              <div className="card-header-left">
                <div className="card-icon"><Icons.File /></div>
                <div>
                  <h2 className="card-title">Upload documents</h2>
                  <p className="card-subtitle">Upload once, reused for every application until replaced.</p>
                </div>
              </div>
            </div>
            <div className="resume-upload-options">
              <div className="resume-upload-option">
                <label>
                  {candidateDashboard?.resumes?.length ? 'Replace resume (PDF or DOCX)' : 'Upload resume (PDF or DOCX)'}
                  <input type="file" accept=".pdf,.docx"
                    onChange={(e) => e.target.files?.[0] && upload(e.target.files[0])} />
                </label>
              </div>
              <div className="resume-upload-option">
                <label>
                  {candidateDashboard?.supporting_documents?.length
                    ? 'Replace supporting document (PDF or DOCX)'
                    : 'Supporting document — optional (PDF or DOCX)'}
                  <small>Include a line like: Portal password: YourPassword123</small>
                  <input type="file" accept=".pdf,.docx"
                    onChange={(e) => e.target.files?.[0] && uploadSupportingDocument(e.target.files[0])} />
                </label>
              </div>
            </div>
          </div>

          {/* Mailbox connections */}
          <div className="card">
            <div className="card-header">
              <div className="card-header-left">
                <div className="card-icon"><Icons.Mail /></div>
                <div>
                  <h2 className="card-title">Mailbox connections</h2>
                  <p className="card-subtitle">Connect the mailbox where you receive job-site verification messages.</p>
                </div>
              </div>
            </div>
            {isDemoAccount ? (
              <p style={{ fontSize: '0.88rem' }}>Mailbox connections are disabled for demo accounts.</p>
            ) : (
              <div className="mailbox-grid">
                {['google', 'microsoft'].map((provider) => {
                  const mb = mailboxes.find((m) => m.provider === provider);
                  return (
                    <div key={provider} className="mailbox-card">
                      <div className="mailbox-card-top">
                        <div className="mailbox-title">
                          <div className={`mailbox-status-dot${mb?.connected ? ' connected' : ''}`} />
                          {provider === 'google' ? 'Gmail' : 'Microsoft / Outlook'}
                        </div>
                      </div>
                      <p className="mailbox-email">
                        {mb?.connected ? mb.email : 'Not connected'}
                      </p>
                      {mb?.connected ? (
                        <button className="button-secondary btn-sm"
                          onClick={async () => {
                            try {
                              await api(`/candidate/mailboxes/${mb.mailbox_id}`, { method: 'DELETE' });
                              await refreshCandidateDashboard();
                              setMessage('Mailbox disconnected.');
                            } catch (error) { setMessage(error.message); }
                          }}>
                          <Icons.X /> Disconnect
                        </button>
                      ) : (
                        <button className="btn-sm" onClick={() => connectMailbox(provider)}>
                          <Icons.Link /> Connect {provider === 'google' ? 'Gmail' : 'Microsoft'}
                        </button>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          {/* Saved documents */}
          <div className="card">
            <div className="card-header">
              <div className="card-header-left">
                <div className="card-icon success"><Icons.File /></div>
                <div>
                  <h2 className="card-title">Saved documents</h2>
                </div>
              </div>
            </div>
            <h3 style={{ marginBottom: 10 }}>Resumes</h3>
            {candidateDashboard?.resumes?.length ? (
              <ul className="doc-list">
                {candidateDashboard.resumes.map((item) => (
                  <li key={item.resume_id} className="doc-item">
                    <div>
                      <div className="doc-item-name">{item.original_filename}</div>
                      {item.upload_timestamp && (
                        <div className="doc-item-meta">{new Date(item.upload_timestamp).toLocaleDateString()}</div>
                      )}
                    </div>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexShrink: 0 }}>
                      {candidateDashboard.resumes[0]?.resume_id === item.resume_id && (
                        <span className="doc-item-current">Current</span>
                      )}
                      <a href={`${API_BASE}/resume/${encodeURIComponent(item.resume_id)}/file`} target="_blank" rel="noreferrer"
                        style={{ fontSize: '0.82rem' }}>View</a>
                      <button className="btn-sm btn-icon" style={{ background: 'none', border: '1px solid var(--border)', color: 'var(--danger)' }}
                        title="Delete resume"
                        onClick={async () => {
                          if (!window.confirm(`Delete "${item.original_filename}"? This cannot be undone.`)) return;
                          try {
                            await api(`/resume/${encodeURIComponent(item.resume_id)}`, { method: 'DELETE' });
                            await refreshCandidateDashboard();
                            setMessage('Resume deleted.');
                          } catch (error) { setMessage(error.message); }
                        }}>
                        <Icons.Trash />
                      </button>
                    </div>
                  </li>
                ))}
              </ul>
            ) : <p className="text-muted">No resume uploaded yet.</p>}

            <hr className="divider" />
            <h3 style={{ marginBottom: 10 }}>Supporting documents</h3>
            {candidateDashboard?.supporting_documents?.length ? (
              <ul className="doc-list">
                {candidateDashboard.supporting_documents.map((item) => (
                  <li key={item.document_id} className="doc-item">
                    <div>
                      <div className="doc-item-name">{item.original_filename}</div>
                      {item.upload_timestamp && (
                        <div className="doc-item-meta">{new Date(item.upload_timestamp).toLocaleDateString()}</div>
                      )}
                    </div>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexShrink: 0 }}>
                      {candidateDashboard.supporting_documents[0]?.document_id === item.document_id && (
                        <span className="doc-item-current">Current</span>
                      )}
                      <a href={`${API_BASE}/supporting-document/${encodeURIComponent(item.document_id)}/file`}
                        target="_blank" rel="noreferrer" style={{ fontSize: '0.82rem' }}>View</a>
                      <button className="btn-sm btn-icon" style={{ background: 'none', border: '1px solid var(--border)', color: 'var(--danger)' }}
                        title="Delete document"
                        onClick={async () => {
                          if (!window.confirm(`Delete "${item.original_filename}"? This cannot be undone.`)) return;
                          try {
                            await api(`/supporting-document/${encodeURIComponent(item.document_id)}`, { method: 'DELETE' });
                            await refreshCandidateDashboard();
                            setMessage('Supporting document deleted.');
                          } catch (error) { setMessage(error.message); }
                        }}>
                        <Icons.Trash />
                      </button>
                    </div>
                  </li>
                ))}
              </ul>
            ) : <p className="text-muted">No supporting document uploaded.</p>}
          </div>

          {/* Application history */}
          <div className="card">
            <div className="card-header">
              <div className="card-header-left">
                <div className="card-icon"><Icons.Apply /></div>
                <div>
                  <h2 className="card-title">Application history</h2>
                </div>
              </div>
            </div>
            {candidateDashboard?.applications?.length ? (
              <ul className="app-history-list">
                {candidateDashboard.applications.map((item) => (
                  <li key={item.application_id} className="app-history-item">
                    <a className="app-history-url" href={item.job_url} target="_blank" rel="noreferrer">
                      {item.job_url}
                    </a>
                    <span className={`status-pill ${statusClass(item.application_status)}`}>
                      {item.application_status || 'Unknown'}
                    </span>
                  </li>
                ))}
              </ul>
            ) : <p className="text-muted">No applications prepared yet.</p>}
            <p style={{ marginTop: 12, fontSize: '0.82rem' }}>
              Applications are never submitted automatically — employee review and your action on the job site are required.
            </p>
          </div>
        </main>
        {message && <aside>{message}</aside>}
      </div>
    );
  }

  /* ══════════════════════════════════════════════════
     EMPLOYEE VIEW
     ══════════════════════════════════════════════════ */
  return (
    <div className="app-shell">
      <Sidebar name={name} role={role} activePage={activePage}
        onLogout={logout}
        onNavigate={(page) => {
          setActivePage(page);
          if (page === 'candidates') refreshCandidates();
        }}
      />
      <main className="main-content">
        {activePage === 'apply' ? (
          <>
            <div className="page-header">
              <div className="page-eyebrow"><Icons.Apply /> Applications</div>
              <h1>Prepare applications</h1>
              <p>Select a candidate, upload their documents, add job URLs, and start the AI form-filling workflow.</p>
            </div>

            {/* Step 1 — Candidate & resume */}
            <div className="card">
              <div className="section-heading">
                <div className="step-badge">01</div>
                <div>
                  <h2>Candidate &amp; resume</h2>
                  <p>Select a candidate, then upload or verify their documents.</p>
                </div>
              </div>

              {assignedCandidates.length === 0 && (
                <div className="info-row">
                  No candidates are assigned to this account yet. Complete candidate registration or assignment first.
                </div>
              )}

              <div className="form-row" style={{ maxWidth: 480 }}>
                <label>
                  Candidate
                  <select value={selectedCandidateId} onChange={(e) => loadEmployeeCandidate(e.target.value)}>
                    {assignedCandidates.length === 0 && <option value="">No candidate selected</option>}
                    {assignedCandidates.map((c) => (
                      <option key={c.candidate_id} value={c.candidate_id}>
                        {c.name}{c.email ? ` — ${c.email}` : ''}
                      </option>
                    ))}
                  </select>
                </label>
              </div>

              <div className="form-row">
                <label>
                  First name
                  <input autoComplete="given-name" placeholder="First name" value={firstName}
                    onChange={(e) => {
                      const v = e.target.value; setFirstName(v);
                      const full = [v, lastName].filter((p) => p.trim()).join(' ').trim(); setName(full);
                      setProfile((cur) => cur ? { ...cur, full_name: full, first_name: v } : cur);
                    }} />
                </label>
                <label>
                  Last name
                  <input autoComplete="family-name" placeholder="Last name" value={lastName}
                    onChange={(e) => {
                      const v = e.target.value; setLastName(v);
                      const full = [firstName, v].filter((p) => p.trim()).join(' ').trim(); setName(full);
                      setProfile((cur) => cur ? { ...cur, full_name: full, last_name: v } : cur);
                    }} />
                </label>
              </div>

              <div className="resume-upload-options">
                <div className="resume-upload-option">
                  <label>
                    {resumeDetails ? 'Replace resume (PDF or DOCX)' : 'Upload resume (PDF or DOCX)'}
                    <input type="file" accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                      onChange={(e) => e.target.files[0] && upload(e.target.files[0])} />
                  </label>
                  {resumeDetails && (
                    <p>
                      <strong>{resumeDetails.original_filename}</strong>
                      {' — '}
                      <a href={`${API_BASE}/resume/${encodeURIComponent(resume)}/file`} target="_blank" rel="noreferrer">
                        View / download
                      </a>
                    </p>
                  )}
                </div>
                <div className="resume-upload-option">
                  <label>
                    {supportingDocumentDetails ? 'Replace supporting info (PDF or DOCX)' : 'Supporting info — optional (PDF or DOCX)'}
                    <small>Include: Portal password: YourPassword123 for portal logins</small>
                    <input type="file" accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                      onChange={(e) => e.target.files[0] && uploadSupportingDocument(e.target.files[0])} />
                  </label>
                  {supportingDocumentDetails && (
                    <p>
                      <strong>{supportingDocumentDetails.original_filename}</strong>
                      {' — '}
                      <a href={`${API_BASE}/supporting-document/${encodeURIComponent(supportingDocument)}/file`}
                        target="_blank" rel="noreferrer">View / download</a>
                    </p>
                  )}
                </div>
              </div>

              {profile && (
                <div className="profile-editor">
                  <label htmlFor="reviewed-profile" style={{ marginBottom: 8 }}>
                    Parsed profile — review and edit
                  </label>
                  <textarea id="reviewed-profile" rows={10}
                    value={JSON.stringify(profile, null, 2)}
                    onChange={(e) => { try { setProfile(JSON.parse(e.target.value)); } catch { /* keep last valid */ } }}
                  />
                  <div className="form-actions">
                    <button className="button-secondary" onClick={save}><Icons.Check /> Save reviewed profile</button>
                  </div>
                </div>
              )}
            </div>

            {/* Step 2 — Job URLs */}
            <div className="card">
              <div className="section-heading">
                <div className="step-badge">02</div>
                <div>
                  <h2>Job application URLs</h2>
                  <p>Paste HTTPS links to individual job application pages.</p>
                </div>
              </div>

              {urls.map((url, index) => (
                <div className="url-row" key={index}>
                  <input aria-label={`Job application URL ${index + 1}`} type="url"
                    placeholder="https://company.com/careers/job-id"
                    value={url}
                    onChange={(e) => setUrls(urls.map((cur, i) => i === index ? e.target.value : cur))} />
                  {urls.length > 1 && (
                    <button className="button-secondary btn-sm btn-icon"
                      onClick={() => setUrls(urls.filter((_, i) => i !== index))} title="Remove URL">
                      <Icons.Trash />
                    </button>
                  )}
                </div>
              ))}

              <div className="form-actions" style={{ marginTop: 14, justifyContent: 'space-between' }}>
                <button className="button-secondary" onClick={() => setUrls([...urls, ''])}>
                  <Icons.Plus /> Add another URL
                </button>
                <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-end', gap: 4 }}>
                  {!selectedCandidateId && <p className="form-hint">Select an assigned candidate to enable start.</p>}
                  {!resume && <p className="form-hint">Upload a resume to enable application preparation.</p>}
                  {resume && !hasJobUrls && <p className="form-hint">Enter an HTTPS job URL to continue.</p>}
                </div>
              </div>

              <div className="form-actions" style={{ marginTop: 10 }}>
                <button className="btn-lg" style={{ minWidth: 220 }}
                  disabled={!selectedCandidateId || !resume || !hasJobUrls || starting}
                  onClick={start}>
                  {starting ? (
                    <><span style={{ display: 'inline-block', animation: 'pulse-pill 1s ease-in-out infinite' }}>⏳</span> Opening job pages…</>
                  ) : (
                    <><Icons.Apply /> Start applications</>
                  )}
                </button>
              </div>
            </div>

            {/* Step 3 — Application progress */}
            {batch && (
              <div className="card">
                <div className="section-heading">
                  <div className="step-badge">03</div>
                  <div>
                    <h2>Application progress</h2>
                    <p>
                      {batchStatus === 'Waiting for candidate'
                      ? `${apps.filter((application) => ['Opened for manual entry', 'Requires manual intervention', 'Waiting for manual consent', 'Waiting for manual login'].includes(application.application_status)).length} application(s) need a manual step; the other links continue sequentially.`
                        : `Batch status: ${batchStatus || 'Processing'}. Job pages are handled one at a time.`}
                    </p>
                  </div>
                  <button className="button-secondary btn-sm" onClick={() => refresh()}>
                    <Icons.Refresh /> Refresh
                  </button>
                </div>

                {apps.length === 0 ? (
                  <div className="application-card">
                    <div className="application-card-heading">
                      <h3>Loading application status…</h3>
                      <span className="status-pill processing">Starting</span>
                    </div>
                    <p>The automation batch was created. Status and Playwright progress will appear here shortly.</p>
                  </div>
                ) : apps.map((application) => (
                  <div className="application-card" key={application.application_id}>
                    <div className="application-card-heading">
                      <h3>{application.company_name || application.portal_type || 'Job application'}</h3>
                      <span className={`status-pill ${statusClass(application.application_status)}`}>
                        {application.application_status}
                      </span>
                    </div>
                    <a href={application.job_url} target="_blank" rel="noreferrer">{application.job_url}</a>
                    {application.error_details && <p>{application.error_details}</p>}
                    {application.filled_field_count > 0 && (
                      <p>
                        Filled <strong>{application.filled_field_count}</strong> matching fields:&nbsp;
                        {application.filled_field_labels.join(', ')}.
                      </p>
                    )}
                    <div className="card-actions">
                      {[
                        'Matching application fields with AI',
                        'Ready for review',
                        'Opened for manual entry',
                        'Awaiting final approval',
                        'Requires manual intervention',
                      ].includes(application.application_status) && (
                        <button className="button-secondary btn-sm"
                          onClick={() => act(application.application_id, 'confirm-submission')}>
                          <Icons.Check /> I submitted this application
                        </button>
                      )}
                      {application.application_status === 'Awaiting final approval' && (
                        <>
                          <button className="btn-sm btn-success"
                            onClick={() => act(application.application_id, 'approve')}>
                            <Icons.Check /> Approve
                          </button>
                          <button className="btn-sm btn-danger"
                            onClick={() => act(application.application_id, 'reject')}>
                            <Icons.X /> Reject
                          </button>
                        </>
                      )}
                    </div>
                    {application.application_status === 'Awaiting final approval' && (
                      <p style={{ marginTop: 8, fontSize: '0.82rem' }}>
                        Review the job site and all answers before approving.
                      </p>
                    )}
                  </div>
                ))}
              </div>
            )}
          </>
        ) : (
          /* Candidates overview page */
          <>
            <div className="page-header">
              <div className="page-eyebrow"><Icons.Candidates /> Overview</div>
              <h1>Candidate overview</h1>
              <p>Track application progress for every candidate. Successful counts require a manual submission confirmation.</p>
            </div>

            {/* Stats */}
            <div className="stats-grid">
              <div className="stat-card">
                <div className="stat-label">Total candidates</div>
                <div className="stat-value brand">{candidates.length}</div>
              </div>
              <div className="stat-card">
                <div className="stat-label">Applications sent</div>
                <div className="stat-value">{candidates.reduce((s, c) => s + (c.applications_sent || 0), 0)}</div>
              </div>
              <div className="stat-card">
                <div className="stat-label">Pending</div>
                <div className="stat-value">{candidates.reduce((s, c) => s + (c.pending_count || 0), 0)}</div>
              </div>
              <div className="stat-card">
                <div className="stat-label">Successful</div>
                <div className="stat-value success">{candidates.reduce((s, c) => s + (c.successful_count || 0), 0)}</div>
              </div>
            </div>

            <div className="card table-section">
              <div className="card-header" style={{ padding: '20px 22px 0' }}>
                <div>
                  <h2 className="card-title">Candidates</h2>
                </div>
                <button className="button-secondary btn-sm" onClick={() => refreshCandidates()}>
                  <Icons.Refresh /> Refresh
                </button>
              </div>
              <div className="table-wrap" style={{ marginTop: 16 }}>
                <table>
                  <thead>
                    <tr>
                      <th>Candidate</th>
                      <th>Applications sent</th>
                      <th>Pending</th>
                      <th>Successful</th>
                    </tr>
                  </thead>
                  <tbody>
                    {candidates.length === 0 ? (
                      <tr><td className="empty-table" colSpan={4}>No candidate records yet. Upload a resume on the Apply page to get started.</td></tr>
                    ) : candidates.map((c) => (
                      <tr key={c.name}>
                        <td className="candidate-cell">{c.name}</td>
                        <td>{c.applications_sent}</td>
                        <td>{c.pending_count}</td>
                        <td><span className="success-count">{c.successful_count}</span></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </>
        )}
      </main>
      {message && <aside>{message}</aside>}
    </div>
  );
}

/* ══════════════════════════════════════════════════════
   SIDEBAR COMPONENT
   ══════════════════════════════════════════════════════ */
function Sidebar({ name, role, activePage, onLogout, onNavigate }) {
  const isEmployee = role === 'employee';
  const isCandidate = role === 'candidate';
  const isAdmin = role === 'admin' || role === 'super_admin';
  const isTeamLeader = role === 'team_leader';

  return (
    <aside style={{ all: 'unset' }}>
      <nav className="sidebar">
        <div className="sidebar-logo">
          <div className="sidebar-logo-icon"><Icons.Logo /></div>
          <div className="sidebar-logo-text">
            <strong>Job Assistant</strong>
            <span>AI-powered</span>
          </div>
        </div>

        <div className="sidebar-nav">
          {isEmployee && (
            <>
              <div className="sidebar-label">Workspace</div>
              <button
                className={`nav-link${activePage === 'apply' ? ' active' : ''}`}
                onClick={() => onNavigate?.('apply')}
              >
                <Icons.Apply /> Prepare applications
              </button>
              <button
                className={`nav-link${activePage === 'candidates' ? ' active' : ''}`}
                onClick={() => onNavigate?.('candidates')}
              >
                <Icons.Candidates /> Candidate overview
              </button>
            </>
          )}
          {isCandidate && (
            <>
              <div className="sidebar-label">Your account</div>
              <button className="nav-link active">
                <Icons.User /> My account
              </button>
            </>
          )}
          {isTeamLeader && (
            <>
              <div className="sidebar-label">Team leadership</div>
              <button className="nav-link active">
                <Icons.Candidates /> Team dashboard
              </button>
            </>
          )}
          {isAdmin && (
            <>
              <div className="sidebar-label">Administration</div>
              <button className="nav-link active">
                <Icons.Admin /> Dashboard
              </button>
            </>
          )}
        </div>

        <div className="sidebar-footer">
          <div className="sidebar-user">
            <div className="sidebar-avatar">{getInitials(name)}</div>
            <div className="sidebar-user-info">
              <div className="sidebar-user-name">{name || 'User'}</div>
              <div className="sidebar-user-role">{roleLabel(role)}</div>
            </div>
            <button className="sidebar-logout" title="Log out" onClick={onLogout}>
              <Icons.Logout />
            </button>
          </div>
        </div>
      </nav>
    </aside>
  );
}

/* ── Mount ──────────────────────────────────────────── */
createRoot(document.getElementById('root')).render(<App />);
