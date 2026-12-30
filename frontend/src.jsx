import React, { useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import './style.css';

const API_BASE = '/api';
const MIN_PASSWORD_LENGTH = 6;

/* ── Helpers ────────────────────────────────────────────── */
function nameParts(profile = {}) {
  if (!['labeled', 'reviewed'].includes(profile.name_parts_source)) {
    return { first_name: null, last_name: null };
  }
  return {
    first_name: profile.first_name || null,
    last_name: profile.last_name || null,
  };
}
function getInitials(n) {
  const p = (n || '').trim().split(/\s+/);
  return p.length >= 2 ? (p[0][0] + p[1][0]).toUpperCase() : (p[0]?.[0] || '?').toUpperCase();
}
function fmtDate(ts) {
  if (!ts) return '';
  return new Date(ts).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });
}
function statusClass(s) {
  if (!s) return '';
  const l = s.toLowerCase();
  if (l.includes('success') || l.includes('approv') || l.includes('confirm') || l.includes('submitted')) return 'success';
  if (l.includes('error')   || l.includes('fail')   || l.includes('reject'))  return 'error';
  if (l.includes('approval')|| l.includes('awaiting')) return 'purple';
  if (l.includes('pending') || l.includes('manual')  || l.includes('review'))  return 'warn';
  if (l.includes('matching')|| l.includes('opening') || l.includes('starting')) return 'pulse';
  return '';
}

/* ── Icons ──────────────────────────────────────────────── */
const I = {
  Logo:     ()=><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M20 7H4a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V9a2 2 0 0 0-2-2Z"/><path d="M16 21V5a2 2 0 0 0-2-2h-4a2 2 0 0 0-2 2v16"/></svg>,
  Apply:    ()=><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><rect x="8" y="2" width="8" height="4" rx="1"/><path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/><path d="m9 14 2 2 4-4"/></svg>,
  People:   ()=><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>,
  Shield:   ()=><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>,
  User:     ()=><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/></svg>,
  Mail:     ()=><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><rect x="2" y="4" width="20" height="16" rx="2"/><path d="m22 7-8.97 5.7a1.94 1.94 0 0 1-2.06 0L2 7"/></svg>,
  File:     ()=><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>,
  Logout:   ()=><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" y1="12" x2="9" y2="12"/></svg>,
  Refresh:  ()=><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg>,
  Plus:     ()=><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>,
  Trash:    ()=><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>,
  Check:    ()=><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round"><polyline points="20 6 9 17 4 12"/></svg>,
  X:        ()=><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>,
  Link:     ()=><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>,
  Chart:    ()=><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><line x1="18" y1="20" x2="18" y2="10"/><line x1="12" y1="20" x2="12" y2="4"/><line x1="6"  y1="20" x2="6"  y2="14"/></svg>,
  Info:     ()=><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8"  x2="12.01" y2="8"/></svg>,
  Sun:      ()=><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="12" r="5"/><line x1="12" y1="1" x2="12" y2="3"/><line x1="12" y1="21" x2="12" y2="23"/><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"/><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"/><line x1="1" y1="12" x2="3" y2="12"/><line x1="21" y1="12" x2="23" y2="12"/><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"/><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"/></svg>,
  Moon:     ()=><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>,
  Monitor:  ()=><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><rect x="2" y="3" width="20" height="14" rx="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="17" x2="12" y2="21"/></svg>,
  ChevDown: ()=><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><polyline points="6 9 12 15 18 9"/></svg>,
  Settings: ()=><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>,
};

