import React, { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import './style.css';

const API_BASE = '/api';

function splitName(value) {
  const parts = value.trim().split(/\s+/).filter(Boolean);
  return {
    first_name: parts[0] || null,
    last_name: parts.length > 1 ? parts.slice(1).join(' ') : null,
  };
}

function App() {
  const [loggedIn, setLoggedIn] = useState(false);
  const storedName = localStorage.candidateName || '';
  const storedNameParts = splitName(storedName);
  const [name, setName] = useState(storedName);
  const [firstName, setFirstName] = useState(storedNameParts.first_name || '');
  const [lastName, setLastName] = useState(storedNameParts.last_name || '');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [resume, setResume] = useState('');
  const [supportingDocument, setSupportingDocument] = useState('');
  const [profile, setProfile] = useState(null);
  const [urls, setUrls] = useState(['']);
  const [batch, setBatch] = useState(null);
  const [apps, setApps] = useState([]);
  const [candidates, setCandidates] = useState([]);
  const [message, setMessage] = useState('');
  const [starting, setStarting] = useState(false);
  const [activePage, setActivePage] = useState('apply');
  const hasJobUrls = urls.some((url) => url.trim());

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
      if (response.status >= 500) {
        throw Error('API backend is unavailable. Start it with: python -m uvicorn backend.main:app --host 127.0.0.1 --port 8001');
      }
      throw Error('The API returned an invalid response. Check that the backend is running.');
    }
    if (!response.ok) throw Error(data.detail || 'Request failed');
    return data;
  };

  async function refreshCandidates(candidateName = name) {
    try {
      const data = await api('/candidates/summary');
      if (!Array.isArray(data.candidates)) throw Error('Candidate summary response was invalid.');
      const displayName = candidateName.trim();
      const listed = data.candidates.some(
        (candidate) => candidate.name.toLocaleLowerCase() === displayName.toLocaleLowerCase(),
      );
      setCandidates(
        displayName && !listed
          ? [{
            name: displayName,
            applications_sent: 0,
            pending_count: 0,
            successful_count: 0,
          }, ...data.candidates]
          : data.candidates,
      );
    } catch (error) {
      setMessage(error.message);
    }
  }

  async function login() {
    if (!email.trim() || !password) {
      setMessage('Enter the demo email and password shown below.');
      return;
    }
    try {
      const session = await api('/session/login', {
        method: 'POST',
        body: JSON.stringify({ email: email.trim(), password }),
      });
      localStorage.removeItem('token');
      const displayName = localStorage.candidateName || session.name;
      const displayNameParts = splitName(displayName);
      localStorage.candidateName = displayName;
      setName(displayName);
      setFirstName(displayNameParts.first_name || '');
      setLastName(displayNameParts.last_name || '');
      setLoggedIn(true);
      setMessage('');
      setPassword('');
      await refreshCandidates(displayName);
    } catch (error) {
      setMessage(error.message);
    }
  }

  async function logout() {
    try {
      await api('/session/logout', { method: 'POST' });
    } catch (error) {
      setMessage(error.message);
    } finally {
      setLoggedIn(false);
      setResume('');
      setSupportingDocument('');
      setProfile(null);
      setBatch(null);
      setApps([]);
      setCandidates([]);
      setUrls(['']);
    }
  }

  async function upload(file) {
    try {
      const form = new FormData();
      form.append('file', file);
      const data = await api('/resume/upload', { method: 'POST', body: form });
      setResume(data.resume_id);
      const parsedProfile = { ...data.parsed_profile };
      const candidateName = [firstName.trim(), lastName.trim()].filter(Boolean).join(' ').trim()
        || name.trim()
        || parsedProfile.full_name
        || '';
      if (candidateName) {
        Object.assign(parsedProfile, {
          full_name: candidateName,
          ...splitName(candidateName),
        });
      }
      setProfile((current) => {
        const supportingDocument = current?.supporting_document;
        return {
          ...parsedProfile,
          ...(supportingDocument?.parsed_profile || {}),
          ...(supportingDocument ? { supporting_document: supportingDocument } : {}),
        };
      });
      const candidateNameParts = splitName(candidateName);
      if (candidateName) {
        setName(candidateName);
        localStorage.candidateName = candidateName;
        setFirstName(candidateNameParts.first_name || '');
        setLastName(candidateNameParts.last_name || '');
      }
      setMessage('Resume parsed; review and correct the fields below.');
    } catch (error) {
      setMessage(error.message);
    }
  }

  async function uploadSupportingDocument(file) {
    try {
      const form = new FormData();
      form.append('file', file);
      const data = await api('/supporting-document/upload', { method: 'POST', body: form });
      setSupportingDocument(data.document_id);
      setProfile((current) => ({
        ...(current || {}),
        ...(data.parsed_profile || {}),
        supporting_document: {
          document_id: data.document_id,
          original_filename: data.original_filename,
          parsed_profile: data.parsed_profile || {},
          extracted_text: data.extracted_text || '',
        },
      }));
      setMessage('Supporting candidate DOCX parsed and stored.');
    } catch (error) {
      setMessage(error.message);
    }
  }

  async function save() {
    try {
      await api(`/resume/${resume}/profile`, {
        method: 'PUT',
        body: JSON.stringify({ profile }),
      });
      setMessage('Reviewed profile saved.');
      await refreshCandidates();
    } catch (error) {
      setMessage(error.message);
    }
  }

  async function refresh(id = batch) {
    if (!id) return;
    try {
      const data = await api(`/applications/batch/${id}`);
      setApps(data.applications);
      setBatch(id);
    } catch (error) {
      setMessage(error.message);
    }
  }

  useEffect(() => {
    if (!batch) return undefined;
    const interval = window.setInterval(() => {
      refresh(batch);
    }, 2000);
    return () => window.clearInterval(interval);
  }, [batch]);

  async function start() {
    const jobUrls = urls.map((url) => url.trim()).filter(Boolean);
    if (!resume || !supportingDocument) {
      setMessage('Upload a resume and supporting candidate DOCX before starting.');
      return;
    }
    if (!jobUrls.length) {
      setMessage('Enter at least one HTTPS job application URL.');
      return;
    }
    setStarting(true);
    setMessage('Opening the job page and matching empty fields to resume facts with the local LLM...');
    try {
      await api(`/resume/${resume}/profile`, {
        method: 'PUT',
        body: JSON.stringify({ profile }),
      });
      const data = await api('/applications/start', {
        method: 'POST',
        body: JSON.stringify({
          candidate_id: 'local-user',
          resume_id: resume,
          supporting_document_id: supportingDocument,
          urls: jobUrls,
        }),
      });
      setBatch(data.batch_id);
      await refresh(data.batch_id);
      await refreshCandidates();
      setMessage(
        'Opened a fresh Playwright page for each job URL. Review the form; ' +
          'unknown fields and submission are left to you.',
      );
    } catch (error) {
      setMessage(error.message);
    } finally {
      setStarting(false);
    }
  }

  async function act(id, suffix) {
    try {
      const data = await api(`/applications/${id}/${suffix}`, {
        method: 'POST',
        body: JSON.stringify({}),
      });
      setMessage(
        suffix === 'confirm-submission'
          ? 'Manual submission recorded.'
          : JSON.stringify(data),
      );
      await refresh();
      await refreshCandidates();
    } catch (error) {
      setMessage(error.message);
    }
  }

  if (!loggedIn) {
    return (
      <main>
        <header>
          <h1>Job Application Assistant</h1>
          <p>Sign in with the demo credentials to continue.</p>
        </header>
        <section>
          <h2>Login</h2>
          <form autoComplete="off" onSubmit={(event) => {
            event.preventDefault();
            login();
          }}>
            <label>
              Email
              <input
                type="email"
                autoComplete="off"
                autoFocus
                placeholder="Email"
                value={email}
                onChange={(event) => setEmail(event.target.value)}
              />
            </label>
            <label>
              Password
              <input
                type="password"
                autoComplete="off"
                placeholder="Password"
                value={password}
                onChange={(event) => setPassword(event.target.value)}
              />
            </label>
            <button type="submit" disabled={!email.trim() || !password}>Log in</button>
            <button type="button" onClick={() => {
              setEmail('demo@example.com');
              setPassword('DemoPass123!');
              setMessage('');
            }}>
              Use demo credentials
            </button>
          </form>
        </section>
        {message && <aside>{message}</aside>}
        <footer>
          <h2>Demo credentials</h2>
          <p>Email: <code>demo@example.com</code></p>
          <p>Password: <code>DemoPass123!</code></p>
        </footer>
      </main>
    );
  }

  return (
    <main>
      <header>
        <h1>Apply, with your review</h1>
        <div className="header-bar">
          <p>AI-assisted job application workspace</p>
          <div className="header-actions">
            <span>Welcome, {name}</span>
            <button className="button-secondary" onClick={logout}>Log out</button>
          </div>
        </div>
        <nav className="page-nav" aria-label="Main pages">
          <button
            className={activePage === 'apply' ? 'nav-button active' : 'nav-button'}
            aria-current={activePage === 'apply' ? 'page' : undefined}
            onClick={() => setActivePage('apply')}
          >
            <span>01</span> Prepare applications
          </button>
          <button
            className={activePage === 'candidates' ? 'nav-button active' : 'nav-button'}
            aria-current={activePage === 'candidates' ? 'page' : undefined}
            onClick={() => {
              setActivePage('candidates');
              refreshCandidates();
            }}
          >
            <span>02</span> Candidate overview
          </button>
        </nav>
      </header>
      {activePage === 'apply' ? (
        <>
          <section className="page-intro">
            <p className="eyebrow">PAGE 01 / APPLICATION WORKFLOW</p>
            <h2>Prepare a job application</h2>
            <p>Add the candidate profile and one or more HTTPS job links. You review and submit each application yourself.</p>
          </section>
          <section>
            <div className="section-heading">
              <span className="step-number">01</span>
              <div>
                <h2>Candidate and resume</h2>
                <p>Review the name and upload a PDF or DOCX resume plus the supporting candidate DOCX.</p>
              </div>
            </div>
            <div className="row">
              <label>
                First name
                <input
                  autoComplete="given-name"
                  placeholder="First name"
                  value={firstName}
                  onChange={(event) => {
                    const value = event.target.value;
                    setFirstName(value);
                    const fullName = [value, lastName].filter((part) => part.trim()).join(' ').trim();
                    setName(fullName);
                    localStorage.candidateName = fullName;
                    setProfile((current) => current ? {
                      ...current,
                      full_name: fullName,
                      first_name: value,
                    } : current);
                  }}
                />
              </label>
              <label>
                Last name
                <input
                  autoComplete="family-name"
                  placeholder="Last name"
                  value={lastName}
                  onChange={(event) => {
                    const value = event.target.value;
                    setLastName(value);
                    const fullName = [firstName, value].filter((part) => part.trim()).join(' ').trim();
                    setName(fullName);
                    localStorage.candidateName = fullName;
                    setProfile((current) => current ? {
                      ...current,
                      full_name: fullName,
                      last_name: value,
                    } : current);
                  }}
                />
              </label>
            </div>
            <div className="resume-upload-options">
              <label className="resume-upload-option">
                Upload resume (PDF or DOCX)
                <input
                  type="file"
                  accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                  onChange={(event) => event.target.files[0] && upload(event.target.files[0])}
                />
              </label>
              <label className="resume-upload-option">
                Supporting candidate DOCX
                <input
                  type="file"
                  accept=".docx,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                  onChange={(event) => event.target.files[0] && uploadSupportingDocument(event.target.files[0])}
                />
              </label>
            </div>
            {profile && (
              <div className="profile-editor">
                <label htmlFor="reviewed-profile">Parsed profile (review and edit)</label>
                <textarea
                  id="reviewed-profile"
                  rows="10"
                  value={JSON.stringify(profile, null, 2)}
                  onChange={(event) => {
                    try {
                      setProfile(JSON.parse(event.target.value));
                    } catch {
                      // Keep the last valid profile while the user edits JSON.
                    }
                  }}
                />
                <button className="button-secondary" onClick={save}>Save reviewed profile</button>
              </div>
            )}
          </section>
          <section>
            <div className="section-heading">
              <span className="step-number">02</span>
              <div>
                <h2>Job application URLs</h2>
                <p>Add the public HTTPS job pages to open for review.</p>
              </div>
            </div>
            {urls.map((url, index) => (
              <div className="row url-row" key={index}>
                <input
                  aria-label={`Job application URL ${index + 1}`}
                  type="url"
                  placeholder="https://company.com/careers/job"
                  value={url}
                  onChange={(event) => setUrls(urls.map((current, i) => i === index ? event.target.value : current))}
                />
                {urls.length > 1 && (
                  <button className="button-secondary" onClick={() => setUrls(urls.filter((_, i) => i !== index))}>Remove</button>
                )}
              </div>
            ))}
            <div className="form-actions">
              <button className="button-secondary" onClick={() => setUrls([...urls, ''])}>Add another URL</button>
              {(!resume || !supportingDocument) && <p>Upload a resume and supporting DOCX to enable application preparation.</p>}
              {resume && !hasJobUrls && <p>Enter an HTTPS job URL to continue.</p>}
            </div>
            <button className="button-primary" disabled={!resume || !supportingDocument || !hasJobUrls || starting} onClick={start}>
              {starting ? 'Opening job pages...' : 'Start applications'}
            </button>
          </section>
          {batch && (
            <section>
              <div className="section-heading">
                <span className="step-number">03</span>
                <div>
                  <h2>Application progress</h2>
                  <p>Review each opened page and complete its form manually.</p>
                </div>
                <button className="button-secondary" onClick={() => refresh()}>Refresh status</button>
              </div>
              {apps.map((application) => (
                <article className="application-card" key={application.application_id}>
                  <div className="application-card-heading">
                    <h3>{application.company_name || application.portal_type || 'Job application'}</h3>
                    <span className="status-pill">{application.application_status}</span>
                  </div>
                  <a href={application.job_url} target="_blank" rel="noreferrer">{application.job_url}</a>
                  <p>{application.error_details}</p>
                  {application.filled_field_count > 0 && (
                    <p>Filled {application.filled_field_count} matching profile fields: {application.filled_field_labels.join(', ')}.</p>
                  )}
                  {[
                    'Matching application fields with AI',
                    'Ready for review',
                    'Opened for manual entry',
                    'Awaiting final approval',
                    'Requires manual intervention',
                  ].includes(application.application_status) && (
                    <button className="button-secondary" onClick={() => act(application.application_id, 'confirm-submission')}>
                      I submitted this application
                    </button>
                  )}
                  {application.application_status === 'Awaiting final approval' && (
                    <>
                      <p>Review the job site and all answers before approving.</p>
                      <button onClick={() => act(application.application_id, 'approve')}>Approve</button>
                      <button className="button-secondary" onClick={() => act(application.application_id, 'reject')}>Reject</button>
                    </>
                  )}
                </article>
              ))}
              {apps.length === 0 && (
                <article className="application-card">
                  <div className="application-card-heading">
                    <h3>Loading application status...</h3>
                    <span className="status-pill">Starting</span>
                  </div>
                  <p>The automation batch was created. Status and Playwright progress will appear here shortly.</p>
                </article>
              )}
            </section>
          )}
        </>
      ) : (
        <>
          <section className="page-intro">
            <p className="eyebrow">PAGE 02 / CANDIDATE OVERVIEW</p>
            <h2>Candidate application summary</h2>
            <p>Sent counts include submission attempts. Successful counts require a manual submission confirmation. This app never submits forms for you.</p>
            <button className="button-secondary" onClick={() => refreshCandidates()}>Refresh table</button>
          </section>
          <section className="table-section">
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Candidate name</th>
                    <th>Applications sent</th>
                    <th>Pending</th>
                    <th>Successful</th>
                  </tr>
                </thead>
                <tbody>
                  {candidates.length === 0 ? (
                    <tr><td className="empty-table" colSpan="4">No candidate records yet. Upload a resume on page 1 to get started.</td></tr>
                  ) : candidates.map((candidate) => (
                    <tr key={candidate.name}>
                      <td className="candidate-cell">{candidate.name}</td>
                      <td>{candidate.applications_sent}</td>
                      <td>{candidate.pending_count}</td>
                      <td><span className="success-count">{candidate.successful_count}</span></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}
      {message && <aside>{message}</aside>}
    </main>
  );
}

createRoot(document.getElementById('root')).render(<App />);
