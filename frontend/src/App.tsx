import { useEffect, useRef, useState } from 'react';
import {
  api, errorMessage, saveChapter, streamDraft,
  type Candidate, type Chapter, type ChapterEdit, type DraftOptions, type Model, type Preview,
  type Project, type Result, type WorkspaceList,
} from './api';

const defaultOptions: DraftOptions = {
  model: '',
  instruction: 'Draft the chapter from its approved outline.',
  target_words: 1000,
  max_completion_tokens: 2048,
  model_profile: '',
};

type Draft = {
  runId: string;
  text: string;
  targetWords: number;
  result: Result | null;
};

type DocumentView = 'Manuscript' | 'Outline' | 'Candidate' | 'Compare';

type ManuscriptEditor = { body: string; context: string };

function editorValues(chapter: Chapter): ManuscriptEditor {
  const context = chapter.manuscript.metadata.context;
  return {
    body: chapter.manuscript.body.replace(/\r\n?/g, '\n'),
    context: Array.isArray(context) ? context.join('\n') : '',
  };
}

function DraftStatus({ result }: { result: Result }) {
  const elapsed = result.finished_at
    ? Math.round((Date.parse(result.finished_at) - Date.parse(result.started_at)) / 1000)
    : null;
  return (
    <>
      <p className="run-status">
        {result.status}{elapsed === null ? '' : ' · ' + elapsed + ' s'}
        {result.finish_reason ? ' · ' + result.finish_reason : ''}
      </p>
      {result.error && <p className="notice">{result.error.message}</p>}
      <details className="run-details">
        <summary>Run details</summary>
        <dl>
          <dt>Requested model</dt><dd>{result.requested_model}</dd>
          <dt>Returned model</dt><dd>{result.resolved_model ?? 'Unknown'}</dd>
          {Object.entries(result.usage ?? {}).map(([name, count]) => count !== null && (
            <div key={name}><dt>{name.replaceAll('_', ' ')}</dt><dd>{count.toLocaleString()}</dd></div>
          ))}
          {!result.usage && <><dt>Usage</dt><dd>Unknown</dd></>}
        </dl>
      </details>
    </>
  );
}

function RequestPreview({ preview }: { preview: Preview }) {
  const { budget } = preview;
  return (
    <div className="preview">
      <h3>Request preview</h3>
      <dl className="budget">
        <div><dt>Input estimate</dt><dd>{budget.estimated_input_tokens.toLocaleString()}</dd></div>
        <div><dt>Reserved output</dt><dd>{budget.reserved_completion_tokens.toLocaleString()}</dd></div>
        <div><dt>Safety margin</dt><dd>{budget.safety_margin.toLocaleString()}</dd></div>
        <div><dt>Total estimate</dt><dd>{budget.estimated_total_tokens.toLocaleString()}</dd></div>
        <div><dt>Model capacity</dt><dd>{budget.context_capacity?.toLocaleString() ?? 'Unknown'}</dd></div>
      </dl>
      <details open>
        <summary>Ordered context sources</summary>
        <ol className="sources">
          {preview.manifest.map(source => (
            <li key={source.path}>
              <span>{source.path}</span>
              <small>≈ {source.estimated_tokens.toLocaleString()} tokens</small>
            </li>
          ))}
        </ol>
      </details>
      {preview.warnings.length > 0 && (
        <ul className="warnings">{preview.warnings.map(warning => <li key={warning}>{warning}</li>)}</ul>
      )}
      <details>
        <summary>Full request JSON</summary>
        <p className="hint">{preview.provider_url}</p>
        <pre className="payload">{JSON.stringify(preview.request_preview, null, 2)}</pre>
      </details>
    </div>
  );
}

