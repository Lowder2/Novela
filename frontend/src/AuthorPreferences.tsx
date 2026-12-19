import { useLayoutEffect, useRef, useState } from 'react';
import { api, errorMessage, type ParagraphReport, type ParagraphRhythm } from './api';

export function AuthorPreferences({ preference, disabled, error, onClose, onSave }: {
  preference: ParagraphRhythm;
  disabled: boolean;
  error: string;
  onClose: () => void;
  onSave: (value: ParagraphRhythm) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);
  const [enabled, setEnabled] = useState(preference.enabled);
  const [minimum, setMinimum] = useState(String(preference.min_words));
  const [maximum, setMaximum] = useState(String(preference.max_words));
  const min = Number(minimum);
  const max = Number(maximum);
  const valid = Number.isSafeInteger(min) && Number.isSafeInteger(max) && min >= 1 && max >= min;
  const changed = enabled !== preference.enabled || min !== preference.min_words || max !== preference.max_words;
  return (
    <dialog ref={dialog} className="workspace-dialog author-preferences" aria-labelledby="preferences-title"
      onCancel={event => { event.preventDefault(); if (!disabled) onClose(); }}>
      <h2 id="preferences-title">Author preferences</h2>
      <p className="hint">Set the paragraph length range for local checks in this novel.</p>
      <form onSubmit={event => {
        event.preventDefault();
        if (valid) onSave({ enabled, min_words: min, max_words: max });
      }}>
        <fieldset disabled={disabled}>
          <label className="context-choice">
            <input type="checkbox" checked={enabled} onChange={event => setEnabled(event.target.checked)} />
            Enable paragraph rhythm checks
          </label>
          <label htmlFor="paragraph-min">Minimum words per paragraph</label>
          <input id="paragraph-min" type="number" min={1} step={1} required value={minimum}
            onChange={event => setMinimum(event.target.value)} />
          <label htmlFor="paragraph-max">Maximum words per paragraph</label>
          <input id="paragraph-max" type="number" min={min || 1} step={1} required value={maximum}
            onChange={event => setMaximum(event.target.value)} />
          {error && <p role="alert">{error}</p>}
          <div className="actions">
            <button type="button" onClick={onClose}>Cancel</button>
            <button type="submit" className="primary" disabled={!valid || !changed}>Save preferences</button>
          </div>
        </fieldset>
      </form>
    </dialog>
  );
}

export function ParagraphCheck({ body, preference, workspaceId, disabled, candidate }: {
  body: string;
  preference: ParagraphRhythm;
  workspaceId: string;
  disabled: boolean;
  candidate: boolean;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [report, setReport] = useState<{ body: string; data: ParagraphReport } | null>(null);
  const current = report?.body === body ? report.data : null;

  async function check() {
    setBusy(true);
    setError('');
    setReport(null);
    try {
      setReport({ body, data: await api<ParagraphReport>('/chapters/style-check', { body }, workspaceId) });
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <details className="optional paragraph-check">
      <summary>{candidate ? 'Candidate paragraph rhythm' : 'Manuscript paragraph rhythm'}</summary>
      <p className="hint">Preferred range: {preference.min_words}–{preference.max_words} words per paragraph.</p>
      <button type="button" disabled={busy || disabled || !body.trim()} onClick={() => void check()}>
        {busy ? 'Checking…' : 'Check paragraph rhythm'}
      </button>
      {error && <p role="alert">{error}</p>}
      {current && <>
        <p role="status" className="hint">
          {current.paragraphs === 0 ? 'No prose paragraphs found.' :
            current.findings.length === 0 ? 'All checked paragraphs are within your preferred range.' :
              current.findings.length + ' of ' + current.paragraphs + ' paragraphs fall outside your preferred range.'}
        </p>
        {!!current.findings.length && <ul>
          {current.findings.map(finding => (
            <li key={finding.line}>
              <strong>Line {finding.line} · {finding.words} {finding.words === 1 ? 'word' : 'words'} · {finding.kind}</strong>
              <p>{finding.excerpt}</p>
            </li>
          ))}
        </ul>}
      </>}
    </details>
  );
}
