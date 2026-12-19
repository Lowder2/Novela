import { useEffect, useRef, useState } from 'react';
import { api, errorMessage, type ImportPreview, type ImportSplit, type Project } from './api';

const fileLimit = 2_000_000;

export function ManuscriptImport({ project, position, onClose, onImported }: {
  project: Project;
  position: number;
  onClose: () => void;
  onImported: (ids: string[]) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [source, setSource] = useState('');
  const [fileName, setFileName] = useState('');
  const [split, setSplit] = useState<ImportSplit>('heading-1');
  const [preview, setPreview] = useState<ImportPreview | null>(null);
  const [selected, setSelected] = useState<number[]>([]);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');

  useEffect(() => {
    if (dialog.current && !dialog.current.open) dialog.current.showModal();
  }, []);

  function clearPreview() {
    setPreview(null);
    setSelected([]);
    setError('');
  }

  async function readFile(file: File) {
    setBusy('Reading file…');
    setError('');
    try {
      if (file.size > fileLimit) throw new Error('Choose a UTF-8 text file up to 2 MB, or import it in sections.');
      const text = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(await file.arrayBuffer());
      setSource(text);
      setFileName(file.name);
      setSplit(file.name.toLowerCase().endsWith('.txt') ? 'chapter-line' : 'heading-1');
      clearPreview();
    } catch (failure) {
      setError(failure instanceof TypeError ? 'This file could not be read as UTF-8 text.' : errorMessage(failure));
    } finally {
      setBusy('');
    }
  }

  async function previewImport() {
    setBusy('Finding chapters…');
    clearPreview();
    try {
      setPreview(await api<ImportPreview>('/chapters/import/preview', { source, split }, project.workspace_id));
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy('');
    }
  }

  async function importChapters() {
    if (!preview || !selected.length) return;
    setBusy('Importing chapters…');
    setError('');
    try {
      const result = await api<{ chapter_ids: string[] }>('/chapters/import', {
        source, split, selected, position, preview_sha256: preview.preview_sha256, project_sha256: project.sha256,
      }, project.workspace_id);
      onImported(result.chapter_ids);
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy('');
    }
  }

  return (
    <dialog ref={dialog} className="workspace-dialog import-dialog" aria-labelledby="import-title"
      onCancel={event => { event.preventDefault(); if (!busy) onClose(); }}>
      <h2 id="import-title">Import manuscript</h2>
      <fieldset disabled={!!busy}>
        <label htmlFor="import-file">Choose a UTF-8 Markdown or text file</label>
        <input id="import-file" type="file" accept=".md,.markdown,.txt,text/markdown,text/plain"
          onChange={event => {
            const file = event.target.files?.[0];
            event.target.value = '';
            if (file) void readFile(file);
          }} />
        {fileName && <p className="hint">{fileName}</p>}
        <label htmlFor="import-text">Manuscript text</label>
        <textarea id="import-text" rows={7} value={source} placeholder="Paste your manuscript or open a file above."
          onChange={event => { setSource(event.target.value); setFileName(''); clearPreview(); }} />
        <label htmlFor="import-split">Chapter boundaries</label>
        <select id="import-split" value={split}
          onChange={event => { setSplit(event.target.value as ImportSplit); clearPreview(); }}>
          <option value="heading-1">Markdown headings (#)</option>
          <option value="heading-2">Markdown headings (##)</option>
          <option value="chapter-line">Lines starting with Chapter</option>
          <option value="single">Import as one chapter</option>
        </select>
        <button type="button" disabled={!source.trim()} onClick={() => void previewImport()}>Preview chapters</button>
        {preview && (
          <section className="import-selection" aria-labelledby="import-selection-title">
            <h3 id="import-selection-title">Select chapters to import</h3>
            <p className="hint">Chapters will be inserted {position > 0 ? 'after ' + project.chapters[position - 1].title : 'at the beginning'} as noncanonical drafts.</p>
            {preview.chapters.length > 1 && <button type="button"
              onClick={() => setSelected(preview.chapters.map(chapter => chapter.index))}>Select all</button>}
            <ul>
              {preview.chapters.map(chapter => (
                <li key={chapter.index}>
                  <label className="context-choice">
                    <input type="checkbox" checked={selected.includes(chapter.index)} onChange={event => {
                      const checked = event.target.checked;
                      setSelected(current => checked
                        ? [...current, chapter.index] : current.filter(index => index !== chapter.index));
                    }} />
                    {chapter.title}
                  </label>
                  <details className="optional">
                    <summary>Line {chapter.line} · {chapter.word_count.toLocaleString()} words</summary>
                    <pre>{chapter.excerpt}</pre>
                  </details>
                </li>
              ))}
            </ul>
          </section>
        )}
        <div className="actions">
          <button type="button" onClick={onClose}>Cancel</button>
          {preview && <button type="button" className="primary" disabled={!selected.length}
            onClick={() => void importChapters()}>Import {selected.length || ''} selected</button>}
        </div>
      </fieldset>
      {busy && <p role="status">{busy}</p>}
      {error && <p role="alert">{error}</p>}
    </dialog>
  );
}
