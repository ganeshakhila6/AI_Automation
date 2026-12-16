import React, { useState } from 'react';
import { createRoot } from 'react-dom/client';
import './style.css';

const API_BASE = 'http://localhost:8001/api';

function App() {
  const [token, setToken] = useState(() => {
    const storedToken = localStorage.token;
    return !storedToken || storedToken === 'change-me' ? 'local-dev-token' : storedToken;
  });
  const [resume, setResume] = useState('');
  const [profile, setProfile] = useState(null);
  const [urls, setUrls] = useState(['']);
  const [batch, setBatch] = useState(null);
  const [apps, setApps] = useState([]);
  const [message, setMessage] = useState('');
  const [starting, setStarting] = useState(false);

  const api = async (path, options = {}) => {
    const response = await fetch(`${API_BASE}${path}`, {
      ...options,
      headers: {
        Authorization: `Bearer ${token}`,
        ...(options.body instanceof FormData ? {} : { 'Content-Type': 'application/json' }),
        ...options.headers,
      },
    });
    const data = await response.json();
    if (!response.ok) throw Error(data.detail || 'Request failed');
    return data;
  };

  async function upload(file) {
    try {
      const form = new FormData();
      form.append('file', file);
      const data = await api('/resume/upload', { method: 'POST', body: form });
      setResume(data.resume_id);
      setProfile(data.parsed_profile);
      setMessage('Resume parsed; review and correct the fields below.');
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

  async function start() {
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
          urls: urls.filter(Boolean),
        }),
      });
      setBatch(data.batch_id);
      await refresh(data.batch_id);
      setMessage(
        'Playwright is opening the job page. Review the form in its browser window; ' +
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
      setMessage(JSON.stringify(data));
      await refresh();
    } catch (error) {
      setMessage(error.message);
    }
  }

  return (
    <main>
      <header>
        <h1>Apply, with your review</h1>
        <p>AI-assisted application preparation. You review and submit applications yourself.</p>
      </header>
      <section>
        <label>
          API token
          <input value={token} onChange={(event) => {
            setToken(event.target.value);
            localStorage.token = event.target.value;
          }} />
        </label>
        <h2>1 · Resume</h2>
        <input
          type="file"
          accept=".pdf,.docx"
          onChange={(event) => event.target.files[0] && upload(event.target.files[0])}
        />
        {profile && (
          <>
            <textarea
              rows="12"
              value={JSON.stringify(profile, null, 2)}
              onChange={(event) => {
                try {
                  setProfile(JSON.parse(event.target.value));
                } catch {
                  // Keep the last valid profile while the user edits JSON.
                }
              }}
            />
            <button onClick={save}>Save reviewed profile</button>
          </>
        )}
      </section>
      <section>
        <h2>2 · Job application links</h2>
        {urls.map((url, index) => (
          <div className="row" key={index}>
            <input
              placeholder="https://..."
              value={url}
              onChange={(event) => setUrls(urls.map((current, i) => i === index ? event.target.value : current))}
            />
            <button onClick={() => setUrls(urls.filter((_, i) => i !== index))}>Remove</button>
          </div>
        ))}
        <button onClick={() => setUrls([...urls, ''])}>Add URL</button>
        <button disabled={!resume || starting} onClick={start}>
          {starting ? 'Starting...' : 'Start applications'}
        </button>
      </section>
      <section>
        <h2>3 · Progress & review</h2>
        <button onClick={() => refresh()}>Refresh status</button>
        {apps.map((application) => (
          <article key={application.application_id}>
            <h3>
              {application.company_name || application.portal_type || 'Job application'}
              {' · '}{application.application_status}
            </h3>
            <a href={application.job_url} target="_blank" rel="noreferrer">
              {application.job_url}
            </a>
            <p>{application.error_details}</p>
            {application.filled_field_count > 0 && (
              <p>
                Filled {application.filled_field_count} matching profile fields:
                {' '}{application.filled_field_labels.join(', ')}.
              </p>
            )}
            {application.application_status === 'Awaiting final approval' && (
              <>
                <p>Review the job site and all answers before approving.</p>
                <button onClick={() => act(application.application_id, 'approve')}>Approve</button>
                <button onClick={() => act(application.application_id, 'reject')}>Reject</button>
              </>
            )}
          </article>
        ))}
      </section>
      {message && <aside>{message}</aside>}
    </main>
  );
}

createRoot(document.getElementById('root')).render(<App />);