/* ── Theme hook ─────────────────────────────────────────── */
function useTheme() {
  const [theme, setTheme] = useState(() => localStorage.getItem('theme') || 'system');
  useEffect(() => {
    const apply = (t) => {
      const resolved = t === 'system'
        ? (window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light')
        : t;
      document.documentElement.setAttribute('data-theme', resolved);
    };
    apply(theme);
    localStorage.setItem('theme', theme);
    if (theme === 'system') {
      const mq = window.matchMedia('(prefers-color-scheme: dark)');
      const handler = () => apply('system');
      mq.addEventListener('change', handler);
      return () => mq.removeEventListener('change', handler);
    }
  }, [theme]);
  return [theme, setTheme];
}

/* ── Profile dropdown ───────────────────────────────────── */
function ProfileMenu({ name, email, role, theme, setTheme, onLogout }) {
  const [open, setOpen] = useState(false);
  const ref = useRef(null);
  useEffect(() => {
    const handler = (e) => { if (ref.current && !ref.current.contains(e.target)) setOpen(false); };
    document.addEventListener('mousedown', handler);
    return () => document.removeEventListener('mousedown', handler);
  }, []);
  const roleDisplay = (role || '').replace('_', ' ');
  return (
    <div className="profile-wrap" ref={ref}>
      <button className="profile-btn" onClick={() => setOpen(o => !o)}>
        <div className="profile-av">{getInitials(name)}</div>
        <span className="profile-name">{name || 'Account'}</span>
        <span className="profile-chevron"><I.ChevDown /></span>
      </button>
      {open && (
        <div className="profile-dropdown">
          <div className="pd-header">
            <div className="pd-av">{getInitials(name)}</div>
            <div>
              <div className="pd-name">{name || '—'}</div>
              <div className="pd-email">{email || '—'}</div>
              <div className="pd-role">{roleDisplay}</div>
            </div>
          </div>
          <div className="pd-body">
            <div className="pd-item" style={{cursor:'default',justifyContent:'space-between',flexWrap:'wrap',gap:4}}>
              <span style={{color:'var(--t3)',fontSize:'.76rem'}}>Theme</span>
              <div style={{display:'flex',gap:3}}>
                {[['light',<I.Sun />],['dark',<I.Moon />],['system',<I.Monitor />]].map(([t,icon])=>(
                  <button key={t} title={t}
                    style={{width:26,height:26,minHeight:0,padding:0,borderRadius:'var(--r-xs)',border:'1px solid var(--border)',
                      background: theme===t ? 'var(--accent)' : 'var(--surface)',
                      color: theme===t ? '#fff' : 'var(--t3)',
                      fontSize:'.7rem',boxShadow:'none',transform:'none'}}
                    onClick={()=>setTheme(t)}>
                    {icon}
                  </button>
                ))}
              </div>
            </div>
            <div className="pd-sep" />
            <button className="pd-item danger" onClick={() => { setOpen(false); onLogout(); }}>
              <I.Logout /> Sign out
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

/* ── Top bar ────────────────────────────────────────────── */
function TopBar({ title, name, email, role, theme, setTheme, onLogout }) {
  return (
    <header className="topbar">
      <span className="topbar-title">{title}</span>
      <div className="topbar-right">
        <ProfileMenu name={name} email={email} role={role} theme={theme} setTheme={setTheme} onLogout={onLogout} />
      </div>
    </header>
  );
}

/* ── Sidebar ────────────────────────────────────────────── */
function Sidebar({ name, role, children }) {
  const roleDisplay = (role || '').replace('_', ' ');
  return (
    <nav className="sidebar">
      <div className="sb-top">
        <div className="sb-logo-mark"><I.Logo /></div>
        <div className="sb-brand">
          <strong>Job Assistant</strong>
          <span>AI-powered</span>
        </div>
      </div>
      <div className="sb-nav">{children}</div>
      <div className="sb-footer">
        <div className="sb-user-row">
          <div className="sb-av">{getInitials(name)}</div>
          <div className="sb-user-info">
            <div className="sb-user-name">{name || 'User'}</div>
            <div className="sb-user-role">{roleDisplay}</div>
          </div>
        </div>
      </div>
    </nav>
  );
}

/* ═══════════════════════════════════════════════════════════
   APP ROOT
   ═══════════════════════════════════════════════════════════ */
function App() {
  const [theme, setTheme] = useTheme();

  /* auth */
  const [loggedIn, setLoggedIn] = useState(false);
  const [role, setRole]         = useState(null);
  const [isDemoAccount, setIsDemoAccount] = useState(false);
  const [authMode, setAuthMode] = useState('employee');
  const [registeringCandidate, setRegisteringCandidate] = useState(false);
  const [inviteToken, setInviteToken] = useState(() => new URLSearchParams(window.location.search).get('invite') || '');
  const [loginDetails, setLoginDetails] = useState({
    employee: { email:'', password:'' },
    candidate: { email:'', password:'' },
  });

  /* identity */
  const [name, setName]       = useState('');
  const [email, setEmail]     = useState('');
  const [candidateName, setCandidateName] = useState('');

  /* employee */
  const [assignedCandidates, setAssignedCandidates] = useState([]);
  const [selectedCandidateId, setSelectedCandidateId] = useState('');
  const [workspaceName, setWorkspaceName] = useState('');
  const [firstName, setFirstName] = useState('');
  const [lastName, setLastName]   = useState('');
  const [resume, setResume]       = useState('');
  const [resumeDetails, setResumeDetails] = useState(null);
  const [supportingDocument, setSupportingDocument] = useState('');
  const [supportingDocumentDetails, setSupportingDocumentDetails] = useState(null);
  const [profile, setProfile]     = useState(null);
  const [urls, setUrls]           = useState(['']);
  const [batch, setBatch]         = useState(null);
  const [apps, setApps]           = useState([]);
  const [starting, setStarting]   = useState(false);
  const [candidates, setCandidates] = useState([]);
  const [empPage, setEmpPage]     = useState('apply');
  const hasJobUrls = urls.some(u => u.trim());

  /* candidate */
  const [candidateDashboard, setCandidateDashboard] = useState(null);
  const [mailboxes, setMailboxes] = useState([]);
  const [candTab, setCandTab]     = useState('overview');

  /* admin */
  const [adminUsers, setAdminUsers]   = useState([]);
  const [adminCandidates, setAdminCandidates] = useState([]);
  const [auditEvents, setAuditEvents] = useState([]);
  const [staffForm, setStaffForm]     = useState({ name:'', email:'', password:'', role:'employee' });
  const [assignmentForm, setAssignmentForm] = useState({ employee_id:'', candidate_id:'' });

  /* ui */
  const [message, setMessage] = useState('');
  const toast = msg => setMessage(msg);

  /* ── API ─────────────────────────────────────────────── */
  const api = async (path, opts={}) => {
    let res;
    try {
      res = await fetch(`${API_BASE}${path}`, {
        ...opts, credentials:'include',
        headers:{ ...(opts.body instanceof FormData ? {} : {'Content-Type':'application/json'}), ...opts.headers },
      });
    } catch { throw Error('Cannot reach the API. Start the backend and try again.'); }
    let data;
    try { data = await res.json(); }
    catch { if (res.status>=500) throw Error('Backend unavailable.'); throw Error('Invalid API response.'); }
    if (!res.ok) { const e = Error(data.detail||'Request failed'); e.status = res.status; throw e; }
    return data;
  };

  /* ── Loaders ─────────────────────────────────────────── */
  async function loadCandidateSummary() {
    try {
      const d = await api('/candidates/summary');
      if (Array.isArray(d.candidates)) setCandidates(d.candidates);
    } catch(e) { toast(e.message); }
  }

  async function loadAssignedCandidates() {
    try {
      const d = await api('/employee/candidates');
      const f = (d.candidates||[]).filter(c =>
        c.candidate_id !== 'local-user' && c.candidate_id !== 'candidate-demo-id' &&
        (c.email||'').toLocaleLowerCase() !== 'candidate.demo@example.com',
      );
      setAssignedCandidates(f);
      if (!f.some(c=>c.candidate_id===selectedCandidateId)) {
        if (f[0]) await loadCandidateWorkspace(f[0].candidate_id);
        else { clearWS(); setSelectedCandidateId(''); }
      }
    } catch(e) { toast(e.message); }
  }

  function clearWS() {
    setWorkspaceName(''); setFirstName(''); setLastName('');
    setResume(''); setResumeDetails(null);
    setSupportingDocument(''); setSupportingDocumentDetails(null);
    setProfile(null); setBatch(null); setApps([]);
  }

  async function loadCandidateWorkspace(id) {
    setSelectedCandidateId(id); clearWS();
    if (!id) return;
    try {
      const d = await api(`/employee/candidates/${id}`);
      const cp = d.candidate?.structured_profile||{};
      const dn = cp.full_name||d.candidate?.email||'';
      const p = nameParts(cp);
      setWorkspaceName(dn); setFirstName(p.first_name||''); setLastName(p.last_name||'');
      const safeProfile = {...cp};
      if (!['labeled', 'reviewed'].includes(cp.name_parts_source)) {
        delete safeProfile.first_name;
        delete safeProfile.last_name;
      }
      setProfile(safeProfile);
      setResume(d.resume?.resume_id||''); setResumeDetails(d.resume||null);
      setSupportingDocument(d.supporting_document?.document_id||'');
      setSupportingDocumentDetails(d.supporting_document||null);
      if (d.supporting_document?.parsed_profile) {
        setProfile(cur=>({...(cur||{}), ...d.supporting_document.parsed_profile,
          supporting_document:{ document_id:d.supporting_document.document_id, original_filename:d.supporting_document.original_filename, parsed_profile:d.supporting_document.parsed_profile }}));
      }
    } catch(e) { toast(e.message); }
  }

  async function loadCandidateDashboard() {
    try {
      const d = await api('/candidate/dashboard');
      setCandidateDashboard(d);
      const mb = await api('/candidate/mailboxes');
      setMailboxes(mb.mailboxes||[]);
    } catch(e) { toast(e.message); }
  }

  async function loadAdminData() {
    try {
      const [u,c,a] = await Promise.all([api('/admin/users'),api('/admin/candidates'),api('/admin/audit?limit=100')]);
      setAdminUsers(u.users); setAdminCandidates(c.candidates); setAuditEvents(a.events);
    } catch(e) { toast(e.message); }
  }

  /* ── Auth ────────────────────────────────────────────── */
  async function login() {
    const credentials=loginDetails[authMode];
    if (!credentials.email.trim()||!credentials.password) { toast('Enter your email and password.'); return; }
    try {
      const path = authMode==='candidate'&&registeringCandidate ? '/session/register' : '/session/login';
      const s = await api(path,{ method:'POST', body:JSON.stringify({
        email:credentials.email.trim(), password:credentials.password, login_role:authMode,
        ...(path==='/session/register'?{name:candidateName.trim()}:{}),
      })});
      const dn=s.name; const p=nameParts(s);
      setName(dn); setFirstName(p.first_name||''); setLastName(p.last_name||'');
      setEmail(s.email); setRole(s.role); setIsDemoAccount(Boolean(s.is_demo_account));
      setLoggedIn(true); setMessage('');
      setLoginDetails(current=>({...current,[authMode]:{...current[authMode],password:''}}));
      if (path==='/session/register') { setInviteToken(''); window.history.replaceState({},'',window.location.pathname); }
      if (s.role==='employee') await Promise.all([loadCandidateSummary(),loadAssignedCandidates()]);
      else if (s.role==='candidate') await loadCandidateDashboard();
      else if (s.role==='admin'||s.role==='super_admin') await loadAdminData();
    } catch(e) { toast(e.message); }
  }

  useEffect(()=>{
    if (inviteToken) {
      setAuthMode('candidate'); setRegisteringCandidate(true);
      api(`/session/invitation?token=${encodeURIComponent(inviteToken)}`)
        .then(inv=>{
          setLoginDetails(current=>({...current,candidate:{...current.candidate,email:inv.email||'',password:''}}));
          setCandidateName(inv.name||'');
        })
        .catch(e=>toast(e.message));
    }
    const oq = new URLSearchParams(window.location.search);
    if (oq.has('mailbox')||oq.has('sender')) {
      toast(oq.get('mailbox')==='connected'||oq.get('sender')==='connected'?'Mailbox connected.':'Mailbox connection failed.');
      window.history.replaceState({},'',window.location.pathname);
    }
    api('/session/me').then(s=>{
      const dn=s.name||''; const p=nameParts(s);
      setLoggedIn(true); setRole(s.role); setIsDemoAccount(Boolean(s.is_demo_account));
      setEmail(s.email||''); setName(dn); setFirstName(p.first_name||''); setLastName(p.last_name||'');
      if (s.role==='employee') { loadCandidateSummary(); loadAssignedCandidates(); }
      else if (s.role==='candidate') loadCandidateDashboard();
      else if (s.role==='admin'||s.role==='super_admin') loadAdminData();
    }).catch(e=>{ if (e.status!==401) toast(e.message); });
  },[]);

  async function logout() {
    try { await api('/session/logout',{method:'POST'}); } catch {}
    setLoggedIn(false); setRole(null); setIsDemoAccount(false);
    clearWS(); setCandidates([]); setAssignedCandidates([]); setSelectedCandidateId('');
    setUrls(['']); setEmail(''); setCandidateName(''); setName('');
    setLoginDetails(current=>({
      employee:{...current.employee,password:''},
      candidate:{...current.candidate,password:''},
    }));
  }

  /* ── File uploads ────────────────────────────────────── */
  async function uploadResume(file) {
    try {
      const form=new FormData(); form.append('file',file);
      form.append('candidate_id',role==='candidate'?'':selectedCandidateId);
      const d=await api('/resume/upload',{method:'POST',body:form});
      setResume(d.resume_id);
      setResumeDetails({resume_id:d.resume_id,original_filename:d.original_filename,upload_timestamp:d.upload_timestamp});
      const pp={...d.parsed_profile};
      const cn=[firstName.trim(),lastName.trim()].filter(Boolean).join(' ').trim()||
        (role==='employee'?workspaceName:name).trim()||pp.full_name||'';
      if (cn) pp.full_name=cn;
      if (firstName.trim()||lastName.trim()) {
        if (firstName.trim()) pp.first_name=firstName.trim();
        if (lastName.trim()) pp.last_name=lastName.trim();
        pp.name_parts_source=profile?.name_parts_source==='labeled'?'labeled':'reviewed';
      }
      setProfile(cur=>{
        const sd=cur?.supporting_document;
        const supportingProfile=sd?.parsed_profile||{};
        const reviewedParts=pp.name_parts_source==='reviewed'
          ? {first_name:pp.first_name,last_name:pp.last_name,name_parts_source:'reviewed'}
          : {};
        return {...pp,...supportingProfile,...reviewedParts,...(sd?{supporting_document:sd}:{})};
      });
      const p2=nameParts(pp);
      if (cn) {
        if (role==='employee') setWorkspaceName(cn);
        setFirstName(p2.first_name||''); setLastName(p2.last_name||'');
      }
      if (role==='candidate') await loadCandidateDashboard();
      toast('Resume parsed — review the profile below.');
    } catch(e) { toast(e.message); }
  }

  async function uploadSupportingDoc(file) {
    try {
      const form=new FormData(); form.append('file',file);
      form.append('candidate_id',role==='candidate'?'':selectedCandidateId);
      const d=await api('/supporting-document/upload',{method:'POST',body:form});
      setSupportingDocument(d.document_id);
      setSupportingDocumentDetails({document_id:d.document_id,original_filename:d.original_filename,upload_timestamp:d.upload_timestamp});
      setProfile(cur=>({...(cur||{}),...(d.parsed_profile||{}),
        supporting_document:{document_id:d.document_id,original_filename:d.original_filename,parsed_profile:d.parsed_profile||{},extracted_text:d.extracted_text||''}}));
      if (role==='candidate') await loadCandidateDashboard();
      toast('Supporting document stored.');
    } catch(e) { toast(e.message); }
  }

  async function saveProfile() {
    try {
      await api(`/resume/${resume}/profile`,{method:'PUT',body:JSON.stringify({profile})});
      toast('Profile saved.'); await loadCandidateSummary();
    } catch(e) { toast(e.message); }
  }

  /* ── Applications ────────────────────────────────────── */
  async function refreshBatch(id=batch) {
    if (!id) return;
    try { const d=await api(`/applications/batch/${id}`); setApps(d.applications); setBatch(id); }
    catch(e) { toast(e.message); }
  }
  useEffect(()=>{
    if (!batch) return;
    const t=window.setInterval(()=>refreshBatch(batch),2000);
    return ()=>window.clearInterval(t);
  },[batch]);

  async function startApplications() {
    const jobUrls=urls.map(u=>u.trim()).filter(Boolean);
    if (!selectedCandidateId) { toast('Select a candidate first.'); return; }
    if (!resume) { toast('Upload a resume first.'); return; }
    if (!jobUrls.length) { toast('Enter at least one job URL.'); return; }
    setStarting(true); toast('Opening job pages…');
    try {
      await api(`/resume/${resume}/profile`,{method:'PUT',body:JSON.stringify({profile})});
      const d=await api('/applications/start',{method:'POST',body:JSON.stringify({candidate_id:selectedCandidateId,resume_id:resume,supporting_document_id:supportingDocument,urls:jobUrls})});
      setBatch(d.batch_id); await refreshBatch(d.batch_id); await loadCandidateSummary();
      toast('Playwright attempts queued. Check each application status; nothing is submitted automatically.');
    } catch(e) { toast(e.message); }
    finally { setStarting(false); }
  }

  async function appAction(id,suffix) {
    try {
      await api(`/applications/${id}/${suffix}`,{method:'POST',body:JSON.stringify({})});
      toast(suffix==='confirm-submission'?'Submission recorded.':suffix==='approve'?'Application approved.':'Application rejected.');
      await refreshBatch(); await loadCandidateSummary();
    } catch(e) { toast(e.message); }
  }

  /* ── Admin ───────────────────────────────────────────── */
  async function createStaff() {
    try {
      await api('/admin/users',{method:'POST',body:JSON.stringify(staffForm)});
      setStaffForm({name:'',email:'',password:'',role:'employee'});
      toast('Staff account created.'); await loadAdminData();
    } catch(e) { toast(e.message); }
  }
  async function assignCandidate() {
    try {
      await api('/admin/assignments',{method:'POST',body:JSON.stringify(assignmentForm)});
      toast('Assignment updated.'); await loadAdminData();
    } catch(e) { toast(e.message); }
  }
  async function connectMailbox(provider) {
    try { const d=await api(`/candidate/mailboxes/${provider}/authorize`,{method:'POST'}); window.location.assign(d.authorization_url); }
    catch(e) { toast(e.message); }
  }

  /* ══════════════════════════════════════════════════════
     LOGIN
  ══════════════════════════════════════════════════════ */
  if (!loggedIn) return (
    <div className="login-page">
      <div className="login-card">
        <div className="login-logo">
          <div className="login-logo-mark"><I.Logo /></div>
          <span className="login-logo-name">Job Assistant</span>
        </div>
        <div className="login-tabs">
          <button className={`login-tab${authMode==='employee'?' active':''}`} type="button"
            onClick={()=>{ setAuthMode('employee'); setRegisteringCandidate(false); setMessage(''); }}>Employee</button>
          <button className={`login-tab${authMode==='candidate'?' active':''}`} type="button"
            onClick={()=>{ setAuthMode('candidate'); setMessage(''); }}>Candidate</button>
        </div>
        <h2 className="login-title">
          {authMode==='employee'?'Welcome back':registeringCandidate?'Create account':'Sign in'}
        </h2>
        <form key={authMode} className="login-form" autoComplete="off" onSubmit={e=>{ e.preventDefault(); login(); }}>
          {authMode==='candidate'&&registeringCandidate&&(
            <label>Full name<input type="text" autoComplete="name" maxLength={120} placeholder="Your full name"
              value={candidateName} onChange={e=>setCandidateName(e.target.value)} required /></label>
          )}
          <label>Email<input type="email" name={`${authMode}-email`} autoComplete={`section-${authMode} username`} placeholder="you@example.com"
            value={loginDetails[authMode].email}
            onChange={e=>setLoginDetails(current=>({...current,[authMode]:{...current[authMode],email:e.target.value}}))} required /></label>
          <label>Password<input type="password" name={`${authMode}-password`} autoComplete={`section-${authMode} ${registeringCandidate?'new-password':'current-password'}`}
            minLength={authMode==='candidate'&&registeringCandidate?MIN_PASSWORD_LENGTH:undefined}
            maxLength={1024} placeholder="••••••••"
            value={loginDetails[authMode].password}
            onChange={e=>setLoginDetails(current=>({...current,[authMode]:{...current[authMode],password:e.target.value}}))} required /></label>
          <button className="login-submit" type="submit"
            disabled={!loginDetails[authMode].email.trim()||!loginDetails[authMode].password||(authMode==='candidate'&&registeringCandidate&&!candidateName.trim())}>
            {authMode==='candidate'&&registeringCandidate?'Create account':'Sign in'}
          </button>
        </form>
        <div className="login-footer">
          {authMode==='employee'
            ?<button type="button" className="login-ghost" onClick={()=>{
              setLoginDetails(current=>({...current,employee:{...current.employee,email:'demo@example.com',password:'DemoPass123!'}}));
              setMessage('');
            }}>Use demo credentials</button>
            :<button type="button" className="login-ghost" onClick={()=>{ setRegisteringCandidate(!registeringCandidate); setMessage(''); }}>
              {registeringCandidate?'Already have an account? Sign in':"Don't have an account? Register"}
            </button>
          }
        </div>
      </div>
      {message&&<div className="toast" onClick={()=>setMessage('')}>{message}</div>}
    </div>
  );

  /* ══════════════════════════════════════════════════════
     ADMIN
  ══════════════════════════════════════════════════════ */
  if (role==='admin'||role==='super_admin') {
    const employees=adminUsers.filter(u=>u.role==='employee');
    return (
      <div className="app-shell">
        <Sidebar name={name} role={role}>
          <div className="sb-group-label">Administration</div>
          <button className="sb-btn active"><I.Shield />Dashboard</button>
        </Sidebar>
        <div className="main-content">
          <TopBar title="Administration" name={name} email={email} role={role} theme={theme} setTheme={setTheme} onLogout={logout} />
          <div className="page-body">
            <div className="page-header">
              <div className="page-eyebrow"><I.Shield />Admin</div>
              <h1>Administration</h1>
              <p>Manage staff accounts, candidate assignments, and review audit history.</p>
            </div>

            {role==='super_admin'&&(
              <div className="card">
                <div className="card-hd">
                  <div className="card-hd-left">
                    <div className="card-ico"><I.User /></div>
                    <div><div className="card-title">Create staff account</div><div className="card-subtitle">Add an employee or admin</div></div>
                  </div>
                </div>
                <form onSubmit={e=>{ e.preventDefault(); createStaff(); }}>
                  <div className="fg3">
                    <label>Name<input value={staffForm.name} required onChange={e=>setStaffForm({...staffForm,name:e.target.value})} /></label>
                    <label>Email<input type="email" value={staffForm.email} required onChange={e=>setStaffForm({...staffForm,email:e.target.value})} /></label>
                    <label>Password (6+)<input type="password" minLength={MIN_PASSWORD_LENGTH} value={staffForm.password} required onChange={e=>setStaffForm({...staffForm,password:e.target.value})} /></label>
                  </div>
                  <div className="fg2 mt-3" style={{maxWidth:280}}>
                    <label>Role<select value={staffForm.role} onChange={e=>setStaffForm({...staffForm,role:e.target.value})}>
                      <option value="employee">Employee</option><option value="admin">Admin</option>
                    </select></label>
                  </div>
                  <div className="form-actions"><button type="submit">Create account</button></div>
                </form>
              </div>
            )}

            <div className="card">
              <div className="card-hd">
                <div className="card-hd-left">
                  <div className="card-ico"><I.People /></div>
                  <div><div className="card-title">Assign candidate to employee</div><div className="card-subtitle">Link a candidate to a specific employee</div></div>
                </div>
              </div>
              <form onSubmit={e=>{ e.preventDefault(); assignCandidate(); }}>
                <div className="fg2">
                  <label>Employee<select value={assignmentForm.employee_id} required onChange={e=>setAssignmentForm({...assignmentForm,employee_id:e.target.value})}>
                    <option value="">Select employee</option>
                    {employees.map(u=><option key={u.user_id} value={u.user_id}>{u.display_name} — {u.normalized_email}</option>)}
                  </select></label>
                  <label>Candidate<select value={assignmentForm.candidate_id} required onChange={e=>setAssignmentForm({...assignmentForm,candidate_id:e.target.value})}>
                    <option value="">Select candidate</option>
                    {adminCandidates.map(c=><option key={c.candidate_id} value={c.candidate_id}>{(c.structured_profile||{}).full_name||c.email||c.candidate_id}</option>)}
                  </select></label>
                </div>
                <div className="form-actions"><button type="submit">Assign</button></div>
              </form>
            </div>

            <div className="card">
              <div className="flex-between mb-3">
                <div className="card-title">Staff accounts</div>
                <button className="btn-ghost btn-sm" onClick={loadAdminData}><I.Refresh />Refresh</button>
              </div>
              <ul className="staff-list">
                {adminUsers.map(u=>(
                  <li key={u.user_id} className="staff-item">
                    <div className="sb-av" style={{width:26,height:26,fontSize:'.65rem'}}>{getInitials(u.display_name)}</div>
                    <div><div className="staff-name">{u.display_name}</div><div style={{fontSize:'.72rem',color:'var(--t3)'}}>{u.normalized_email}</div></div>
                    <span className="staff-role">{u.role.replace('_',' ')}</span>
                  </li>
                ))}
                {!adminUsers.length&&<li className="audit-item" style={{color:'var(--t3)'}}>No staff accounts yet.</li>}
              </ul>
            </div>

            <div className="card">
              <div className="card-title mb-3">Audit log <span style={{fontWeight:400,color:'var(--t3)',fontSize:'.76rem'}}>— last 100 events</span></div>
              <ul className="audit-list">
                {auditEvents.map(ev=>(
                  <li key={ev.audit_id} className="audit-item"><span>{ev.action}</span><span className="audit-time">{fmtDate(ev.created_at)}</span></li>
                ))}
                {!auditEvents.length&&<li className="audit-item" style={{color:'var(--t3)'}}>No events yet.</li>}
              </ul>
            </div>
          </div>
        </div>
        {message&&<div className="toast" onClick={()=>setMessage('')}>{message}</div>}
      </div>
    );
  }

  /* ══════════════════════════════════════════════════════
     CANDIDATE DASHBOARD
  ══════════════════════════════════════════════════════ */
  if (role==='candidate') {
    const dash=candidateDashboard;
    const totalApps=dash?.applications?.length||0;
    const successApps=dash?.applications?.filter(a=>statusClass(a.application_status)==='success').length||0;
    const tabs=[
      {id:'overview', label:'Overview',  icon:<I.Chart />},
      {id:'documents',label:'Documents', icon:<I.File />},
      {id:'mailboxes',label:'Mailboxes', icon:<I.Mail />},
      {id:'history',  label:'History',   icon:<I.Apply />},
    ];
    const tbTitle={overview:'Overview',documents:'My Documents',mailboxes:'Mailbox Connections',history:'Application History'};
    return (
      <div className="app-shell">
        <Sidebar name={name} role={role}>
          <div className="sb-group-label">My Account</div>
          {tabs.map(t=>(
            <button key={t.id} className={`sb-btn${candTab===t.id?' active':''}`} onClick={()=>setCandTab(t.id)}>
              {t.icon}{t.label}
            </button>
          ))}
        </Sidebar>
        <div className="main-content">
          <TopBar title={tbTitle[candTab]||'My Account'} name={name} email={email} role={role} theme={theme} setTheme={setTheme} onLogout={logout} />
          <div className="page-body">

            {/* Profile hero */}
            <div className="profile-hero">
              <div className="profile-hero-banner" />
              <div className="profile-hero-body">
                <div className="profile-hero-av">{getInitials(name)}</div>
                <div className="profile-hero-info">
                  <div className="profile-hero-name">{name||'Candidate'}</div>
                  <div className="profile-hero-meta">
                    <I.Mail />{email||'—'}
                    <span className={`pill ${dash?.email_verified?'success':''}`}
                      style={{marginLeft:4}}>
                      {dash?.email_verified?'Email verified':'Email unverified'}
                    </span>
                  </div>
                </div>
                <div className="profile-hero-actions">
                  <button className="btn-ghost btn-sm" onClick={loadCandidateDashboard}><I.Refresh />Refresh</button>
                </div>
              </div>
            </div>

            {/* Tabs */}
            <div className="tab-bar">
              {tabs.map(t=>(
                <button key={t.id} className={`tab-btn${candTab===t.id?' active':''}`} onClick={()=>setCandTab(t.id)}>
                  {t.icon}{t.label}
                </button>
              ))}
            </div>

            {/* OVERVIEW */}
            {candTab==='overview'&&(
              <>
                <div className="stats-row">
                  <div className="stat-card"><div className="stat-label">Applications</div><div className="stat-value c-brand">{totalApps}</div></div>
                  <div className="stat-card"><div className="stat-label">Successful</div><div className="stat-value c-success">{successApps}</div></div>
                  <div className="stat-card"><div className="stat-label">Resumes</div><div className="stat-value">{dash?.resumes?.length||0}</div></div>
                  <div className="stat-card"><div className="stat-label">Documents</div><div className="stat-value">{dash?.supporting_documents?.length||0}</div></div>
                </div>
                <div className="card">
                  <div className="card-title mb-3">Recent applications</div>
                  {dash?.applications?.slice(0,5).length?(
                    <ul className="history-list">
                      {dash.applications.slice(0,5).map(item=>(
                        <li key={item.application_id} className="history-item">
                          <a className="history-url" href={item.job_url} target="_blank" rel="noreferrer">{item.job_url}</a>
                          <span className={`pill ${statusClass(item.application_status)}`}>{item.application_status||'—'}</span>
                        </li>
                      ))}
                    </ul>
                  ):<p className="text-muted">No applications yet.</p>}
                  <p style={{marginTop:10,fontSize:'.74rem',color:'var(--t4)'}}>Applications are never submitted automatically — your action on each job site is required.</p>
                </div>
              </>
            )}

            {/* DOCUMENTS */}
            {candTab==='documents'&&(
              <div className="card">
                <div className="card-hd">
                  <div className="card-hd-left">
                    <div className="card-ico green"><I.File /></div>
                    <div><div className="card-title">Your documents</div><div className="card-subtitle">Upload once — reused for all applications until replaced</div></div>
                  </div>
                </div>
                <div className="upload-grid">
                  <div className="upload-panel">
                    <label>{dash?.resumes?.length?'Replace resume':'Upload resume'}<small>PDF or DOCX</small>
                      <input type="file" accept=".pdf,.docx" onChange={e=>e.target.files?.[0]&&uploadResume(e.target.files[0])} />
                    </label>
                  </div>
                  <div className="upload-panel">
                    <label>{dash?.supporting_documents?.length?'Replace supporting doc':'Upload supporting doc'}<small>Optional PDF or DOCX — include "Portal password: …"</small>
                      <input type="file" accept=".pdf,.docx" onChange={e=>e.target.files?.[0]&&uploadSupportingDoc(e.target.files[0])} />
                    </label>
                  </div>
                </div>
                <div className="section-label mt-4">Saved resumes</div>
                {dash?.resumes?.length?(
                  <ul className="doc-list">
                    {dash.resumes.map(item=>(
                      <li key={item.resume_id} className="doc-item">
                        <div className="doc-item-left">
                          <div className="doc-item-ico"><I.File /></div>
                          <div><div className="doc-item-name">{item.original_filename}</div><div className="doc-item-meta">{fmtDate(item.upload_timestamp)}</div></div>
                        </div>
                        <div className="doc-item-right">
                          {dash.resumes[0]?.resume_id===item.resume_id&&<span className="doc-item-cur">Current</span>}
                          <a href={`${API_BASE}/resume/${encodeURIComponent(item.resume_id)}/file`} target="_blank" rel="noreferrer" style={{fontSize:'.74rem'}}>View</a>
                          <button className="btn-icon btn-ghost" title="Delete" onClick={async()=>{
                            if (!confirm(`Delete "${item.original_filename}"?`)) return;
                            try { await api(`/resume/${encodeURIComponent(item.resume_id)}`,{method:'DELETE'}); await loadCandidateDashboard(); toast('Resume deleted.'); }
                            catch(e) { toast(e.message); }
                          }}><I.Trash /></button>
                        </div>
                      </li>
                    ))}
                  </ul>
                ):<p className="text-muted">No resume uploaded yet.</p>}
                <hr className="divider" />
                <div className="section-label">Supporting documents</div>
                {dash?.supporting_documents?.length?(
                  <ul className="doc-list">
                    {dash.supporting_documents.map(item=>(
                      <li key={item.document_id} className="doc-item">
                        <div className="doc-item-left">
                          <div className="doc-item-ico purple"><I.File /></div>
                          <div><div className="doc-item-name">{item.original_filename}</div><div className="doc-item-meta">{fmtDate(item.upload_timestamp)}</div></div>
                        </div>
                        <div className="doc-item-right">
                          {dash.supporting_documents[0]?.document_id===item.document_id&&<span className="doc-item-cur">Current</span>}
                          <a href={`${API_BASE}/supporting-document/${encodeURIComponent(item.document_id)}/file`} target="_blank" rel="noreferrer" style={{fontSize:'.74rem'}}>View</a>
                          <button className="btn-icon btn-ghost" title="Delete" onClick={async()=>{
                            if (!confirm(`Delete "${item.original_filename}"?`)) return;
                            try { await api(`/supporting-document/${encodeURIComponent(item.document_id)}`,{method:'DELETE'}); await loadCandidateDashboard(); toast('Document deleted.'); }
                            catch(e) { toast(e.message); }
                          }}><I.Trash /></button>
                        </div>
                      </li>
                    ))}
                  </ul>
                ):<p className="text-muted">No supporting document uploaded.</p>}
              </div>
            )}

            {/* MAILBOXES */}
            {candTab==='mailboxes'&&(
              <div className="card">
                <div className="card-hd">
                  <div className="card-hd-left">
                    <div className="card-ico"><I.Mail /></div>
                    <div><div className="card-title">Mailbox connections</div><div className="card-subtitle">Connect the inbox where you receive job-site verification emails</div></div>
                  </div>
                </div>
                {isDemoAccount
                  ?<p className="text-muted">Mailbox connections are disabled for demo accounts.</p>
                  :(
                    <div className="mailbox-grid">
                      {['google','microsoft'].map(provider=>{
                        const mb=mailboxes.find(m=>m.provider===provider);
                        return (
                          <div key={provider} className="mailbox-card">
                            <div className="mb-header">
                              <div className={`mb-dot${mb?.connected?' on':''}`} />
                              <div className="mb-name">{provider==='google'?'Gmail':'Microsoft / Outlook'}</div>
                            </div>
                            <div className="mb-email">{mb?.connected?mb.email:'Not connected'}</div>
                            {mb?.connected
                              ?<button className="btn-ghost btn-sm" onClick={async()=>{
                                  try { await api(`/candidate/mailboxes/${mb.mailbox_id}`,{method:'DELETE'}); await loadCandidateDashboard(); toast('Mailbox disconnected.'); }
                                  catch(e) { toast(e.message); }
                                }}><I.X />Disconnect</button>
                              :<button className="btn-sm" onClick={()=>connectMailbox(provider)}><I.Link />Connect {provider==='google'?'Gmail':'Microsoft'}</button>
                            }
                          </div>
                        );
                      })}
                    </div>
                  )
                }
              </div>
            )}

            {/* HISTORY */}
            {candTab==='history'&&(
              <div className="card">
                <div className="card-hd">
                  <div className="card-hd-left">
                    <div className="card-ico purple"><I.Apply /></div>
                    <div><div className="card-title">Application history</div><div className="card-subtitle">{totalApps} total applications</div></div>
                  </div>
                  <button className="btn-ghost btn-sm" onClick={loadCandidateDashboard}><I.Refresh />Refresh</button>
                </div>
                {dash?.applications?.length?(
                  <ul className="history-list">
                    {dash.applications.map(item=>(
                      <li key={item.application_id} className="history-item">
                        <a className="history-url" href={item.job_url} target="_blank" rel="noreferrer">{item.job_url}</a>
                        <span className={`pill ${statusClass(item.application_status)}`}>{item.application_status||'—'}</span>
                      </li>
                    ))}
                  </ul>
                ):<p className="text-muted">No applications yet.</p>}
                <p style={{marginTop:12,fontSize:'.74rem',color:'var(--t4)'}}>Applications are never submitted automatically.</p>
              </div>
            )}
          </div>
        </div>
        {message&&<div className="toast" onClick={()=>setMessage('')}>{message}</div>}
      </div>
    );
  }

  /* ══════════════════════════════════════════════════════
     EMPLOYEE DASHBOARD
  ══════════════════════════════════════════════════════ */
  const selCand=assignedCandidates.find(c=>c.candidate_id===selectedCandidateId);
  const totalSent    =candidates.reduce((s,c)=>s+(c.applications_sent||0),0);
  const totalPending =candidates.reduce((s,c)=>s+(c.pending_count||0),0);
  const totalSuccess =candidates.reduce((s,c)=>s+(c.successful_count||0),0);
  const empTitle={apply:'Prepare Applications',overview:'Candidate Overview'};

  return (
    <div className="app-shell">
      <Sidebar name={name} role={role}>
        <div className="sb-group-label">Workspace</div>
        <button className={`sb-btn${empPage==='apply'?' active':''}`} onClick={()=>setEmpPage('apply')}><I.Apply />Prepare applications</button>
        <button className={`sb-btn${empPage==='overview'?' active':''}`} onClick={()=>{ setEmpPage('overview'); loadCandidateSummary(); }}><I.Chart />Candidate overview</button>
        {assignedCandidates.length>0&&(
          <>
            <div className="sb-group-label" style={{marginTop:10}}>Candidates</div>
            {assignedCandidates.map(c=>(
              <button key={c.candidate_id} className={`sb-cand-btn${c.candidate_id===selectedCandidateId?' active':''}`}
                onClick={()=>{ setEmpPage('apply'); loadCandidateWorkspace(c.candidate_id); }}>
                <div className="sb-cand-av">{getInitials(c.name)}</div>
                <span className="sb-cand-name">{c.name||c.email}</span>
              </button>
            ))}
          </>
        )}
      </Sidebar>

      <div className="main-content">
        <TopBar title={empTitle[empPage]||'Workspace'} name={name} email={email} role={role} theme={theme} setTheme={setTheme} onLogout={logout} />
        <div className="page-body">

          {/* Employee profile hero */}
          <div className="profile-hero" style={{marginBottom:18}}>
            <div className="profile-hero-banner" />
            <div className="profile-hero-body">
                <div className="profile-hero-av" style={{background:'var(--a)'}}>{getInitials(workspaceName||selCand?.name||'')}</div>
              <div className="profile-hero-info">
                <div className="profile-hero-name">{workspaceName||selCand?.name||'Employee'}</div>
                <div className="profile-hero-meta">
                  <I.Mail />{email||'—'}
                  <span className="pill" style={{marginLeft:4}}>Employee</span>
                  {assignedCandidates.length>0&&(
                    <span className="pill" style={{background:'var(--ok-bg)',color:'var(--ok-text)'}}>
                      {assignedCandidates.length} candidate{assignedCandidates.length!==1?'s':''}
                    </span>
                  )}
                </div>
              </div>
            </div>
          </div>

          {/* ── APPLY PAGE ── */}
          {empPage==='apply'&&(
            <>
              <div className="page-header">
                <div className="page-eyebrow"><I.Apply />Applications</div>
                <h1>Prepare applications</h1>
                <p>Select a candidate, verify documents, add job URLs, then start AI-assisted form filling.</p>
              </div>

              {/* Step 1 — Candidate */}
              <div className="card">
                <div className="card-hd">
                  <div className="card-hd-left">
                    <div className="step-badge">1</div>
                    <div><div className="card-title">Select candidate</div><div className="card-subtitle">Choose who you're preparing applications for</div></div>
                  </div>
                </div>
                {assignedCandidates.length===0
                  ?<div className="info-banner"><I.Info />No candidates assigned yet. Complete candidate registration or assignment first.</div>
                  :(
                    <div style={{display:'flex',alignItems:'center',gap:12,maxWidth:500}}>
                      <div className="cand-av" style={{flexShrink:0,width:40,height:40}}>
                        {selectedCandidateId?getInitials(selCand?.name||''):'?'}
                      </div>
                      <div style={{flex:1}}>
                        <label style={{margin:0}}>
                          <select value={selectedCandidateId} onChange={e=>loadCandidateWorkspace(e.target.value)} style={{fontWeight:600}}>
                            {assignedCandidates.map(c=>(
                              <option key={c.candidate_id} value={c.candidate_id}>
                                {c.name||'Unnamed'}{c.email?` — ${c.email}`:''}
                              </option>
                            ))}
                          </select>
                        </label>
                        {selCand?.email&&<div style={{fontSize:'.72rem',color:'var(--t3)',marginTop:3,paddingLeft:2}}>{selCand.email}</div>}
                      </div>
                    </div>
                  )
                }
                {selectedCandidateId&&(
                  <>
                    <hr className="divider" />
                    <div className="fg2" style={{maxWidth:460}}>
                      <label>First name<input autoComplete="given-name" placeholder="First" value={firstName}
                        onChange={e=>{ const v=e.target.value; setFirstName(v); const fn=[v,lastName].filter(p=>p.trim()).join(' ').trim(); setWorkspaceName(fn); setProfile(cur=>cur?{...cur,full_name:fn,first_name:v,name_parts_source:'reviewed'}:cur); }} /></label>
                      <label>Last name<input autoComplete="family-name" placeholder="Last" value={lastName}
                        onChange={e=>{ const v=e.target.value; setLastName(v); const fn=[firstName,v].filter(p=>p.trim()).join(' ').trim(); setWorkspaceName(fn); setProfile(cur=>cur?{...cur,full_name:fn,last_name:v,name_parts_source:'reviewed'}:cur); }} /></label>
                    </div>
                  </>
                )}
              </div>

              {/* Step 2 — Documents */}
              {selectedCandidateId&&(
                <div className="card">
                  <div className="card-hd">
                    <div className="card-hd-left">
                      <div className="step-badge">2</div>
                      <div><div className="card-title">Documents</div><div className="card-subtitle">Upload or verify saved resume and supporting info</div></div>
                    </div>
                  </div>
                  <div className="upload-grid">
                    <div className="upload-panel">
                      <label>{resumeDetails?'Replace resume':'Upload resume'}<small>PDF or DOCX</small>
                        <input type="file" accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                          onChange={e=>e.target.files[0]&&uploadResume(e.target.files[0])} />
                      </label>
                      {resumeDetails&&(
                        <div className="doc-current">
                          <span>{resumeDetails.original_filename}</span>
                          <a href={`${API_BASE}/resume/${encodeURIComponent(resume)}/file`} target="_blank" rel="noreferrer" style={{fontSize:'.72rem',flexShrink:0}}>View</a>
                        </div>
                      )}
                    </div>
                    <div className="upload-panel">
                      <label>{supportingDocumentDetails?'Replace supporting info':'Supporting info'}<small>Optional PDF or DOCX — include "Portal password: …"</small>
                        <input type="file" accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                          onChange={e=>e.target.files[0]&&uploadSupportingDoc(e.target.files[0])} />
                      </label>
                      {supportingDocumentDetails&&(
                        <div className="doc-current">
                          <span>{supportingDocumentDetails.original_filename}</span>
                          <a href={`${API_BASE}/supporting-document/${encodeURIComponent(supportingDocument)}/file`} target="_blank" rel="noreferrer" style={{fontSize:'.72rem',flexShrink:0}}>View</a>
                        </div>
                      )}
                    </div>
                  </div>
                  {profile&&(
                    <div className="profile-editor">
                      <label htmlFor="profile-json" style={{marginBottom:5}}>Parsed profile — review and edit</label>
                      <textarea id="profile-json" rows={8} value={JSON.stringify(profile,null,2)}
                        onChange={e=>{ try { setProfile(JSON.parse(e.target.value)); } catch {} }} />
                      <div className="form-actions">
                        <button className="btn-ghost btn-sm" onClick={saveProfile}><I.Check />Save profile</button>
                      </div>
                    </div>
                  )}
                </div>
              )}

              {/* Step 3 — URLs */}
              {selectedCandidateId&&(
                <div className="card">
                  <div className="card-hd">
                    <div className="card-hd-left">
                      <div className="step-badge">3</div>
                      <div><div className="card-title">Job application URLs</div><div className="card-subtitle">Paste HTTPS links to individual job pages</div></div>
                    </div>
                  </div>
                  {urls.map((url,i)=>(
                    <div className="url-row" key={i}>
                      <input aria-label={`Job URL ${i+1}`} type="url" placeholder="https://company.com/careers/job-id" value={url}
                        onChange={e=>setUrls(urls.map((u,j)=>j===i?e.target.value:u))} />
                      {urls.length>1&&<button className="btn-icon btn-ghost" onClick={()=>setUrls(urls.filter((_,j)=>j!==i))} title="Remove"><I.Trash /></button>}
                    </div>
                  ))}
                  <div className="form-actions" style={{justifyContent:'space-between',marginTop:10}}>
                    <button className="btn-ghost btn-sm" onClick={()=>setUrls([...urls,''])}><I.Plus />Add URL</button>
                    <div className="form-hint">
                      {!resume&&'Upload a resume to continue.'}
                      {resume&&!hasJobUrls&&'Enter at least one job URL.'}
                    </div>
                  </div>
                  <div className="form-actions" style={{marginTop:12}}>
                    <button className="btn-lg" style={{minWidth:200}}
                      disabled={!selectedCandidateId||!resume||!hasJobUrls||starting} onClick={startApplications}>
                      {starting?'⏳ Opening pages…':<><I.Apply />Start applications</>}
                    </button>
                  </div>
                </div>
              )}

              {/* Step 4 — Progress */}
              {batch&&(
                <div className="card">
                  <div className="flex-between mb-3">
                    <div style={{display:'flex',alignItems:'center',gap:9}}>
                      <div className="step-badge">4</div>
                      <div><div className="card-title">Application progress</div><div className="card-subtitle" style={{marginTop:1}}>Review and complete each form manually</div></div>
                    </div>
                    <button className="btn-ghost btn-sm" onClick={()=>refreshBatch()}><I.Refresh />Refresh</button>
                  </div>
                  {apps.length===0?(
                    <div className="app-card">
                      <div className="app-card-top"><h3>Loading…</h3><span className="pill pulse">Starting</span></div>
                      <p>Automation batch created. Status will appear shortly.</p>
                    </div>
                  ):apps.map(app=>(
                    <div className="app-card" key={app.application_id}>
                      <div className="app-card-top">
                        <h3>{app.company_name||app.portal_type||'Job application'}</h3>
                        <span className={`pill ${statusClass(app.application_status)}`}>{app.application_status}</span>
                      </div>
                      <a href={app.job_url} target="_blank" rel="noreferrer">{app.job_url}</a>
                      {(app.error_details||app.application_status==='Failed')&&(
                        <p>{app.error_details||'Playwright could not prepare this page. Check the job portal and retry when it is available; nothing was submitted.'}</p>
                      )}
                      {app.filled_field_count>0&&<p>Filled <strong>{app.filled_field_count}</strong> fields: {app.filled_field_labels.join(', ')}.</p>}
                      {app.missing_information?.length>0&&(
                        <p>Not auto-filled; review manually: {app.missing_information.map(field=>field.label||field.name||field.type||'Unnamed field').join(', ')}.</p>
                      )}
                      <div className="app-card-actions">
                        {['Matching application fields with AI','Ready for review','Opened for manual entry','Awaiting final approval','Requires manual intervention'].includes(app.application_status)&&(
                          <button className="btn-ghost btn-sm" onClick={()=>appAction(app.application_id,'confirm-submission')}><I.Check />I submitted this</button>
                        )}
                        {app.application_status==='Awaiting final approval'&&(
                          <>
                            <button className="btn-sm btn-success" onClick={()=>appAction(app.application_id,'approve')}><I.Check />Approve</button>
                            <button className="btn-sm btn-danger" onClick={()=>appAction(app.application_id,'reject')}><I.X />Reject</button>
                          </>
                        )}
                      </div>
                      {app.application_status==='Awaiting final approval'&&(
                        <p style={{marginTop:7,fontSize:'.74rem',color:'var(--t4)'}}>Review the job site carefully before approving.</p>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </>
          )}

          {/* ── OVERVIEW PAGE ── */}
          {empPage==='overview'&&(
            <>
              <div className="page-header">
                <div className="page-eyebrow"><I.Chart />Overview</div>
                <h1>Candidate overview</h1>
                <p>Application progress across all candidates. Successful counts require manual submission confirmation.</p>
              </div>
              <div className="stats-row">
                <div className="stat-card"><div className="stat-label">Candidates</div><div className="stat-value c-brand">{candidates.length}</div></div>
                <div className="stat-card"><div className="stat-label">Apps sent</div><div className="stat-value">{totalSent}</div></div>
                <div className="stat-card"><div className="stat-label">Pending</div><div className="stat-value c-warn">{totalPending}</div></div>
                <div className="stat-card"><div className="stat-label">Successful</div><div className="stat-value c-success">{totalSuccess}</div></div>
              </div>

              {candidates.length===0?(
                <div className="card" style={{textAlign:'center',padding:'44px 24px'}}>
                  <p className="text-muted">No candidate records yet. Upload a resume on the Apply page to get started.</p>
                </div>
              ):(
                <>
                  <div style={{display:'grid',gridTemplateColumns:'repeat(auto-fill,minmax(260px,1fr))',gap:12,marginBottom:16}}>
                    {candidates.map(c=>(
                      <div key={c.name} className="cand-card">
                        <div style={{display:'flex',alignItems:'center',gap:11,marginBottom:12}}>
                          <div className="cand-av">{getInitials(c.name)}</div>
                          <div style={{flex:1,minWidth:0}}>
                            <div className="cand-name">{c.name}</div>
                            <div style={{fontSize:'.7rem',color:'var(--t3)',marginTop:1}}>{c.applications_sent} sent · {c.pending_count} pending</div>
                          </div>
                          <span className="pill success">{c.successful_count} ✓</span>
                        </div>
                        <div style={{background:'var(--surface-inset)',borderRadius:999,height:4,overflow:'hidden'}}>
                          <div style={{width:`${Math.min(100,c.applications_sent*10)}%`,maxWidth:'100%',height:'100%',background:'var(--accent)',borderRadius:999,transition:'width .4s ease'}} />
                        </div>
                        <div style={{display:'flex',justifyContent:'space-between',marginTop:5,fontSize:'.7rem',color:'var(--t3)'}}>
                          <span>{c.applications_sent} sent</span>
                          <span style={{color:'var(--ok-text)',fontWeight:600}}>{c.successful_count} successful</span>
                        </div>
                      </div>
                    ))}
                  </div>
                  <div className="card" style={{padding:0,overflow:'hidden'}}>
                    <div className="flex-between" style={{padding:'16px 20px 0'}}>
                      <div className="card-title">All candidates</div>
                      <button className="btn-ghost btn-sm" onClick={loadCandidateSummary}><I.Refresh />Refresh</button>
                    </div>
                    <div className="table-wrap" style={{marginTop:12}}>
                      <table>
                        <thead><tr><th>Candidate</th><th>Sent</th><th>Pending</th><th>Successful</th></tr></thead>
                        <tbody>
                          {candidates.map(c=>(
                            <tr key={c.name}>
                              <td className="td-name">{c.name}</td>
                              <td>{c.applications_sent}</td>
                              <td>{c.pending_count>0?<span className="pill warn">{c.pending_count}</span>:'—'}</td>
                              <td>{c.successful_count>0?<span className="pill success">{c.successful_count}</span>:'—'}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                </>
              )}
            </>
          )}
        </div>
      </div>
      {message&&<div className="toast" onClick={()=>setMessage('')}>{message}</div>}
    </div>
  );
}

createRoot(document.getElementById('root')).render(<App />);