export default function App() {
  const [workspaces, setWorkspaces] = useState<WorkspaceList['workspaces']>([]);
  const [project, setProject] = useState<Project | null>(null);
  const [chapterId, setChapterId] = useState('');
  const [chapter, setChapter] = useState<Chapter | null>(null);
  const [editor, setEditor] = useState<ManuscriptEditor | null>(null);
  const [view, setView] = useState<DocumentView>('Manuscript');
  const [options, setOptions] = useState(defaultOptions);
  const [models, setModels] = useState<Model[] | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [accepted, setAccepted] = useState(false);
  const stream = useRef<AbortController | null>(null);
  const activeAction = useRef(false);

  async function perform(label: string, action: () => Promise<void>) {
    if (activeAction.current) return;
    activeAction.current = true;
    setBusy(label);
    setError('');
    setNotice('');
    try {
      await action();
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      activeAction.current = false;
      setBusy('');
    }
  }

  function resetChapter() {
    setChapter(null);
    setEditor(null);
    setView('Manuscript');
    setPreview(null);
    setDraft(null);
    setAccepted(false);
  }

  async function loadChapter(id: string, workspaceId: string) {
    resetChapter();
    setChapterId(id);
    setChapter(await api<Chapter>('/chapters/' + encodeURIComponent(id), undefined, workspaceId));
  }

  async function loadProject(expectedId: string) {
    setProject(null);
    setChapterId('');
    resetChapter();
    const next = await api<Project>('/project', undefined, expectedId);
    if (next.workspace_id !== expectedId) throw new Error('The active workspace changed. Reload the workspace list.');
    setProject(next);
    if (next.chapters[0]) await loadChapter(next.chapters[0].id, expectedId);
  }

  function loadWorkspaces() {
    void perform('Loading workspaces…', async () => {
      const listing = await api<WorkspaceList>('/workspaces');
      setWorkspaces(listing.workspaces);
      if (listing.active_workspace_id) await loadProject(listing.active_workspace_id);
      else {
        setProject(null);
        setChapterId('');
        resetChapter();
      }
    });
  }

  useEffect(loadWorkspaces, []);

  function changeOption<K extends keyof DraftOptions>(key: K, value: DraftOptions[K]) {
    setOptions(previous => ({ ...previous, [key]: value }));
    setPreview(null);
    setNotice('');
    setError('');
  }

  function refreshModels() {
    void perform('Refreshing model catalog…', async () => {
      const response = await api<{ models: Model[] }>('/models/refresh', {}, project?.workspace_id);
      setModels(response.models);
      setPreview(null);
    });
  }

  const model = models?.find(item => item.id === options.model.trim());
  const locked = String(chapter?.manuscript.metadata.status ?? '').trim().toLowerCase() === 'locked';
  const wordCount = draft?.text.match(/\S+/gu)?.length ?? 0;
  const editorBase = editor && chapter ? editorValues(chapter) : null;
  const hasEdits = !!editor && !!editorBase && (editor.body !== editorBase.body || editor.context !== editorBase.context);

  useEffect(() => {
    if (!hasEdits) return;
    function warnBeforeLeaving(event: BeforeUnloadEvent) {
      event.preventDefault();
      event.returnValue = '';
    }
    window.addEventListener('beforeunload', warnBeforeLeaving);
    return () => window.removeEventListener('beforeunload', warnBeforeLeaving);
  }, [hasEdits]);

  function submitEdit() {
    if (!chapter || !project || !editor || !editorBase || !hasEdits) return;
    const edit: ChapterEdit = { sha256: chapter.manuscript.sha256 };
    if (editor.body !== editorBase.body) {
      const original = chapter.manuscript.body;
      edit.body = original.includes('\r\n') && !original.replaceAll('\r\n', '').includes('\n')
        ? editor.body.replaceAll('\n', '\r\n') : editor.body;
    }
    if (editor.context !== editorBase.context) {
      edit.context = editor.context.split('\n').filter(path => path !== '');
    }
    void perform('Saving chapter…', async () => {
      setChapter(await saveChapter(chapterId, edit, project.workspace_id));
      setEditor(null);
      setPreview(null);
      setDraft(null);
      setAccepted(false);
      setNotice('Chapter saved. Preview a new request to review the saved context.');
    });
  }

  function prepare() {
    void perform('Preparing preview…', async () => {
      setPreview(null);
      setPreview(await api<Preview>('/context/preview', {
        ...options,
        chapter_id: chapterId,
        model: options.model.trim(),
        model_profile: options.model_profile.trim() || null,
        context_capacity: model?.context_capacity ?? null,
      }, project?.workspace_id));
    });
  }

  async function readCandidate(runId: string, targetWords: number) {
    const saved = await api<Candidate>('/generations/' + encodeURIComponent(runId), undefined, project?.workspace_id);
    if (saved.result.chapter_id !== chapterId) {
      throw new Error('This candidate belongs to another chapter.');
    }
    setDraft({ runId, text: saved.candidate, result: saved.result, targetWords });
  }

  function generate(approval: Preview, workspaceId: string) {
    void perform('Waiting for provider…', async () => {
      const controller = new AbortController();
      const targetWords = options.target_words;
      let runId = '';
      stream.current = controller;
      setPreview(null);
      setDraft(null);
      setAccepted(false);
      setView('Candidate');
      try {
        await streamDraft(approval.approval_id, workspaceId, controller.signal, event => {
          if (event.kind === 'start') {
            if (event.data.chapter_id !== chapterId) throw new Error('The draft target changed.');
            runId = event.data.run_id;
            setDraft({ runId, text: '', result: null, targetWords });
          } else if (event.kind === 'delta') {
            setBusy('Streaming candidate…');
            setDraft(current => current && { ...current, text: current.text + event.data.text });
          } else {
            setDraft(current => current && { ...current, result: event.data });
          }
        });
        if (!runId) throw new Error('The server did not return a run ID.');
        await readCandidate(runId, targetWords);
      } catch (failure) {
        if (controller.signal.aborted) {
          setNotice(runId
            ? 'The stream was stopped locally. Reload the saved candidate to check its final status.'
            : 'The stream was stopped before the server reported a run ID.');
        } else {
          throw failure;
        }
      } finally {
        stream.current = null;
      }
    });
  }

  function accept(candidate: Draft) {
    void perform('Accepting candidate…', async () => {
      await api('/generations/' + encodeURIComponent(candidate.runId) + '/accept', {}, project?.workspace_id);
      setAccepted(true);
      setNotice('Candidate accepted. The previous manuscript was saved with this run.');
      setView('Manuscript');
      setChapter(null);
      setChapter(await api<Chapter>('/chapters/' + encodeURIComponent(chapterId), undefined, project?.workspace_id));
    });
  }

  const title = chapter?.manuscript.metadata.title ?? project?.chapters.find(item => item.id === chapterId)?.title;
  const context = chapter?.manuscript.metadata.context;
  const canAccept = draft?.result?.status === 'completed' && wordCount > 0 && !locked && !accepted && !!chapter;
  const views: DocumentView[] = ['Manuscript', 'Outline', 'Candidate', 'Compare'];

  return (
    <>
      <header className="masthead">
        <a className="brand" href="/" aria-label="Novela home">Novela<span>.</span></a>
        <div className="workspace-picker">
          <label htmlFor="workspace">Workspace</label>
          <select id="workspace" value={project?.workspace_id ?? ''} disabled={!!busy || !!editor || !workspaces.length}
            onChange={event => {
              const id = event.target.value;
              void perform('Opening workspace…', async () => {
                await api('/workspaces', { workspace_id: id });
                await loadProject(id);
              });
            }}>
            <option value="" disabled>Choose a workspace</option>
            {workspaces.map(item => <option value={item.id} key={item.id}>{item.name}</option>)}
          </select>
        </div>
      </header>

      {(busy || error || notice) && (
        <div className="feedback">
          {busy && <span role="status">{busy}</span>}
          {notice && <span role="status">{notice}</span>}
          {error && <span role="alert">{error}</span>}
        </div>
      )}

      {!project ? (
        <main className="welcome">
          <h1>Open a novel</h1>
          {workspaces.length > 0
            ? <p>Choose a workspace to read its chapters and prepare a draft.</p>
            : <p>Start the local API with a novel folder in <code>NOVELA_WORKSPACES</code>, then reload the list.</p>}
          <button disabled={!!busy} onClick={loadWorkspaces}>Reload workspaces</button>
        </main>
      ) : (
        <div className="workspace-layout">
          <aside className="chapters" aria-label="Chapter navigation">
            <h2>{project.title}</h2>
            <nav aria-label="Chapters">
              {project.chapters.map(item => (
                <button key={item.id} aria-current={chapterId === item.id ? 'true' : undefined}
                  disabled={!!busy || !!editor} onClick={() => void perform('Loading chapter…', () => loadChapter(item.id, project.workspace_id))}>
                  <span>{item.title}</span>
                  <small>{item.status}{item.canon_status === 'noncanonical' ? ' · noncanonical' : ''}</small>
                </button>
              ))}
            </nav>
          </aside>

          <main className="writing">
            <div className="chapter-heading">
              <h1>{typeof title === 'string' ? title : 'Choose a chapter'}</h1>
              {locked && <span className="locked">Locked</span>}
            </div>
            <nav className="document-nav" aria-label="Chapter views">
              {views.map(item => (
                <button key={item} aria-pressed={item === view}
                  disabled={!!editor || (item === 'Compare' ? !chapter || !draft : item !== 'Candidate' && !chapter)}
                  onClick={() => setView(item)}>{item}</button>
              ))}
            </nav>

            {view === 'Manuscript' && (editor ? (
              <form className="chapter-editor" onSubmit={event => { event.preventDefault(); submitEdit(); }}>
                <fieldset disabled={!!busy}>
                  <label htmlFor="manuscript-edit">Manuscript Markdown</label>
                  <textarea id="manuscript-edit" rows={15} value={editor.body}
                    onChange={event => setEditor({ ...editor, body: event.target.value })} />
                  <label htmlFor="context-edit">Context paths</label>
                  <p id="context-help" className="hint">Enter one workspace-relative Markdown path per line, in the order you want it used within each section.</p>
                  <textarea id="context-edit" rows={6} spellCheck={false} aria-describedby="context-help" value={editor.context}
                    onChange={event => setEditor({ ...editor, context: event.target.value })} />
                  <div className="actions">
                    <button className="primary" type="submit" disabled={!hasEdits}>Save chapter</button>
                    <button type="button" onClick={() => { setEditor(null); setError(''); }}>
                      {hasEdits ? 'Discard edits' : 'Cancel editing'}
                    </button>
                  </div>
                </fieldset>
              </form>
            ) : (
              <>
                {chapter && !locked && <button disabled={!!busy} onClick={() => {
                  setEditor(editorValues(chapter));
                  setPreview(null);
                  setNotice('');
                  setError('');
                }}>Edit chapter</button>}
                <pre className="prose">{chapter?.manuscript.body || 'The manuscript is empty.'}</pre>
              </>
            ))}
            {view === 'Outline' && <pre className="prose">{chapter?.outline.body || 'The outline is empty.'}</pre>}
            {view === 'Candidate' && <pre className="prose">{draft?.text || 'Candidate prose will appear here.'}</pre>}
            {view === 'Compare' && (
              <div className="comparison">
                <section><h3>Manuscript</h3><pre className="prose">{chapter?.manuscript.body || 'The manuscript is empty.'}</pre></section>
                <section><h3>Candidate</h3><pre className="prose">{draft?.text || 'The candidate is empty.'}</pre></section>
              </div>
            )}

            {(view === 'Candidate' || view === 'Compare') && draft && (
              <div className="review">
                {draft.result && <DraftStatus result={draft.result} />}
                <p className="hint">{wordCount.toLocaleString()} words · target {draft.targetWords.toLocaleString()} · counted as whitespace-separated groups</p>
                {draft.result?.status === 'completed' && wordCount !== draft.targetWords && (
                  <p className="hint">The candidate differs from the requested length.</p>
                )}
                <div className="actions">
                  <button disabled={!!busy} onClick={() => void perform('Reading saved candidate…',
                    () => readCandidate(draft.runId, draft.targetWords))}>Reload candidate</button>
                  <button className="primary" disabled={!!busy || !canAccept}
                    onClick={() => accept(draft)}>{accepted ? 'Accepted' : 'Accept into manuscript'}</button>
                </div>
              </div>
            )}
          </main>

          <aside className="draft-panel" aria-label="Draft settings and context">
            <h2>Draft settings</h2>
            {chapter ? (
              <>
                <form onSubmit={event => { event.preventDefault(); prepare(); }}>
                  <fieldset disabled={!!busy || !!editor}>
                    <label htmlFor="model">Model ID</label>
                    <input id="model" required list="models" value={options.model} autoComplete="off"
                      onChange={event => changeOption('model', event.target.value)} />
                    <datalist id="models">
                      {models?.filter(item => !item.offline).map(item => <option key={item.id} value={item.id} />)}
                    </datalist>
                    <div className="catalog">
                      <button type="button" onClick={refreshModels}>Refresh models</button>
                      {models && <small>{models.length} in catalog</small>}
                    </div>
                    {model?.offline && <p className="notice">This model is marked offline.</p>}
                    <label htmlFor="instruction">Instruction</label>
                    <textarea id="instruction" rows={3} required value={options.instruction}
                      onChange={event => changeOption('instruction', event.target.value)} />
                    <div className="number-fields">
                      <label htmlFor="words">Target words
                        <input id="words" type="number" min="1" required value={options.target_words || ''}
                          onChange={event => changeOption('target_words', Number(event.target.value))} />
                      </label>
                      <label htmlFor="completion">Output tokens
                        <input id="completion" type="number" min="1" required value={options.max_completion_tokens || ''}
                          onChange={event => changeOption('max_completion_tokens', Number(event.target.value))} />
                      </label>
                    </div>
                    <details className="optional">
                      <summary>Model profile</summary>
                      <label htmlFor="profile">Workspace-relative profile path</label>
                      <input id="profile" value={options.model_profile} placeholder="memory/model-profiles/…"
                        onChange={event => changeOption('model_profile', event.target.value)} />
                    </details>
                    <button type="submit" className="primary">Preview request</button>
                  </fieldset>
                </form>

                {preview ? <RequestPreview preview={preview} /> : (
                  <details className="context">
                    <summary>Chapter context</summary>
                    <p className="hint">The request preview also lists included directives and the approved outline.</p>
                    {Array.isArray(context) && context.length > 0 && (
                      <ul className="sources">{context.map((source, index) => <li key={index}>{String(source)}</li>)}</ul>
                    )}
                  </details>
                )}
                {preview && (
                  <div className="approval">
                    <p className="hint">Generation sends this request to the provider and may incur charges.</p>
                    <button className="primary" disabled={!!busy || preview.budget.status === 'exceeded' || !!model?.offline}
                      onClick={() => generate(preview, project.workspace_id)}>Approve and generate</button>
                  </div>
                )}
                {stream.current && <button className="stop" disabled={stream.current.signal.aborted}
                  onClick={() => { stream.current?.abort(); setBusy('Stopping stream…'); }}>Stop stream</button>}
              </>
            ) : <p className="hint">Load a chapter to prepare a request.</p>}
          </aside>
        </div>
      )}
    </>
  );
}
