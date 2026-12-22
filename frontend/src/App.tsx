import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import Markdown from 'react-markdown';
import type { Element as MarkdownElement, Root } from 'hast';
import novelaLogo from './assets/novela-logo.svg';
import { BibleEditor, categoryLabel, matchesBible } from './StoryBible';
import { EditorialReview, type ManualFinding } from './EditorialReview';
import { Continuity, type ContinuityChoice, type ContinuityProposal } from './Continuity';
import { ChapterRecordView, type ChapterRecordActivity } from './ChapterRecord';
import { completionBudgetLabel, previewCostLabel } from './CompletionBudget';
import { DraftContext, contextTitle } from './DraftContext';
import { AuthorPreferences, ParagraphCheck } from './AuthorPreferences';
import { ManuscriptImport } from './ManuscriptImport';
import { BibleImport, ViewOriginal } from './BibleImport';
import { CharacterProfile } from './CharacterProfile';
import type { ProfileChoice } from './api';
import { AddChapterDialog, ChapterList, chapterRemovalIssue } from './ChapterList';
import { WorkspaceDialog, WorkspaceSettings, type SettingsUpdate } from './WorkspaceDialog';
import { saveTheme, type Theme } from './theme';
import { WorkspaceManagement, WorkspaceSwitcher } from './WorkspaceManagement';
import { ActionPopover } from './ActionPopover';
import { TrashIcon } from './TrashIcon';
import { AddIcon, ImportIcon } from './SidebarActionIcons';
import {
  api, documentRoute, errorMessage, put, saveChapter, streamDraft,
  type Candidate, type Chapter, type ChapterEdit, type Document, type DraftOptions, type Model, type Preview,
  type Project, type Result, type WorkspaceList, type CompletionSettings, type LibraryDocument, type LibraryEntry,
  type ChapterSummary,
  type BibleEntry, type BibleSummary, type BibleChanges, type BibleSeed, type NewBibleEntry, type CreateBibleResult,
  type ChapterRecord, type LoreFact, type LoreSuggestion, type ContextListing, type ContextSuggestion, type PreviousSummary, type ParagraphRhythm,
  type TrashableWorkspace, type WorkspaceManagement as Management,
} from './api';

type WritingAction = 'draft_new' | 'draft_empty' | 'continue' | 'revise' | 'redraft';
type RemovalTarget = { title: string; sha256: string } & (
  { kind: 'chapter'; id: string } | { kind: 'entry'; path: string }
);

const writingLabels: Record<WritingAction, string> = {
  draft_new: 'Draft new chapter', draft_empty: 'Draft empty chapter', continue: 'Continue chapter',
  revise: 'Revise passage', redraft: 'Redraft chapter',
};

const defaultOptions: Omit<DraftOptions, 'max_completion_tokens' | 'operation'> = {
  model: '',
  instruction: '',
  target_words: 1000,
  model_profile: '',
};

function requestContext(saved: string[], previous: PreviousSummary | null, enabled: boolean,
  choices: Record<string, boolean>) {
  const defaults = new Set(saved);
  if (enabled && previous && !previous.issue) defaults.add(previous.path);
  return [...new Set([...defaults, ...Object.keys(choices)])].filter(path => choices[path] ?? defaults.has(path));
}

function destinationLabel(position: number, title: string) {
  const number = `Chapter ${position + 1}`;
  return title === number ? number : `${number} · ${title}`;
}

type Draft = {
  runId: string;
  text: string;
  targetWords?: number;
  result: Result | null;
};

type DocumentView = 'Manuscript' | 'Candidate' | 'Compare' | 'Record';

type ManuscriptEditor = { body: string; context: string; title: string; canon: string; surface: 'title' | 'manuscript' };

function CopyIcon() {
  return <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8"
    strokeLinecap="round" strokeLinejoin="round">
    <rect x="8" y="8" width="12" height="12" rx="2" />
    <path d="M4 15V6a2 2 0 0 1 2-2h9" />
  </svg>;
}

function ChapterActions({ children }: { children: ReactNode }) {
  return <ActionPopover triggerClass="chapter-actions-toggle" label="More chapter actions"
    panelClass="chapter-actions-popover" triggerContent={<span aria-hidden="true">•••</span>}>
    {children}
  </ActionPopover>;
}

function hideMatchingChapterHeading(title: string) {
  const comparable = (value: string) => value.trim().replace(/^(Chapter[ \t]+\d+)(?:[ \t]*:[ \t]*|[ \t]+[-–—][ \t]+)(?=\S)/, '$1: ');
  return () => (root: Root) => {
    const first = root.children.findIndex(node => node.type !== 'text' || node.value.trim());
    const heading = root.children[first];
    if (heading?.type !== 'element' || heading.tagName !== 'h1' || heading.children.length !== 1) return;
    const [label] = heading.children;
    // Remove only the rendered node. The source positions of the remaining nodes still refer to the full body.
    if (label.type === 'text' && comparable(label.value) === comparable(title)) root.children.splice(first, 1);
  };
}

function markManuscriptOffsets() {
  return (root: Root) => {
    function mark(node: Root | MarkdownElement) {
      for (const child of node.children) {
        if (child.type !== 'element') continue;
        if (child.position?.start.offset !== undefined && child.position.end.offset !== undefined) {
          child.properties.dataSourceStart = child.position.start.offset;
          child.properties.dataSourceEnd = child.position.end.offset;
        }
        mark(child);
      }
    }
    mark(root);
  };
}

function manuscriptClickOffset(body: string, x: number, y: number): number {
  const caret = document.caretPositionFromPoint?.(x, y);
  const range = caret ? null : document.caretRangeFromPoint?.(x, y);
  const node = caret?.offsetNode ?? range?.startContainer;
  const source = node?.parentElement?.closest<HTMLElement>('[data-source-start]');
  if (!source) return 0;

  const start = Number(source.dataset.sourceStart);
  const fragment = body.slice(start, Number(source.dataset.sourceEnd));
  const clickedText = node?.nodeType === Node.TEXT_NODE ? node.textContent : null;
  if (!clickedText) return start;

  const match = fragment.indexOf(clickedText);
  return match >= 0 && fragment.indexOf(clickedText, match + 1) < 0
    ? start + match + (caret?.offset ?? range?.startOffset ?? 0)
    : start;
}

// Review offsets are Unicode code points. Markdown source positions are UTF-16 offsets.
function highlightReviewPassage(source: string, span: [number, number]) {
  const characters = Array.from(source);
  const start = characters.slice(0, span[0]).join('').length;
  const end = start + characters.slice(...span).join('').length;

  return () => (root: Root) => {
    function highlight(node: Root | MarkdownElement) {
      node.children = node.children.flatMap((child): typeof node.children => {
        const from = child.position?.start.offset;
        const to = child.position?.end.offset;
        if (from === undefined || to === undefined || from >= end || to <= start) return [child];
        if (child.type === 'element') {
          if (from <= start && /^(p|h[1-6]|li|blockquote|pre)$/.test(child.tagName)) child.properties.dataReviewAnchor = true;
          highlight(child);
          return [child];
        }
        if (child.type !== 'text') return [child];
        const raw = source.slice(from, to);
        const left = Math.max(from, start) - from;
        const right = Math.min(to, end) - from;
        let first = left;
        let last = right;
        if (raw !== child.value) {
          // Markdown can decode escapes and entities. Only map an unchanged literal
          // when it is unique on both sides, or mark the whole rendered node.
          if (left === 0 && right === raw.length) {
            last = child.value.length;
          } else {
            const selected = raw.slice(left, right);
            first = child.value.indexOf(selected);
            if (first < 0 || raw.indexOf(selected) !== left || raw.lastIndexOf(selected) !== left ||
                child.value.lastIndexOf(selected) !== first) return [child];
            last = first + selected.length;
          }
        }
        const output: typeof node.children = [];
        if (first > 0) output.push({ type: 'text', value: child.value.slice(0, first) });
        output.push({ type: 'element', tagName: 'mark', properties: { dataReviewPassage: true },
          children: [{ type: 'text', value: child.value.slice(first, last) }] });
        if (last < child.value.length) output.push({ type: 'text', value: child.value.slice(last) });
        return output;
      });
    }
    highlight(root);
  };
}

function MarkdownProse({ text, empty, trackOffsets = false, highlight, chapterTitle }: {
  text?: string; empty: string; trackOffsets?: boolean; highlight?: [number, number]; chapterTitle?: string;
}) {
  const plugins = text && highlight ? [highlightReviewPassage(text, highlight)]
    : trackOffsets ? [markManuscriptOffsets] : [];
  if (chapterTitle) plugins.push(hideMatchingChapterHeading(chapterTitle));
  return (
    <div className="prose markdown-prose">
      {text
        ? <Markdown skipHtml rehypePlugins={plugins} components={{ img: ({ alt }) => <span>{alt}</span> }}>{text}</Markdown>
        : <p>{empty}</p>}
    </div>
  );
}

function editorValues(chapter: Chapter, surface: ManuscriptEditor['surface'] = 'manuscript'): ManuscriptEditor {
  const context = chapter.manuscript.metadata.context;
  return {
    surface,
    title: String(chapter.manuscript.metadata.title ?? ''),
    canon: String(chapter.manuscript.metadata.canon_status ?? 'canonical'),
    body: chapter.manuscript.body.replace(/\r\n?/g, '\n'),
    context: Array.isArray(context) ? context.join('\n') : '',
  };
}

function selectManuscriptPassage(input: HTMLTextAreaElement, [start, end]: [number, number]) {
  input.focus({ preventScroll: true });
  input.setSelectionRange(start, end);
  input.scrollIntoView({ block: 'center' });
  if (input.scrollHeight <= input.clientHeight) return;

  // Measure the wrapped selection using the textarea's usable width and text styles.
  const style = getComputedStyle(input);
  const mirror = document.createElement('div');
  Object.assign(mirror.style, {
    position: 'fixed', inset: '0 auto auto 0', visibility: 'hidden',
    width: `${input.clientWidth}px`, padding: style.padding, boxSizing: 'border-box',
    font: style.font, lineHeight: style.lineHeight, letterSpacing: style.letterSpacing, wordSpacing: style.wordSpacing,
    direction: style.direction, textIndent: style.textIndent, tabSize: style.tabSize,
    whiteSpace: style.whiteSpace, overflowWrap: style.overflowWrap, wordBreak: style.wordBreak,
  });
  const text = document.createTextNode(input.value);
  mirror.append(text);
  document.body.append(mirror);
  const range = document.createRange();
  range.setStart(text, start);
  range.setEnd(text, end);
  input.scrollTop = range.getBoundingClientRect().top - mirror.getBoundingClientRect().top - input.clientHeight / 3;
  mirror.remove();
}

function legacyOutlineInstruction(outline: Document | null | undefined) {
  if (!outline) return '';
  const { scene_outcome: outcome, fixed_facts: facts } = outline.metadata;
  const parts = [outline.body.trim() ? outline.body : ''];
  if (typeof outcome === 'string' && outcome.trim()) parts.push('Scene outcome: ' + outcome);
  if (Array.isArray(facts)) {
    const lines = facts.filter((fact): fact is string => typeof fact === 'string' && !!fact.trim());
    if (lines.length) parts.push('Fixed facts:\n' + lines.map(fact => '- ' + fact).join('\n'));
  }
  return parts.filter(Boolean).join('\n\n');
}

function draftingUpdateKey(projectId: string) {
  return 'novela:drafting-update:' + projectId;
}

function DraftStatus({ result }: { result: Result }) {
  const elapsed = result.finished_at
    ? Math.round((Date.parse(result.finished_at) - Date.parse(result.started_at)) / 1000)
    : null;
  return (
    <>
      <p className="run-status">
        {result.rejected_at ? 'Rejected' : result.accepted_at ? 'Accepted' : result.status}{elapsed === null ? '' : ' · ' + elapsed + ' s'}
        {result.finish_reason ? ' · ' + result.finish_reason : ''}
      </p>
      {result.error && <p className="notice">{result.error.message}</p>}
      {!!result.candidate_warnings?.length && (
        <ul className="warnings">{result.candidate_warnings.map(warning => <li key={warning}>{warning}</li>)}</ul>
      )}
      <details className="run-details">
        <summary>Run details</summary>
        <dl>
          <dt>Requested model</dt><dd>{result.requested_model}</dd>
          <dt>Returned model</dt><dd>{result.resolved_model ?? 'Unknown'}</dd>
          <dt>Estimated cost</dt><dd>{result.estimated_cost_usd == null ? 'Unknown' : 'USD ' + result.estimated_cost_usd.toFixed(8)}</dd>
          {Object.entries(result.usage ?? {}).map(([name, count]) => count !== null && (
            <div key={name}><dt>{name.replaceAll('_', ' ')}</dt><dd>{count.toLocaleString()}</dd></div>
          ))}
          {!result.usage && <><dt>Usage</dt><dd>Unknown</dd></>}
        </dl>
      </details>
    </>
  );
}

function RequestPreview({ preview, bibleEntries }: { preview: Preview; bibleEntries: BibleSummary[] }) {
  const { budget } = preview;
  return (
    <div className="preview">
      <h3>Request preview</h3>
      {preview.destination && <p><strong>Writing destination</strong> · {
        destinationLabel(preview.destination.position, preview.destination.title)
      }{preview.destination.new && <small> · Created on approval</small>}</p>}
      <dl className="budget">
        <div><dt>Input estimate</dt><dd>{budget.estimated_input_tokens.toLocaleString()}</dd></div>
        {budget.reserved_completion_tokens !== null &&
          <div><dt>Reserved output</dt><dd>{budget.reserved_completion_tokens.toLocaleString()}</dd></div>}
        <div><dt>Safety margin</dt><dd>{budget.safety_margin.toLocaleString()}</dd></div>
        <div><dt>{budget.reserved_completion_tokens === null ? 'Input with margin' : 'Total estimate'}</dt>
          <dd>{budget.estimated_total_tokens.toLocaleString()}</dd></div>
        <div><dt>Model capacity</dt><dd>{budget.context_capacity?.toLocaleString() ?? 'Unknown'}</dd></div>
      </dl>
      {budget.reserved_completion_tokens === null && <p>{completionBudgetLabel(null)}</p>}
      <p className="hint">{previewCostLabel(budget.reserved_completion_tokens, budget.estimated_cost_usd, budget.max_cost_usd)}</p>
      <details open>
        <summary>Ordered context sources</summary>
        <ol className="sources">
          {preview.manifest.map((source, index) => {
            const title = source.title ?? bibleEntries.find(item => item.path === source.path)?.title;
            return (
              <li key={source.path + ':' + index}>
                {title ? <><span>{title}</span><small>{source.path}</small></> : <span>{source.path}</span>}
                <small>{source.comparison === true ? 'Identity and comparison text · '
                  : source.comparison === false ? 'Identity only · ' : source.eligible ? 'Eligible · ' : ''}
                ≈ {source.estimated_tokens.toLocaleString()} tokens</small>
              </li>
            );
          })}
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

const librarySections = [
  ['bible', 'Story Bible'], ['directives', 'Directives'], ['memory', 'Memory'], ['chapters', 'Chapter files'],
];

function FileGroups({ entries, render }: { entries: LibraryEntry[]; render: (entry: LibraryEntry) => React.ReactNode }) {
  return librarySections.map(([key, title]) => {
    const files = entries.filter(entry => entry.path.startsWith(key + '/'));
    return files.length > 0 && (
      <details key={key} className="file-group">
        <summary>{title} ({files.length})</summary>
        <ul>{files.map(entry => <li key={entry.path}>{render(entry)}</li>)}</ul>
      </details>
    );
  });
}

export default function App() {
  const [workspaces, setWorkspaces] = useState<WorkspaceList['workspaces']>([]);
  const [completionSettings, setCompletionSettings] = useState<CompletionSettings>({
    completion_limits_enabled: false, default_completion_tokens: 2048,
  });
  const { completion_limits_enabled: limitsEnabled, default_completion_tokens: defaultCeiling } = completionSettings;
  const completionSettingsKey = String(limitsEnabled) + ':' + defaultCeiling;
  const [canCreate, setCanCreate] = useState(false);
  const [workspaceTitle, setWorkspaceTitle] = useState('');
  const [workspaceError, setWorkspaceError] = useState('');
  const [workspaceNotice, setWorkspaceNotice] = useState('');
  const [dialog, setDialog] = useState<'pick' | 'create' | 'settings' | 'manage' | null>(null);
  const [createFromManagement, setCreateFromManagement] = useState(false);
  const [management, setManagement] = useState<Management | null>(null);
  const [showTrash, setShowTrash] = useState(false);
  const [trashTarget, setTrashTarget] = useState<TrashableWorkspace | null>(null);
  const [workspaceChoice, setWorkspaceChoice] = useState('');
  const [workspaceListReady, setWorkspaceListReady] = useState(false);
  const [addPosition, setAddPosition] = useState<number | null>(null);
  const [removalTarget, setRemovalTarget] = useState<RemovalTarget | null>(null);
  const [showImport, setShowImport] = useState(false);
  const [showBibleImport, setShowBibleImport] = useState(false);
  const [profileChoices, setProfileChoices] = useState<Record<string, ProfileChoice>>({});
  const [showAuthorPreferences, setShowAuthorPreferences] = useState(false);
  const [project, setProject] = useState<Project | null>(null);
  const workspaceScope = useRef<string | null>(null);
  const [chapterId, setChapterId] = useState('');
  const [chapter, setChapter] = useState<Chapter | null>(null);
  const [showOutlineInstruction, setShowOutlineInstruction] = useState(false);
  const [showDraftingUpdate, setShowDraftingUpdate] = useState(false);
  const [files, setFiles] = useState<LibraryEntry[]>([]);
  const [previousSummary, setPreviousSummary] = useState<PreviousSummary | null>(null);
  const [contextChoices, setContextChoices] = useState<Record<string, boolean>>({});
  const [suggestions, setSuggestions] = useState<ContextSuggestion[]>([]);
  const [suggestionIssue, setSuggestionIssue] = useState('');
  const [file, setFile] = useState<LibraryDocument | null>(null);
  const [bibleEntry, setBibleEntry] = useState<BibleEntry | null>(null);
  const [bibleSeed, setBibleSeed] = useState<BibleSeed>();
  const [record, setRecord] = useState<ChapterRecord | null>(null);
  const [excludedLore, setExcludedLore] = useState<Record<string, number[]>>({});
  const [reviewMode, setReviewMode] = useState(false);
  const [reviewEditing, setReviewEditing] = useState(false);
  const reviewOrigin = useRef<{ position: number; focus: HTMLElement | null } | null>(null);
  const chapterToolbarActions = useRef<HTMLDivElement>(null);
  const [reviewSource, setReviewSource] = useState<string | null>(null);
  const [manualFinding, setManualFinding] = useState<ManualFinding | null>(null);
  const [continuityChoices, setContinuityChoices] = useState<ContinuityChoice[]>([]);
  const [continuityProposal, setContinuityProposal] = useState<ContinuityProposal | null>(null);
  const [proposeContinuity, setProposeContinuity] = useState(false);
  const [recordEdit, setRecordEdit] = useState<string | null>(null);
  const [recordPreview, setRecordPreview] = useState<Preview | null>(null);
  const [recordActivity, setRecordActivity] = useState<ChapterRecordActivity | null>(null);
  const [editingBible, setEditingBible] = useState(false);
  const [editingProfile, setEditingProfile] = useState(false);
  const [bibleSearch, setBibleSearch] = useState('');
  const [contextSearch, setContextSearch] = useState('');
  const [duplicates, setDuplicates] = useState<BibleSummary[]>([]);
  const [fileEdit, setFileEdit] = useState<string | null>(null);
  const [editor, setEditor] = useState<ManuscriptEditor | null>(null);
  const [view, setView] = useState<DocumentView>('Manuscript');
  const [options, setOptions] = useState(defaultOptions);
  const [chosenAction, setChosenAction] = useState<WritingAction | null>(null);
  const [insertPosition, setInsertPosition] = useState<number | null>(null);
  const [plannedContext, setPlannedContext] = useState<{ query: string; listing?: ContextListing; issue?: string }>();
  const [planRefresh, setPlanRefresh] = useState(0);
  const [plannedChoices, setPlannedChoices] = useState<Record<string, boolean>>({});
  const [plannedProfiles, setPlannedProfiles] = useState<Record<string, ProfileChoice>>({});
  const [plannedContinuity, setPlannedContinuity] = useState<ContinuityChoice[]>([]);
  const [continuityPickerOpen, setContinuityPickerOpen] = useState(false);
  const [outputLimitOverride, setOutputLimitOverride] = useState(() => {
    try { return localStorage.getItem('novela.draft.completionCeiling') ?? ''; } catch { return ''; }
  });
  const [provider, setProvider] = useState<{ name: string; base_url: string } | null>(null);
  const [models, setModels] = useState<Model[] | null>(null);
  const [catalogLoading, setCatalogLoading] = useState(false);
  const [catalogError, setCatalogError] = useState('');
  const catalogRequest = useRef(0);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [runs, setRuns] = useState<Result[]>([]);
  const [selection, setSelection] = useState<[number, number] | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [accepted, setAccepted] = useState(false);
  const stream = useRef<AbortController | null>(null);
  const streamRunId = useRef<string | null>(null);
  const stopping = useRef(false);
  const activeAction = useRef(false);
  const manuscriptInput = useRef<HTMLTextAreaElement>(null);
  const pendingManuscriptSelection = useRef<[number, number] | null>(null);

  useEffect(() => {
    const input = manuscriptInput.current;
    const range = pendingManuscriptSelection.current;
    if (busy || !input || !range) return;
    pendingManuscriptSelection.current = null;
    selectManuscriptPassage(input, range);
  }, [busy, editor, reviewEditing, view]);

  useLayoutEffect(() => {
    if (reviewMode || !reviewOrigin.current) return;
    const { position, focus } = reviewOrigin.current;
    reviewOrigin.current = null;
    window.scrollTo(0, position);
    const returnTarget = focus?.isConnected ? focus
      : chapterToolbarActions.current?.querySelector<HTMLButtonElement>('.chapter-actions-toggle');
    returnTarget?.focus({ preventScroll: true });
  }, [reviewMode]);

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

  async function copyAll(body: string, label: 'Manuscript' | 'Candidate') {
    try {
      await navigator.clipboard.writeText(body);
      setError('');
      setNotice(label + ' copied.');
    } catch {
      setNotice('');
      setError('Could not copy the text. Check your browser’s clipboard permissions.');
    }
  }

  function resetChapter() {
    pendingManuscriptSelection.current = null;
    setManualFinding(null);
    setReviewMode(false);
    setReviewEditing(false);
    reviewOrigin.current = null;
    setChapter(null);
    setShowOutlineInstruction(false);
    setFiles([]);
    setPreviousSummary(null);
    setContextChoices({});
    setProfileChoices({});
    setSuggestions([]);
    setSuggestionIssue('');
    setBibleEntry(null);
    setBibleSeed(undefined);
    setRecord(null);
    setExcludedLore({});
    setRecordEdit(null);
    setRecordPreview(null);
    setEditingBible(false);
    setEditingProfile(false);
    setShowBibleImport(false);
    setContextSearch('');
    setDuplicates([]);
    setRuns([]);
    setSelection(null);
    setFile(null);
    setFileEdit(null);
    setEditor(null);
    setView('Manuscript');
    setPreview(null);
    setDraft(null);
    setAccepted(false);
    setContinuityChoices([]);
    setContinuityProposal(null);
    setChosenAction(null);
    setInsertPosition(null);
    setPlannedContext(undefined);
    setPlannedChoices({});
    setPlannedProfiles({});
    setPlannedContinuity([]);
    setContinuityPickerOpen(false);
  }

  function clearWorkspace() {
    workspaceScope.current = null;
    setProject(null);
    setChapterId('');
    resetChapter();
    clearModelCatalog();
    setAddPosition(null);
    setRemovalTarget(null);
    setShowImport(false);
    setShowAuthorPreferences(false);
    setShowDraftingUpdate(false);
    setBibleSearch('');
    setProposeContinuity(false);
    setReviewSource(null);
    setRecordActivity(null);
    setOptions(previous => ({ ...previous, instruction: '', model_profile: '' }));
  }

  async function loadFiles(id: string, workspaceId: string) {
    const listing = await api<ContextListing>(
      '/documents?chapter_id=' + encodeURIComponent(id), undefined, workspaceId);
    if (workspaceScope.current === workspaceId) {
      setFiles(listing.documents);
      setPreviousSummary(listing.previous_summary);
      setPlanRefresh(current => current + 1);
    }
  }

  async function loadRuns(id: string, workspaceId: string) {
    const listing = await api<{ runs: Result[] }>('/generations?chapter_id=' + encodeURIComponent(id), undefined, workspaceId);
    if (workspaceScope.current === workspaceId) setRuns(listing.runs);
  }

  async function loadChapter(id: string, workspaceId: string) {
    resetChapter();
    setChapterId(id);
    const [loaded] = await Promise.all([
      api<Chapter>('/chapters/' + encodeURIComponent(id), undefined, workspaceId),
      loadFiles(id, workspaceId),
      loadRuns(id, workspaceId),
    ]);
    setChapter(loaded);
  }

  async function loadProject(expectedId: string, preferredId?: string) {
    workspaceScope.current = expectedId;
    setProject(null);
    setChapterId('');
    resetChapter();
    const next = await api<Project>('/project', undefined, expectedId);
    if (next.workspace_id !== expectedId) throw new Error('The active workspace changed. Reload the workspace list.');
    if (project?.workspace_id !== next.workspace_id) {
      setAddPosition(null);
      setBibleSearch('');
      clearModelCatalog();
      setOptions(previous => ({
        ...previous, instruction: '',
      }));
      setShowDraftingUpdate(next.draft_mode === 'structured');
      try {
        if (localStorage.getItem(draftingUpdateKey(next.id))) setShowDraftingUpdate(false);
      } catch {
        // The explanation still works when browser storage is unavailable.
      }
    }
    setProject(next);
    if (next.chapters[0]) await loadChapter(preferredId ?? next.chapters[0].id, expectedId);
  }

  function updateWorkspaceList(listing: WorkspaceList) {
    setWorkspaces(listing.workspaces);
    setCompletionSettings({
      completion_limits_enabled: listing.completion_limits_enabled,
      default_completion_tokens: listing.default_completion_tokens,
    });
    setCanCreate(listing.can_create);
    setWorkspaceListReady(true);
    setWorkspaceChoice(preferred => listing.workspaces.some(item => item.id === preferred) ? preferred : '');
  }

  function showWorkspaceDialog(next: typeof dialog) {
    setWorkspaceError('');
    setWorkspaceNotice('');
    setDialog(next);
  }

  function showCreateWorkspace(fromManagement = false) {
    setCreateFromManagement(fromManagement);
    showWorkspaceDialog('create');
  }

  function closeCreateWorkspace() {
    showWorkspaceDialog(createFromManagement ? 'manage' : project ? null : 'pick');
  }

  async function refreshWorkspaceManagement() {
    setManagement(await api<Management>('/workspaces/manage'));
  }

  function showWorkspaceManagement(recentlyDeleted = false) {
    setManagement(null);
    setShowTrash(recentlyDeleted);
    showWorkspaceDialog('manage');
    void perform('Loading workspaces…', async () => {
      try {
        await refreshWorkspaceManagement();
      } catch (failure) {
        setWorkspaceError(errorMessage(failure));
      }
    });
  }

  function moveWorkspaceToTrash(target: TrashableWorkspace, confirmation: string) {
    if (confirmation !== target.name || (target.id === project?.workspace_id && workspaceEditing)) return;
    void perform('Moving workspace to Trash…', async () => {
      setWorkspaceError('');
      setWorkspaceNotice('');
      try {
        const listing = await api<WorkspaceList>('/workspaces/trash', {
          workspace_id: target.id, confirmation, project_sha256: target.project_sha256,
        });
        updateWorkspaceList(listing);
        setTrashTarget(null);
        setWorkspaceNotice(target.name + ' moved to Trash.');
        if (target.id === project?.workspace_id) {
          clearWorkspace();
          setDialog('pick');
        } else {
          setShowTrash(true);
          await refreshWorkspaceManagement();
        }
      } catch (failure) {
        setWorkspaceError(errorMessage(failure));
      }
    });
  }

  function restoreWorkspace(id: string) {
    void perform('Restoring workspace…', async () => {
      setWorkspaceError('');
      setWorkspaceNotice('');
      try {
        updateWorkspaceList(await api<WorkspaceList>('/workspaces/restore', { workspace_id: id }));
        setWorkspaceNotice('Workspace restored.');
        await refreshWorkspaceManagement();
      } catch (failure) {
        setWorkspaceError(errorMessage(failure));
      }
    });
  }

  function loadWorkspaces() {
    void perform('Loading workspaces…', async () => {
      const [listing, configuredProvider] = await Promise.all([
        api<WorkspaceList>('/workspaces'),
        api<{ name: string; base_url: string }>('/providers'),
      ]);
      setProvider(configuredProvider);
      updateWorkspaceList(listing);
      const id = listing.active_workspace_id ?? listing.last_workspace_id;
      if (id) {
        try {
          if (!listing.active_workspace_id) await api('/workspaces', { workspace_id: id });
          await loadProject(id);
          setDialog(null);
          return;
        } catch (failure) {
          setWorkspaceError('Could not reopen the last workspace. ' + errorMessage(failure));
        }
      } else {
        setWorkspaceError('');
      }
      clearWorkspace();
      setDialog('pick');
    });
  }

  useEffect(loadWorkspaces, []);

  function openWorkspace(id: string) {
    void perform('Opening workspace…', async () => {
      setWorkspaceError('');
      try {
        await api('/workspaces', { workspace_id: id });
        await loadProject(id);
        setDialog(null);
        void refreshModels(id);
      } catch (failure) {
        if (dialog === 'pick') {
          setProject(null);
          setWorkspaceError(errorMessage(failure));
        } else if (dialog === 'manage') {
          setWorkspaceError(errorMessage(failure));
        } else {
          throw failure;
        }
      }
    });
  }

  function createWorkspace() {
    const title = workspaceTitle.trim();
    if (!title) return;
    void perform('Creating workspace…', async () => {
      setWorkspaceError('');
      try {
        const created = await api<{ workspace_id: string }>('/workspaces/create', { title });
        setWorkspaceTitle('');
        updateWorkspaceList(await api<WorkspaceList>('/workspaces'));
        await loadProject(created.workspace_id);
        setDialog(null);
        void refreshModels(created.workspace_id);
      } catch (failure) {
        setWorkspaceError(errorMessage(failure));
      }
    });
  }

  function saveSettings(theme: Theme, values?: SettingsUpdate) {
    if (!values) {
      saveTheme(theme);
      setDialog(project ? null : 'pick');
      setNotice('Settings saved.');
      return;
    }
    void perform('Saving settings…', async () => {
      setWorkspaceError('');
      try {
        const listing = await put<WorkspaceList>('/settings', values);
        saveTheme(theme);
        updateWorkspaceList(listing);
        if (values.venice_api_key !== undefined) {
          clearModelCatalog();
        }
        if (values.venice_api_key !== undefined || listing.completion_limits_enabled !== limitsEnabled ||
            listing.default_completion_tokens !== defaultCeiling) {
          setPreview(null);
          setRecordPreview(null);
        }
        if (project && listing.active_workspace_id === project.workspace_id) {
          setDialog(null);
          setNotice('Settings saved.');
        } else {
          clearWorkspace();
          setDialog('pick');
        }
      } catch (failure) {
        setWorkspaceError(errorMessage(failure));
      }
    });
  }

  function insertChapter(title: string, notes: string) {
    if (!project || addPosition === null) return;
    void perform('Inserting chapter…', async () => {
      const created = await api<{ chapter_id: string }>('/chapters', {
        title,
        opening_notes: notes,
        position: addPosition,
        project_sha256: project.sha256,
      }, project.workspace_id);
      setAddPosition(null);
      await loadProject(project.workspace_id, created.chapter_id);
    });
  }

  function loadImportedChapters(ids: string[]) {
    if (!project) return;
    setShowImport(false);
    void perform('Opening imported chapters…', async () => {
      await loadProject(project.workspace_id, ids[0]);
      setNotice(ids.length === 1 ? 'Imported one chapter.' : 'Imported ' + ids.length + ' chapters.');
    });
  }

  function saveAuthorPreferences(preference: ParagraphRhythm) {
    if (!project) return;
    void perform('Saving author preferences…', async () => {
      await put('/project/paragraph-rhythm', { preference, project_sha256: project.sha256 }, project.workspace_id);
      setProject(await api<Project>('/project', undefined, project.workspace_id));
      setPreview(null);
      setRecordPreview(null);
      setShowAuthorPreferences(false);
      setNotice('Author preferences saved.');
    });
  }

  function moveChapter(id: string, destination: number) {
    if (!project) return;
    const order = project.chapters.map(item => item.id);
    const index = order.indexOf(id);
    if (index < 0 || index === destination || destination < 0 || destination >= order.length) return;
    order.splice(index, 1);
    order.splice(destination, 0, id);
    void perform('Moving chapter…', async () => {
      await put('/project/order', { order, project_sha256: project.sha256 }, project.workspace_id);
      setPreview(null);
      setRecordPreview(null);
      const [nextProject] = await Promise.all([
        api<Project>('/project', undefined, project.workspace_id),
        loadFiles(chapterId, project.workspace_id),
      ]);
      setProject(nextProject);
    });
  }

  function setDirective(path: string, checked: boolean) {
    if (!project) return;
    const paths = checked ? [...project.shared_directives, path] : project.shared_directives.filter(item => item !== path);
    void perform('Saving shared directives…', async () => {
      await put('/project/directives', { paths, project_sha256: project.sha256 }, project.workspace_id);
      setProject(await api<Project>('/project', undefined, project.workspace_id));
      setPreview(null);
      setDraft(null);
    });
  }

  function changeOption<K extends keyof typeof defaultOptions>(key: K, value: (typeof defaultOptions)[K]) {
    setOptions(previous => ({ ...previous, [key]: value }));
    setPreview(null);
    if (key === 'model') setRecordPreview(null);
    setNotice('');
    setError('');
  }

  async function refreshModels(workspaceId: string) {
    const request = ++catalogRequest.current;
    setCatalogLoading(true);
    setCatalogError('');
    setPreview(null);
    setRecordPreview(null);
    try {
      const response = await api<{ models: Model[] }>('/models/refresh', {}, workspaceId);
      if (request === catalogRequest.current) setModels(response.models);
    } catch (failure) {
      if (request === catalogRequest.current) setCatalogError(errorMessage(failure));
    } finally {
      if (request === catalogRequest.current) setCatalogLoading(false);
    }
  }

  function clearModelCatalog() {
    catalogRequest.current += 1;
    setModels(null);
    setCatalogError('');
    setCatalogLoading(false);
  }

  const workspaceId = project?.workspace_id;

  const model = models?.find(item => item.id === options.model.trim());
  const locked = String(chapter?.manuscript.metadata.status ?? '').trim().toLowerCase() === 'locked';
  const hasManuscript = !!chapter?.manuscript.body.trim();
  const actions: WritingAction[] = locked ? ['draft_new'] : hasManuscript
    ? ['draft_new', 'continue', 'revise', 'redraft'] : ['draft_new', 'draft_empty'];
  const writingAction = chosenAction && actions.includes(chosenAction) ? chosenAction : actions.includes('draft_empty')
    ? 'draft_empty' : 'draft_new';
  const newDestination = writingAction === 'draft_new';
  const chapterCount = project?.chapters.length ?? 0;
  const plannedPosition = Math.min(insertPosition ?? chapterCount, chapterCount);
  const plannedQuery = newDestination && project && chapterId
    ? new URLSearchParams({ new_chapter_position: String(plannedPosition), project_sha256: project.sha256 }).toString() : '';
  const activePlan = plannedContext?.query === plannedQuery ? plannedContext : undefined;
  const planning = !!plannedQuery && !activePlan;
  const writingFiles = newDestination ? activePlan?.listing?.documents ?? [] : files;
  const writingPrevious = newDestination ? activePlan?.listing?.previous_summary ?? null : previousSummary;
  const writingProfiles = newDestination ? plannedProfiles : profileChoices;
  const writingContinuity = newDestination ? plannedContinuity : continuityChoices;

  useEffect(() => {
    if (!workspaceId || !plannedQuery) return;
    let current = true;
    setPlannedContext(undefined);
    void api<ContextListing>('/documents?chapter_id=' + encodeURIComponent(chapterId) + '&' + plannedQuery,
      undefined, workspaceId).then(listing => { if (current) setPlannedContext({ query: plannedQuery, listing }); })
      .catch(failure => { if (current) setPlannedContext({ query: plannedQuery, issue: errorMessage(failure) }); });
    return () => { current = false; };
  }, [chapterId, plannedQuery, planRefresh, workspaceId]);
  const wordCount = draft?.result?.word_count ?? draft?.text.match(/\S+/gu)?.length ?? 0;
  const editorBase = editor && chapter ? editorValues(chapter) : null;
  const hasEdits = !!editor && !!editorBase && (editor.body !== editorBase.body || editor.context !== editorBase.context
    || editor.title !== editorBase.title || editor.canon !== editorBase.canon);

  useEffect(() => {
    if (!hasEdits && fileEdit === null && !editingBible && !editingProfile && recordEdit === null && !continuityProposal) return;
    function warnBeforeLeaving(event: BeforeUnloadEvent) {
      event.preventDefault();
      event.returnValue = '';
    }
    window.addEventListener('beforeunload', warnBeforeLeaving);
    return () => window.removeEventListener('beforeunload', warnBeforeLeaving);
  }, [hasEdits, fileEdit, editingBible, editingProfile, recordEdit, continuityProposal]);

  function openBible(entry: BibleSummary) {
    if (!project) return;
    if (!entry.structured) {
      openFile(entry.path);
      return;
    }
    void perform('Opening Story Bible entry…', async () => {
      setBibleEntry(await api<BibleEntry>(documentRoute(entry.path, 'bible'), undefined, project.workspace_id));
      if (reviewMode) closeReview(false);
      setFile(null);
    });
  }

  function startBibleEntry(seed?: BibleSeed) {
    if (reviewMode) closeReview(false);
    setBibleSeed(seed);
    setRecordPreview(null);
    setError('');
    setFile(null);
    setBibleEntry(null);
    setDuplicates([]);
    setEditingBible(true);
  }

  function createBibleEntry(data: NewBibleEntry) {
    if (!project) return;
    void perform('Creating Story Bible entry…', async () => {
      const result = await api<CreateBibleResult>('/bible', data, project.workspace_id);
      if ('matches' in result) {
        setDuplicates(result.matches);
        return;
      }
      setBibleEntry(result.entry);
      setBibleSeed(undefined);
      setEditingBible(false);
      setDuplicates([]);
      setBibleSearch('');
      setPreview(null);
      await loadFiles(chapterId, project.workspace_id);
      setNotice('Draft entry created.');
    });
  }

  function saveBibleEntry(changes: BibleChanges) {
    if (!project || !bibleEntry) return;
    if (Object.keys(changes).length === 0) {
      setEditingBible(false);
      return;
    }
    void perform('Saving Story Bible entry…', async () => {
      const updated = await put<BibleEntry>(documentRoute(bibleEntry.path, 'bible'),
        { ...changes, sha256: bibleEntry.sha256 }, project.workspace_id);
      setBibleEntry(updated);
      setEditingBible(false);
      setPreview(null);
      await loadFiles(chapterId, project.workspace_id);
      setNotice('Story Bible entry saved.');
    });
  }

  function openFile(path: string) {
    if (!project) return;
    void perform('Opening document…', async () => {
      setFile(await api<LibraryDocument>(documentRoute(path), undefined, project.workspace_id));
      if (reviewMode) closeReview(false);
      setBibleEntry(null);
    });
  }

  function saveFile() {
    if (!file || fileEdit === null || !project) return;
    const markdown = file.markdown.includes('\r\n') && !file.markdown.replaceAll('\r\n', '').includes('\n')
      ? fileEdit.replaceAll('\n', '\r\n') : fileEdit;
    void perform('Saving document…', async () => {
      setFile(await put<LibraryDocument>(documentRoute(file.path), { markdown, sha256: file.sha256 }, project.workspace_id));
      setFileEdit(null);
      setPreview(null);
      const [updated] = await Promise.all([
        api<Chapter>('/chapters/' + encodeURIComponent(chapterId), undefined, project.workspace_id),
        loadFiles(chapterId, project.workspace_id),
      ]);
      setChapter(updated);
      setNotice('Document saved.');
    });
  }

  function confirmChapterRemoval(item: ChapterSummary) {
    if (!project || removalDisabled || chapterRemovalIssue(item, project.chapters.length)) return;
    setError('');
    if (item.id === chapterId && chapter) {
      setRemovalTarget({ kind: 'chapter', id: item.id, title: chapterTitle, sha256: chapter.manuscript.sha256 });
      return;
    }
    void perform('Loading chapter…', async () => {
      const { manuscript } = await api<Chapter>('/chapters/' + encodeURIComponent(item.id), undefined, project.workspace_id);
      setRemovalTarget({ kind: 'chapter', id: item.id, title: String(manuscript.metadata.title), sha256: manuscript.sha256 });
    });
  }

  function confirmBibleRemoval(entry: BibleSummary) {
    if (!project || removalDisabled) return;
    setError('');
    const open = bibleEntry?.path === entry.path ? bibleEntry : file?.path === entry.path ? file : null;
    if (open) {
      setRemovalTarget({ kind: 'entry', path: entry.path, title: entry.title, sha256: open.sha256 });
      return;
    }
    void perform('Loading Story Bible entry…', async () => {
      const current = entry.structured
        ? await api<BibleEntry>(documentRoute(entry.path, 'bible'), undefined, project.workspace_id)
        : await api<LibraryDocument>(documentRoute(entry.path), undefined, project.workspace_id);
      setRemovalTarget({ kind: 'entry', path: entry.path, title: 'title' in current ? current.title : entry.title,
        sha256: current.sha256 });
    });
  }

  function closeRemoval() {
    setRemovalTarget(null);
    setError('');
  }

  function clearRemovedReferences(removed: (path: string) => boolean) {
    function remaining<T>(choices: Record<string, T>): Record<string, T> {
      return Object.fromEntries(Object.entries(choices).filter(([path]) => !removed(path)));
    }
    setContextChoices(remaining);
    setPlannedChoices(remaining);
    setProfileChoices(remaining);
    setPlannedProfiles(remaining);
    setPreview(null);
    setRecordPreview(null);
  }

  function removeSelectedItem() {
    if (!project || !removalTarget || removalDisabled) return;
    const target = removalTarget;
    const scope = project.workspace_id;
    if (target.kind === 'chapter') {
      void perform('Removing chapter…', async () => {
        const next = await api<{ chapter_id: string }>('/chapters/' + encodeURIComponent(target.id) + '/remove', {
          project_sha256: project.sha256,
          manuscript_sha256: target.sha256,
        }, scope);
        setRemovalTarget(null);
        setNotice('Chapter removed. Its files are still in chapters/' + target.id + '/.');
        if (target.id === chapterId) {
          setOptions(previous => ({ ...previous, instruction: '' }));
          await loadProject(scope, next.chapter_id);
        } else {
          clearRemovedReferences(path => path.startsWith('chapters/' + target.id + '/'));
          const [updated] = await Promise.all([api<Project>('/project', undefined, scope), loadFiles(chapterId, scope)]);
          setProject(updated);
        }
      });
    } else {
      void perform('Moving Story Bible entry to Trash…', async () => {
        const result = await api<{ archive_path: string }>('/bible/remove', {
          path: target.path, sha256: target.sha256, project_sha256: project.sha256,
        }, scope);
        setRemovalTarget(null);
        if (bibleEntry?.path === target.path) setBibleEntry(null);
        if (file?.path === target.path) setFile(null);
        setFiles(current => current.filter(entry => entry.path !== target.path));
        clearRemovedReferences(path => path === target.path);
        setNotice('Story Bible entry moved to ' + result.archive_path + '.');
        if (view === 'Record') {
          const [updated] = await Promise.all([api<ChapterRecord>(recordRoute, undefined, scope), loadFiles(chapterId, scope)]);
          setRecord(updated);
        } else {
          await loadFiles(chapterId, scope);
        }
      });
    }
  }

  function toggleLock() {
    if (!chapter || !project) return;
    void perform(locked ? 'Unlocking chapter…' : 'Locking chapter…', async () => {
      setChapter(await saveChapter(chapterId, { sha256: chapter.manuscript.sha256, status: locked ? 'draft' : 'locked' }, project.workspace_id));
      setProject(await api<Project>('/project', undefined, project.workspace_id));
      setPreview(null);
      setDraft(null);
    });
  }

  function startChapterEdit(surface: ManuscriptEditor['surface'], offset = 0) {
    if (!chapter || locked || busy) return;
    if (surface === 'manuscript') {
      setContextSearch('');
      pendingManuscriptSelection.current = [offset, offset];
    }
    setEditor(current => current ? { ...current, surface } : editorValues(chapter, surface));
    setPreview(null);
    setNotice('');
    setError('');
  }

  function cancelChapterEdit() {
    setEditor(null);
    setError('');
    if (reviewEditing) setReviewEditing(false);
  }

  function submitEdit(afterSave?: 'review') {
    if (!chapter || !project || !editor || !editorBase || !hasEdits) return;
    const edit: ChapterEdit = { sha256: chapter.manuscript.sha256 };
    if (editor.title !== editorBase.title) edit.title = editor.title;
    if (editor.canon !== editorBase.canon) edit.canon_status = editor.canon;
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
      if (reviewEditing && manualFinding && edit.body !== undefined) setManualFinding({ ...manualFinding, saved: true });
      setProject(await api<Project>('/project', undefined, project.workspace_id));
      setEditor(null);
      if (edit.context !== undefined) setContextChoices({});
      setSelection(null);
      setPreview(null);
      setDraft(null);
      setAccepted(false);
      if (reviewEditing) {
        if (reviewSource) setView('Manuscript');
        setReviewSource(null);
        setReviewEditing(false);
        setNotice('Chapter saved.');
      } else {
        if (afterSave === 'review') openReview(null);
        setNotice('Chapter saved. Preview a new request to review the saved context.');
      }
    });
  }

  function setPreviousSummaryPreference(enabled: boolean) {
    if (!project) return;
    void perform('Saving context preference…', async () => {
      await put('/project/previous-summary', { enabled, project_sha256: project.sha256 }, project.workspace_id);
      setProject(await api<Project>('/project', undefined, project.workspace_id));
      if (enabled && writingPrevious && !writingPrevious.issue) {
        const setChoices = newDestination ? setPlannedChoices : setContextChoices;
        setChoices(current => {
          const next = { ...current };
          delete next[writingPrevious.path];
          return next;
        });
      }
      setPreview(null);
      setRecordPreview(null);
    });
  }

  function toggleRequestContext(path: string, included: boolean) {
    const setChoices = newDestination ? setPlannedChoices : setContextChoices;
    const setProfiles = newDestination ? setPlannedProfiles : setProfileChoices;
    setChoices(current => ({ ...current, [path]: included }));
    if (!included) setProfiles(current => {
      const next = { ...current };
      delete next[path];
      return next;
    });
    setPreview(null);
    setError('');
  }

  function refreshContext() {
    if (!project) return;
    void perform('Refreshing chapter context…', async () => {
      setPreview(null);
      setRecordPreview(null);
      const [current, currentProject] = await Promise.all([
        api<Chapter>('/chapters/' + encodeURIComponent(chapterId), undefined, project.workspace_id),
        api<Project>('/project', undefined, project.workspace_id),
        loadFiles(chapterId, project.workspace_id),
      ]);
      setChapter(current);
      setProject(currentProject);
    });
  }

  function dismissContextReview() {
    if (!project) return;
    void perform('Saving context review…', async () => {
      await put('/project/context-review', { chapter_id: chapterId, project_sha256: project.sha256 }, project.workspace_id);
      setProject(await api<Project>('/project', undefined, project.workspace_id));
      setPreview(null);
      setRecordPreview(null);
    });
  }

  function openPreviousRecord(id: string) {
    if (!project) return;
    void perform('Opening previous chapter record…', async () => {
      await loadChapter(id, project.workspace_id);
      setRecord(await api<ChapterRecord>('/chapters/' + encodeURIComponent(id) + '/record', undefined, project.workspace_id));
      setView('Record');
    });
  }

  function prepare() {
    if (!project || !chapter || (newDestination && !activePlan?.listing)) return;
    void perform('Preparing preview…', async () => {
      setPreview(null);
      setRecordPreview(null);
      setPreview(await api<Preview>('/context/preview', {
        ...options,
        draft_mode: 'quick',
        operation: writingAction === 'continue' || writingAction === 'revise' ? writingAction : 'draft',
        writing_action: writingAction === 'draft_empty' || writingAction === 'redraft' ? writingAction : undefined,
        max_completion_tokens: limitsEnabled && outputLimitOverride ? Number(outputLimitOverride) : undefined,
        chapter_id: newDestination ? undefined : chapterId,
        new_chapter_position: newDestination ? plannedPosition : undefined,
        manuscript_sha256: newDestination ? undefined : chapter.manuscript.sha256,
        context_paths: writingContext,
        profiles: writingContext.flatMap(path => writingProfiles[path] ? [writingProfiles[path]] : []),
        continuity: writingContinuity,
        project_sha256: project.sha256,
        context_hashes: Object.fromEntries(writingFiles.filter(file => file.sha256 && writingContext.includes(file.path))
          .map(file => [file.path, file.sha256])),
        selection: writingAction === 'revise' ? selection : null,
        model: options.model.trim(),
        model_profile: options.model_profile.trim() || null,
        context_capacity: model?.context_capacity ?? null,
      }, project.workspace_id));
    });
  }

  function cancelPreview() {
    if (!preview || !project) return;
    void perform('Cancelling preview…', async () => {
      await api('/context/preview/cancel', { approval_id: preview.approval_id }, project.workspace_id);
      setPreview(null);
    });
  }

  const recordRoute = '/chapters/' + encodeURIComponent(chapterId) + '/record';

  function openReview(candidateId: string | null) {
    reviewOrigin.current = {
      position: window.scrollY,
      focus: document.activeElement instanceof HTMLElement ? document.activeElement : null,
    };
    setManualFinding(null);
    setReviewSource(candidateId);
    setReviewEditing(false);
    setReviewMode(true);
  }

  function closeReview(restoreReading = true) {
    if (reviewEditing && hasEdits && !window.confirm('Discard these unsaved passage edits and exit review?')) return;
    if (!restoreReading) reviewOrigin.current = null;
    if (reviewEditing) setEditor(null);
    setReviewEditing(false);
    setManualFinding(null);
    setReviewMode(false);
  }

  function editFinding(finding: ManualFinding) {
    if (!chapter || locked || hasEdits) return;
    const saved = editorValues(chapter);
    const { location, quote } = finding.item;
    const { span } = finding;
    const characters = Array.from(chapter.manuscript.body);
    const offset = (end: number) => characters.slice(0, end).join('').replace(/\r\n?/g, '\n').length;
    pendingManuscriptSelection.current = span && location === 'exact' && characters.slice(...span).join('') === quote
      ? [offset(span[0]), offset(span[1])] : [0, 0];
    setManualFinding(previous => previous?.saved && previous.batchId === finding.batchId && previous.item.id === finding.item.id
      ? { ...finding, saved: true } : finding);
    setReviewEditing(true);
    setEditor(saved);
  }

  function openChapterRecord() {
    if (!project) return;
    void perform('Opening chapter record…', async () => {
      setRecord(await api<ChapterRecord>(recordRoute, undefined, project.workspace_id));
      setRecordPreview(null);
      setContinuityProposal(null);
      setBibleEntry(null);
      setFile(null);
      setView('Record');
    });
  }

  function previewChapterRecord(excludedBiblePaths: string[] = []) {
    if (!project || !chapter) return;
    void perform('Preparing summary preview…', async () => {
      setRecordActivity('preview');
      setPreview(null);
      setRecordPreview(null);
      setContinuityProposal(null);
      try {
        setRecordPreview(await api<Preview>(recordRoute + '/preview', {
          model: options.model.trim(), source_body_sha256: chapter.source_body_sha256,
          regenerate: !!record?.summary && !record.stale,
          propose_continuity: proposeContinuity,
          excluded_bible_paths: excludedBiblePaths,
        }, project.workspace_id));
      } finally {
        setRecordActivity(null);
      }
    });
  }

  function saveChapterRecord() {
    const summary = record?.summary;
    if (!project || recordEdit === null || !summary) return;
    void perform('Saving summary…', async () => {
      setRecord(await put<ChapterRecord>(recordRoute, {
        sha256: summary.sha256, body: recordEdit,
        confirm_body_sha256: record?.stale ? chapter?.source_body_sha256 : undefined,
      }, project.workspace_id));
      setRecordEdit(null);
      setNotice('Summary saved.');
    });
  }

  function dismissContinuityProposal(proposal: ContinuityProposal) {
    if (!project || !record?.summary) return;
    const sha256 = record.summary.sha256;
    void perform('Saving continuity decision…', async () => {
      setRecord(await api<ChapterRecord>(recordRoute + '/proposals/' + proposal.index + '/dismiss', { sha256 }, project.workspace_id));
    });
  }

  function dismissProfileProposal(index: number) {
    if (!project || !record?.summary) return;
    const sha256 = record.summary.sha256;
    void perform('Dismissing profile proposal…', async () => {
      setRecord(await api<ChapterRecord>(recordRoute + '/profile-proposals/' + index + '/dismiss',
        { sha256 }, project.workspace_id));
    });
  }

  function generateChapterRecord(approval: Preview) {
    if (!project) return;
    void perform('Waiting for the chapter record…', async () => {
      const controller = new AbortController();
      stream.current = controller;
      stopping.current = false;
      setRecordPreview(null);
      setRecordActivity('starting');
      try {
        let result: Result | undefined;
        await streamDraft(approval.approval_id, project.workspace_id, controller.signal, event => {
          if (event.kind === 'start') {
            if (event.data.chapter_id !== chapterId) throw new Error('The summary target changed.');
            streamRunId.current = event.data.run_id;
            if (!stopping.current) setRecordActivity('generating');
          } else if (event.kind === 'done') {
            result = event.data;
          }
        });
        if (result?.status === 'completed') {
          setRecordActivity('loading');
          setRecord(await api<ChapterRecord>(recordRoute, undefined, project.workspace_id));
          setNotice('Chapter record saved.');
        } else if (result?.status === 'cancelled') {
          setNotice('Summary generation stopped.');
        } else {
          throw new Error(result?.error?.message ?? 'The provider did not complete the chapter record. Prepare a new preview to retry.');
        }
      } catch (failure) {
        if (!controller.signal.aborted) throw failure;
        setNotice('The connection stopped. Reopen the chapter record to see the saved summary.');
      } finally {
        setRecordActivity(null);
        stream.current = null;
        streamRunId.current = null;
        stopping.current = false;
      }
    });
  }

  function reviewLoreDraft(suggestion: LoreSuggestion, selected: LoreFact[]) {
    if (!project || !record?.summary) return;
    if (selected.some(fact => fact.destination)) {
      const approval = { chapter_id: chapterId, summary_sha256: record.summary.sha256, suggestion_id: suggestion.id,
        facts: selected.map(fact => fact.index),
        reference_edits: selected.flatMap(fact => fact.edited_value === undefined
          ? [] : [{ index: fact.index, value: fact.edited_value }]) };
      void perform('Saving character facts…', async () => {
        const result = await api<{ entry: BibleEntry; record: ChapterRecord }>(recordRoute + '/characters', approval, project.workspace_id);
        setRecord(result.record);
        setBibleEntry(result.entry);
        await loadFiles(chapterId, project.workspace_id);
        setProfileChoices({});
        setPreview(null);
        setRecordPreview(null);
        setNotice(suggestion.target_path ? 'Selected character changes saved.' : 'Character draft saved.');
      });
      return;
    }
    const updateTitle = suggestion.target_path ? suggestion.subject : undefined;
    const chapterNumber = project.chapters.findIndex(item => item.id === chapterId) + 1;
    startBibleEntry({
      category: updateTitle ? 'lore' : suggestion.category,
      title: updateTitle ? updateTitle.slice(0, 200) + ' — additions in chapter ' + chapterNumber : suggestion.subject,
      available_after: chapterId,
      body: selected.map(({ fact }) => '- ' + fact.replace(/\r?\n/g, '\n  ')).join('\n'),
      sourceFacts: selected,
      recordSuggestion: { chapter_id: chapterId, summary_sha256: record.summary.sha256, suggestion_id: suggestion.id,
        facts: selected.map(fact => fact.index) },
      updateTitle,
    });
  }

  function selectLoreFact(key: string, index: number, selected: boolean) {
    setExcludedLore(previous => {
      const excluded = previous[key] ?? [];
      return { ...previous, [key]: selected ? excluded.filter(item => item !== index) : [...excluded, index] };
    });
  }

  async function readCandidate(runId: string, targetWords?: number, targetId = chapterId) {
    const saved = await api<Candidate>('/generations/' + encodeURIComponent(runId), undefined, project?.workspace_id);
    if (saved.result.chapter_id !== targetId) {
      throw new Error('This candidate belongs to another chapter.');
    }
    setDraft({ runId, text: saved.candidate, result: saved.result, targetWords: saved.result.target_words ?? targetWords });
    setAccepted(!!saved.result.accepted_at);
    setView('Candidate');
  }

  function generate(approval: Preview, workspaceId: string) {
    void perform('Waiting for provider…', async () => {
      const controller = new AbortController();
      const targetWords = options.target_words;
      const targetId = approval.destination?.chapter_id ?? chapterId;
      const createsChapter = approval.destination?.new === true;
      let runId = '';
      let navigation: Promise<void> | undefined;
      function openCreatedChapter(current?: Project) {
        resetChapter();
        setChapterId(targetId);
        setChosenAction('draft_empty');
        setContextChoices(plannedChoices);
        setProfileChoices(plannedProfiles);
        setContinuityChoices(plannedContinuity);
        setView('Candidate');
        navigation = Promise.all([
          current ?? api<Project>('/project', undefined, workspaceId),
          api<Chapter>('/chapters/' + encodeURIComponent(targetId), undefined, workspaceId),
          loadFiles(targetId, workspaceId),
        ]).then(([updated, loaded]) => { setProject(updated); setChapter(loaded); });
        void navigation.catch(() => {});
      }
      stream.current = controller;
      stopping.current = false;
      setPreview(null);
      setDraft(null);
      setAccepted(false);
      if (!createsChapter) setView('Candidate');
      try {
        await streamDraft(approval.approval_id, workspaceId, controller.signal, event => {
          if (event.kind === 'start') {
            if (event.data.chapter_id !== targetId) throw new Error('The draft target changed.');
            if (createsChapter && !navigation) openCreatedChapter();
            runId = event.data.run_id;
            streamRunId.current = runId;
            if (!createsChapter) setProfileChoices({});
            setDraft({ runId, text: '', result: null, targetWords });
          } else if (event.kind === 'delta') {
            if (!stopping.current) setBusy('Streaming candidate…');
            setDraft(current => current && { ...current, text: current.text + event.data.text });
          } else {
            setDraft(current => current && { ...current, result: event.data });
          }
        });
        if (!runId) throw new Error('The server did not return a run ID.');
        await navigation;
        await readCandidate(runId, targetWords, targetId);
        await loadRuns(targetId, workspaceId);
      } catch (failure) {
        if (createsChapter && !navigation) {
          const updated = await api<Project>('/project', undefined, workspaceId).catch(() => null);
          if (updated?.chapters.some(item => item.id === targetId)) openCreatedChapter(updated);
        }
        if (controller.signal.aborted) {
          setNotice(runId
            ? 'The stream was stopped locally. Reload the saved candidate to check its final status.'
            : 'The stream was stopped before the server reported a run ID.');
        } else {
          throw failure;
        }
      } finally {
        stream.current = null;
        streamRunId.current = null;
        stopping.current = false;
      }
    });
  }

  async function stop() {
    if (!stream.current || stopping.current) return;
    const controller = stream.current;
    stopping.current = true;
    if (view === 'Record') setRecordActivity('stopping');
    setBusy('Stopping stream…');
    const runId = streamRunId.current;
    if (!runId || !project) {
      controller.abort();
      return;
    }
    try {
      await api('/generations/' + encodeURIComponent(runId) + '/cancel', {}, project.workspace_id);
    } catch {
      if (stream.current === controller) controller.abort();
    }
  }

  function accept(candidate: Draft) {
    void perform('Accepting candidate…', async () => {
      await api('/generations/' + encodeURIComponent(candidate.runId) + '/accept', {}, project?.workspace_id);
      setAccepted(true);
      setSelection(null);
      setPreview(null);
      setNotice('Candidate accepted. The previous manuscript was saved with this run.');
      setView('Manuscript');
      setChapter(null);
      setChapter(await api<Chapter>('/chapters/' + encodeURIComponent(chapterId), undefined, project?.workspace_id));
      if (project) await loadRuns(chapterId, project.workspace_id);
    });
  }

  function reject(candidate: Draft) {
    if (!project) return;
    void perform('Rejecting candidate…', async () => {
      const result = await api<Result>('/generations/' + encodeURIComponent(candidate.runId) + '/reject', {}, project.workspace_id);
      setDraft({ ...candidate, result });
      await loadRuns(chapterId, project.workspace_id);
    });
  }

  function restoreCandidate(candidate: Draft) {
    if (!project) return;
    void perform('Restoring candidate?', async () => {
      const result = await api<Result>('/generations/' + encodeURIComponent(candidate.runId) + '/restore', {}, project.workspace_id);
      setDraft({ ...candidate, result });
      setNotice('Candidate restored for review.');
      await loadRuns(chapterId, project.workspace_id);
    });
  }

  const title = chapter?.manuscript.metadata.title ?? project?.chapters.find(item => item.id === chapterId)?.title;
  const chapterTitle = typeof title === 'string' ? title : 'Choose a chapter';
  const lockAction = locked ? 'Unlock chapter' : 'Lock chapter';
  const manuscriptToCopy = editor?.surface === 'manuscript' ? editor.body : chapter?.manuscript.body ?? '';
  const chapterPosition = project?.chapters.findIndex(item => item.id === chapterId) ?? -1;
  const context = chapter?.manuscript.metadata.context;
  const selectedContext = requestContext(Array.isArray(context) ? context : [], previousSummary,
    !!project?.use_previous_chapter_summary, contextChoices);
  const writingContext = newDestination
    ? requestContext([], writingPrevious, !!project?.use_previous_chapter_summary, plannedChoices) : selectedContext;
  const writingSummaries = writingContext.filter(path => path.endsWith('/summary.md'));
  const summarySelection = JSON.stringify(writingSummaries);
  const contextReady = !newDestination || !!activePlan?.listing;
  useEffect(() => {
    setSuggestions([]);
    setSuggestionIssue('');
    if (!chapter || !workspaceId || !contextReady || (!options.instruction.trim() && summarySelection === '[]')) return;
    let current = true;
    const timer = window.setTimeout(() => {
      void api<{ suggestions: ContextSuggestion[] }>(
        '/chapters/' + encodeURIComponent(chapterId) + '/context-suggestions' + (plannedQuery ? '?' + plannedQuery : ''),
        { instruction: options.instruction, summaries: JSON.parse(summarySelection) }, workspaceId,
      ).then(result => { if (current) setSuggestions(result.suggestions); })
        .catch(failure => { if (current) setSuggestionIssue(errorMessage(failure)); });
    }, 250);
    return () => { current = false; window.clearTimeout(timer); };
  }, [chapter, chapterId, workspaceId, options.instruction, summarySelection, files, plannedQuery, contextReady]);

  const hasCompletedCandidate = draft?.result?.status === 'completed' && !!draft.text.trim() && !accepted;
  const canAccept = hasCompletedCandidate && !locked && !draft?.result?.rejected_at && !!chapter;
  const views: DocumentView[] = chapter && draft ? ['Manuscript', 'Candidate', 'Compare'] : ['Manuscript', 'Candidate'];
  const outlineInstruction = legacyOutlineInstruction(chapter?.outline);
  const bibleEntries = files.flatMap(file => file.bible ? [file.bible] : [])
    .sort((first, second) => first.title.localeCompare(second.title));
  const visibleBibleEntries = bibleEntries.filter(entry => matchesBible(entry, bibleSearch));
  const currentFileEntry = files.find(entry => entry.path === file?.path)?.bible;
  const entryBeingEdited = !!editor || editingBible || fileEdit !== null || recordEdit !== null;
  const workspaceEditing = entryBeingEdited || editingProfile || continuityProposal !== null;
  const removalDisabled = !!busy || workspaceEditing || showBibleImport;
  const currentChapterSummary = project?.chapters.find(item => item.id === chapterId);
  const workspaceFiles = files.filter(entry => entry.editable && !entry.bible);
  const directivePaths = project
    ? [...new Set([...project.shared_directives, ...files.filter(entry => entry.path.startsWith('directives/')).map(entry => entry.path)])]
    : [];
  const bibleAvailability = project?.chapters.find(item => item.id === bibleEntry?.available_after)?.title;
  const bibleUpdateTarget = files.find(item => item.path === bibleEntry?.updates_entry)?.bible;

  const manuscriptForm = editor?.surface === 'manuscript' && project && (
    <form id="manuscript-form" className="chapter-editor"
      onSubmit={event => { event.preventDefault(); submitEdit(); }}>
      <fieldset disabled={!!busy}>
        <textarea ref={manuscriptInput} className="manuscript-edit" aria-label="Manuscript Markdown" rows={15} value={editor.body}
          onChange={event => setEditor({ ...editor, body: event.target.value })} />
        <div className="actions">
          <button className="primary" type="submit" disabled={!hasEdits}>Save chapter</button>
          {!reviewEditing && hasEdits && <button type="button" onClick={() => submitEdit('review')}>Save edits and review chapter</button>}
          <button type="button" onClick={cancelChapterEdit}>
            {hasEdits ? 'Discard edits' : 'Cancel editing'}
          </button>
        </div>
        <details className="optional manuscript-details">
          <summary>Chapter details</summary>
            <label htmlFor="chapter-canon">Canon status</label>
            <select id="chapter-canon" value={editor.canon} onChange={event => setEditor({ ...editor, canon: event.target.value })}>
              <option value="canonical">Canonical</option><option value="noncanonical">Noncanonical</option>
            </select>
            <h3>Choose chapter context</h3>
            {bibleEntries.length > 0 && <>
              <label htmlFor="context-search">Search Story Bible context</label>
              <input id="context-search" type="search" value={contextSearch}
                onChange={event => setContextSearch(event.target.value)} />
              {contextSearch && !bibleEntries.some(entry => matchesBible(entry, contextSearch)) &&
                <p className="hint">No matching Story Bible entries.</p>}
            </>}
            <FileGroups entries={files.filter(entry => entry.bible
              ? matchesBible(entry.bible, contextSearch)
              : !entry.issue || editor.context.split('\n').includes(entry.path))}
              render={entry => {
                const selected = editor.context.split('\n').filter(Boolean);
                const checked = selected.includes(entry.path);
                return <>
                  <label className="context-choice">
                    <input type="checkbox" checked={checked} disabled={!!entry.issue && !checked}
                      onChange={() => setEditor({ ...editor,
                      context: (checked ? selected.filter(path => path !== entry.path) : [...selected, entry.path]).join('\n'),
                    })} />
                    {entry.bible ? entry.bible.title + ' · ' + categoryLabel(entry.bible.category) : contextTitle(entry, entry.path)}
                  </label>
                  {entry.summary?.estimated_tokens != null && <small className="hint">≈ {entry.summary.estimated_tokens.toLocaleString()} tokens</small>}
                  {entry.issue && <small className="hint">{entry.issue}</small>}
                  {entry.warnings.map(warning => <small className="hint" key={warning}>{warning}</small>)}
                </>;
              }} />
            <details className="optional">
              <summary>Selected paths and order</summary>
              <label htmlFor="context-edit">One workspace-relative path per line</label>
              <textarea id="context-edit" rows={6} spellCheck={false} value={editor.context}
                onChange={event => setEditor({ ...editor, context: event.target.value })} />
            </details>
        </details>
      </fieldset>
    </form>
  );

  const recordVisible = view === 'Record' && !!chapter && !reviewMode && !showBibleImport && !editingBible && !bibleEntry && !file;
  const bannerBusy = recordVisible && recordActivity ? '' : busy;
  const bannerError = recordVisible ? '' : error;
  const bannerNotice = recordVisible ? '' : notice;

  return (
    <>
      <header className="masthead">
        <a className="brand" href="/" aria-label="Novela home">
          <img src={novelaLogo} alt="" width={200} height={72} />
        </a>
        <WorkspaceSwitcher workspaces={workspaces} activeId={workspaceId} activeTitle={project?.title}
          ready={workspaceListReady} busy={!!busy} editing={workspaceEditing} canCreate={canCreate}
          onOpen={openWorkspace} onCreate={() => showCreateWorkspace()} onManage={() => showWorkspaceManagement()} />
        <button className="workspace-settings-trigger" type="button" onClick={() => showWorkspaceDialog('settings')}
          disabled={!!busy || workspaceEditing}>Settings</button>
      </header>

      {dialog === 'pick' && <WorkspaceDialog key="pick" title="Open a workspace" busy={!!busy} onClose={() => setDialog(null)}>
        <form onSubmit={event => { event.preventDefault(); if (workspaceChoice) openWorkspace(workspaceChoice); }}>
          {workspaces.length > 0 ? <>
            <label htmlFor="workspace-choice">Novel</label>
            <select id="workspace-choice" value={workspaceChoice} disabled={!!busy}
              onChange={event => setWorkspaceChoice(event.target.value)}>
              <option value="" disabled>Choose a workspace</option>
              {workspaces.map(item => <option value={item.id} key={item.id}>{item.name}</option>)}
            </select>
          </> : <p>{canCreate ? 'No novels found in the configured workspace folder.' : 'No workspaces are configured.'}</p>}
          {workspaceError && <p role="alert">{workspaceError}</p>}
          {workspaceNotice && <p role="status">{workspaceNotice}</p>}
          <div className="actions">
            <button type="button" disabled={!!busy} onClick={() => showWorkspaceDialog('settings')}>Settings</button>
            {canCreate && <button type="button" disabled={!!busy} onClick={() => showCreateWorkspace()}>New workspace</button>}
            {canCreate && <button type="button" disabled={!!busy} onClick={() => showWorkspaceManagement(true)}>Recently deleted</button>}
            {workspaces.length > 0 && <button className="primary" disabled={!!busy || !workspaceChoice}>
              {busy ? 'Opening…' : 'Open workspace'}
            </button>}
          </div>
        </form>
      </WorkspaceDialog>}

      {dialog === 'create' && <WorkspaceDialog key="create" title="Create a novel" busy={!!busy}
        onClose={closeCreateWorkspace}>
        <form onSubmit={event => { event.preventDefault(); createWorkspace(); }}>
          <label htmlFor="workspace-title">Novel title</label>
          <input id="workspace-title" required maxLength={240} value={workspaceTitle}
            disabled={!!busy} onChange={event => setWorkspaceTitle(event.target.value)} />
          {workspaceError && <p role="alert">{workspaceError}</p>}
          <div className="actions">
            <button type="button" disabled={!!busy} onClick={closeCreateWorkspace}>Cancel</button>
            <button className="primary" disabled={!!busy || !workspaceTitle.trim()}>
              {busy ? 'Creating…' : 'Create novel'}
            </button>
          </div>
        </form>
      </WorkspaceDialog>}

      {dialog === 'manage' && <WorkspaceManagement listing={management} activeId={workspaceId} busy={!!busy}
        editing={workspaceEditing} canCreate={canCreate} showTrash={showTrash} target={trashTarget}
        error={workspaceError} notice={workspaceNotice} onClose={() => showWorkspaceDialog(project ? null : 'pick')}
        onOpen={openWorkspace} onCreate={() => showCreateWorkspace(true)} onRestore={restoreWorkspace}
        onConfirm={item => { setWorkspaceError(''); setWorkspaceNotice(''); setTrashTarget(item); }}
        onCancel={() => { setWorkspaceError(''); setTrashTarget(null); }} onTrash={moveWorkspaceToTrash} />}

      {dialog === 'settings' && <WorkspaceSettings busy={!!busy} error={workspaceError} onSave={saveSettings}
        onClose={() => showWorkspaceDialog(project || !workspaceListReady ? null : 'pick')} />}

      {(bannerBusy || bannerError || bannerNotice) && (
        <div className="feedback">
          {bannerBusy && <span role="status">{bannerBusy}</span>}
          {bannerNotice && <span role="status">{bannerNotice}</span>}
          {bannerError && <span role="alert">{bannerError}</span>}
        </div>
      )}

      {!project ? (
        !busy && !dialog && <main className="welcome">
          {workspaceListReady
            ? <button className="primary" type="button" onClick={() => showWorkspaceDialog('pick')}>Open workspace</button>
            : <button type="button" onClick={loadWorkspaces}>Reload workspaces</button>}
        </main>
      ) : (
        <div className={reviewMode ? 'workspace-layout review-workspace' : 'workspace-layout'}>
          {removalTarget && <WorkspaceDialog title={removalTarget.kind === 'chapter' ? 'Delete chapter?' : 'Remove Story Bible entry?'}
            busy={!!busy} onClose={closeRemoval} initialFocus=".cancel-removal">
            <p>Remove <strong>{removalTarget.title}</strong> from this novel?</p>
            {removalTarget.kind === 'chapter'
              ? <p className="hint">The chapter files will stay in <code>chapters/{removalTarget.id}/</code> for manual recovery.</p>
              : <p className="hint">Novela will move the Markdown file to this novel’s <code>.novela-trash/</code> folder for manual recovery.</p>}
            {error && <p role="alert">{error}</p>}
            <div className="actions">
              <button type="button" className="cancel-removal" disabled={!!busy} onClick={closeRemoval}>Cancel</button>
              <button type="button" className="remove-item" disabled={removalDisabled} onClick={removeSelectedItem}>
                {removalTarget.kind === 'chapter' ? 'Delete chapter' : 'Remove entry'}
              </button>
            </div>
          </WorkspaceDialog>}
          {addPosition !== null && <AddChapterDialog after={project.chapters[addPosition - 1]?.title}
            disabled={!!busy} error={error} onClose={() => setAddPosition(null)} onAdd={insertChapter} />}
          {showAuthorPreferences && <AuthorPreferences preference={project.paragraph_rhythm} disabled={!!busy}
            error={error} onClose={() => setShowAuthorPreferences(false)} onSave={saveAuthorPreferences} />}
          {showImport && <ManuscriptImport project={project} position={chapterPosition + 1}
            onClose={() => setShowImport(false)} onImported={loadImportedChapters} />}
          <aside className="chapters" aria-label="Chapter navigation">
            <h2>{project.title}</h2>
            <ChapterList project={project} selected={chapterId} disabled={!!busy || entryBeingEdited} removalDisabled={removalDisabled}
              onSelect={id => {
                if (reviewMode && id === chapterId) return;
                void perform('Loading chapter…', () => loadChapter(id, project.workspace_id));
              }}
              onAdd={position => { setError(''); setAddPosition(position); }} onMove={moveChapter} onRemove={confirmChapterRemoval} />
            <button type="button" disabled={!!busy || entryBeingEdited} onClick={() => setShowImport(true)}>Import manuscript</button>
            <section className="story-bible" aria-labelledby="story-bible-title">
              <div className="sidebar-section-heading">
                <h3 id="story-bible-title">Story Bible</h3>
                <div className="sidebar-section-actions">
                  <button type="button" className="sidebar-action" aria-label="Add Story Bible entry"
                    disabled={!!busy || entryBeingEdited || showBibleImport} onClick={() => startBibleEntry()}>
                    <AddIcon /> Add
                  </button>
                  <button type="button" className="sidebar-action" aria-label="Import Story Bible"
                    disabled={!!busy || entryBeingEdited || showBibleImport} onClick={() => {
                      if (reviewMode) closeReview(false);
                      setShowBibleImport(true);
                    }}>
                    <ImportIcon /> Import
                  </button>
                </div>
              </div>
              {bibleEntries.length > 0 && <>
                <label htmlFor="bible-search">Search title or alias</label>
                <input id="bible-search" type="search" value={bibleSearch}
                  onChange={event => setBibleSearch(event.target.value)} />
                <nav className="bible-scroll" aria-label="Story Bible entries">
                  {visibleBibleEntries.map(entry => (
                    <div key={entry.path} className="bible-row">
                      <button type="button" className="bible-link" disabled={!!busy || entryBeingEdited}
                        aria-current={bibleEntry?.path === entry.path || file?.path === entry.path ? 'true' : undefined}
                        onClick={() => openBible(entry)}>
                        <span>{entry.title}</span>
                        <small>{categoryLabel(entry.category)} · {entry.status ?? 'Untagged'}</small>
                      </button>
                      <button type="button" className="remove-row" disabled={removalDisabled}
                        aria-label={'Remove Story Bible entry: ' + entry.title} title="Remove Story Bible entry"
                        onClick={() => confirmBibleRemoval(entry)}><TrashIcon /></button>
                    </div>
                  ))}
                  {!visibleBibleEntries.length && <p className="hint">No matching entries.</p>}
                </nav>
              </>}
            </section>
          </aside>

          <main className="writing" hidden={reviewMode}>
            {showBibleImport ? <BibleImport project={project} models={models} initialModel={options.model}
              catalogLoading={catalogLoading} catalogError={catalogError} completionSettingsKey={completionSettingsKey}
              completionLimitsEnabled={limitsEnabled} renderMarkdown={value => <MarkdownProse text={value} empty="" />}
              onRefreshModels={() => refreshModels(project.workspace_id)} onClose={() => setShowBibleImport(false)}
              onOpenEntry={entry => { setShowBibleImport(false); openBible(entry); }} onChange={async () => {
              setProject(await api<Project>('/project', undefined, project.workspace_id));
              await loadFiles(chapterId, project.workspace_id);
              setBibleEntry(null);
              setPreview(null);
              setRecordPreview(null);
            }} /> : editingBible ? (
              <BibleEditor entry={bibleEntry ?? undefined} seed={bibleSeed} chapters={project.chapters} busy={!!busy}
                matches={duplicates} clearMatches={() => setDuplicates([])} onCreate={createBibleEntry} onSave={saveBibleEntry}
                onCancel={() => { setEditingBible(false); setBibleSeed(undefined); setDuplicates([]); setError(''); }} />
            ) : bibleEntry ? (
              <section className="chapter-editor bible-entry">
                <h1>{bibleEntry.title}</h1>
                <p className="hint">
                  {categoryLabel(bibleEntry.category)} · <span className="bible-status">{bibleEntry.status ?? 'Untagged'}</span>
                  {bibleEntry.available_after ? ' · Available after ' + (bibleAvailability ?? bibleEntry.available_after) : ''}
                </p>
                {bibleEntry.aliases.length > 0 && <p className="hint">Aliases: {bibleEntry.aliases.join(', ')}</p>}
                {bibleUpdateTarget && <p className="hint">Dated addition to {bibleUpdateTarget.title}</p>}
                <div className="actions manuscript-actions">
                  <button disabled={!!busy} type="button" onClick={view === 'Record' ? openChapterRecord : () => setBibleEntry(null)}>
                    {view === 'Record' ? 'Back to chapter record' : 'Back to chapter'}
                  </button>
                  <button disabled={!!busy} type="button" onClick={() => { setError(''); setEditingBible(true); }}>Edit entry</button>
                  <button type="button" className="remove-item" disabled={removalDisabled}
                    onClick={() => confirmBibleRemoval(bibleEntry)}>Remove entry…</button>
                </div>
                {bibleEntry.source && <ViewOriginal origin={bibleEntry.source} workspaceId={project.workspace_id} />}
                {(bibleEntry.category !== 'character' || bibleEntry.body.trim()) &&
                  <MarkdownProse text={bibleEntry.body} empty="This entry has no content." />}
                {bibleEntry.category === 'character' && <CharacterProfile key={bibleEntry.path} entry={bibleEntry}
                  completionSettingsKey={completionSettingsKey} models={models} preferredModel={options.model}
                  onEditingChange={setEditingProfile}
                  workspaceId={project.workspace_id} chapters={project.chapters} chapterId={chapterId}
                  renderMarkdown={text => <MarkdownProse text={text} empty="" />} onOpenEntry={openBible} onSave={async () => {
                    setBibleEntry(await api<BibleEntry>(documentRoute(bibleEntry.path, 'bible'), undefined, project.workspace_id));
                    await loadFiles(chapterId, project.workspace_id);
                    setProfileChoices({});
                    setPreview(null);
                  }} />}
                <details className="optional bible-advanced">
                  <summary>Advanced editing</summary>
                  <p className="hint">{bibleEntry.path}</p>
                  <button type="button" disabled={!!busy} onClick={() => openFile(bibleEntry.path)}>Open raw Markdown</button>
                </details>
              </section>
            ) : file ? (
              <section className="chapter-editor">
                <h1>{file.path}</h1>
                {fileEdit === null ? (
                  <>
                    <div className="actions">
                      {currentFileEntry?.structured &&
                        <button disabled={!!busy} onClick={() => openBible(currentFileEntry)}>Back to entry</button>}
                      <button disabled={!!busy} onClick={() => setFile(null)}>Back to chapter</button>
                      <button disabled={!!busy || project.chapters.some(item => item.status.trim().toLowerCase() === 'locked'
                        && file.path.startsWith('chapters/' + item.id + '/'))}
                        onClick={() => setFileEdit(file.markdown.replace(/\r\n?/g, '\n'))}>Edit Markdown</button>
                      {currentFileEntry && <button type="button" className="remove-item" disabled={removalDisabled}
                        onClick={() => confirmBibleRemoval(currentFileEntry)}>Remove entry…</button>}
                    </div>
                    <pre className="prose">{file.markdown}</pre>
                  </>
                ) : (
                  <form onSubmit={event => { event.preventDefault(); saveFile(); }}>
                    <fieldset disabled={!!busy}>
                      <label htmlFor="file-edit">Markdown including YAML front matter</label>
                      <textarea id="file-edit" rows={19} value={fileEdit} onChange={event => setFileEdit(event.target.value)} />
                      <div className="actions">
                        <button className="primary" type="submit">Save document</button>
                        <button type="button" onClick={() => setFileEdit(null)}>Discard edits</button>
                      </div>
                    </fieldset>
                  </form>
                )}
              </section>
            ) : <>
            <div className="chapter-heading">
              {view === 'Manuscript' && editor ? (
                <>
                  <h1 className="chapter-title-editing">
                    <input id="chapter-title" className="chapter-title-input" aria-label="Chapter title"
                      form={editor.surface === 'title' ? 'chapter-title-form' : 'manuscript-form'}
                      required maxLength={240} autoFocus={editor.surface === 'title'} disabled={!!busy}
                      value={editor.title} onChange={event => setEditor({ ...editor, title: event.target.value })}
                      onFocus={event => { if (editor.surface === 'title') event.currentTarget.select(); }}
                      onKeyDown={event => {
                        if (editor.surface !== 'title' || event.nativeEvent.isComposing) return;
                        if (event.key === 'Enter') {
                          event.preventDefault();
                          if (hasEdits && editor.title.trim()) event.currentTarget.form?.requestSubmit();
                        }
                        if (event.key === 'Escape') cancelChapterEdit();
                      }} />
                  </h1>
                  {editor.surface === 'title' && <form id="chapter-title-form" className="actions"
                    onSubmit={event => { event.preventDefault(); submitEdit(); }}>
                    <button className="primary" type="submit" disabled={!!busy || !editor.title.trim() || !hasEdits}>Save title</button>
                    <button type="button" disabled={!!busy} onClick={cancelChapterEdit}>Cancel</button>
                  </form>}
                </>
              ) : (
                <h1>{view === 'Manuscript' && chapter && !locked
                  ? <button type="button" className="chapter-title-button" title="Edit chapter title"
                      aria-label={'Edit chapter title: ' + chapterTitle} disabled={!!busy}
                      onClick={() => startChapterEdit('title')}>{chapterTitle}</button>
                  : chapterTitle}</h1>
              )}
              {locked && <span className="locked">Locked</span>}
            </div>
            <div className="chapter-toolbar">
              <nav className="document-nav" aria-label="Chapter views">
                {views.map(item => (
                  <button key={item} type="button" aria-pressed={item === view}
                    disabled={!!busy || entryBeingEdited || (item !== 'Candidate' && !chapter)}
                    onClick={() => { setRecordPreview(null); setView(item); }}>{item}</button>
                ))}
              </nav>
              {view === 'Manuscript' && chapter && (
                <div className="chapter-toolbar-actions" ref={chapterToolbarActions}>
                  <button className="primary" type="button" disabled={!!busy || !!editor}
                    onClick={openChapterRecord}>Finish chapter</button>
                  <ChapterActions key={JSON.stringify([project.workspace_id, chapterId])}>
                    <button type="button" disabled={!!busy || !chapter.word_count}
                      onClick={() => {
                        if (!hasEdits || window.confirm('Review the saved manuscript? Your current edits will stay in the editor.')) openReview(null);
                      }}>{editor ? 'Review saved chapter' : 'Review chapter'}</button>
                    <button type="button" disabled={!manuscriptToCopy}
                      onClick={() => void copyAll(manuscriptToCopy, 'Manuscript')}>Copy manuscript</button>
                    <button type="button" disabled={!!busy || !!editor} onClick={toggleLock}>{lockAction}</button>
                    <hr />
                    {currentChapterSummary && <button className="remove-item" type="button"
                      disabled={removalDisabled || !!chapterRemovalIssue(currentChapterSummary, project.chapters.length)}
                      title={chapterRemovalIssue(currentChapterSummary, project.chapters.length)}
                      onClick={() => confirmChapterRemoval(currentChapterSummary)}>Delete chapter…</button>}
                  </ChapterActions>
                </div>
              )}
            </div>
            {project.context_review_chapters.includes(chapterId) && (
              <div className="notice context-review">
                <p>Chapter order changed. Review this chapter’s references and continuity.</p>
                <button type="button" disabled={!!busy || entryBeingEdited} onClick={dismissContextReview}>
                  Mark context reviewed
                </button>
              </div>
            )}
            {view === 'Record' && chapter && (
              <ChapterRecordView savedBody={chapter.manuscript.body} proposeContinuity={proposeContinuity}
                onProposeContinuity={value => { setProposeContinuity(value); setRecordPreview(null); }}
                onReviewProposal={setContinuityProposal}
                onDismissProposal={dismissContinuityProposal}
                record={record} edit={recordEdit} preview={recordPreview} model={options.model}
                activity={recordActivity} error={error} notice={notice} onStop={() => void stop()}
                busy={!!busy} canPrepare={!catalogLoading && chapter.word_count > 0} modelOffline={!!model?.offline}
                proseWords={chapter.word_count} onModelChange={value => changeOption('model', value)}
                onPrepare={previewChapterRecord} onApprove={() => recordPreview && generateChapterRecord(recordPreview)}
                onBack={() => { setRecordPreview(null); setContinuityProposal(null); setView('Manuscript'); }}
                onEdit={value => { setRecordPreview(null); setContinuityProposal(null); setRecordEdit(value); }}
                onSave={saveChapterRecord} onCancelEdit={() => setRecordEdit(null)}
                excludedLore={excludedLore} onSelectLoreFact={selectLoreFact}
                onReviewDraft={reviewLoreDraft} onReviewEntry={openBible} onDismissProfile={dismissProfileProposal}
                renderManuscript={(body, highlight) => <MarkdownProse text={body} highlight={highlight} empty="The manuscript is empty." />}
                renderMarkdown={body => <MarkdownProse text={body} empty="No summary content." />}
                renderPreview={value => <RequestPreview preview={value} bibleEntries={[]} />} />
            )}
            {view === 'Record' && chapter && continuityProposal && <Continuity
              key={continuityProposal.index} chapter={chapter} chapterId={chapterId}
              workspace={project.workspace_id} instruction={options.instruction}
              titles={project.chapters.map(item => [item.id, item.title])}
              summaries={selectedContext.filter(path => path.endsWith('/summary.md'))}
              choices={continuityChoices} onChoices={choices => { setContinuityChoices(choices); setPreview(null); }}
              onOpen={id => { if (id !== chapterId) void perform('Opening source chapter…', () => loadChapter(id, project.workspace_id)); }}
              disabled={!!busy} proposal={continuityProposal}
              onCancelProposal={() => setContinuityProposal(null)}
              onSavedProposal={() => {
                dismissContinuityProposal(continuityProposal);
                setContinuityProposal(null);
              }} />}
            {view === 'Manuscript' && chapter && <>
              {editor?.surface === 'manuscript' ? (
                !reviewEditing && manuscriptForm
              ) : writingAction === 'revise' ? (
                <>
                  <label htmlFor="passage">Select the passage to revise</label>
                  <textarea id="passage" rows={15} readOnly value={chapter.manuscript.body.replace(/\r\n?/g, '\n')}
                    onClick={event => {
                      const { selectionStart, selectionEnd } = event.currentTarget;
                      if (selectionStart === selectionEnd) startChapterEdit('manuscript', selectionStart);
                    }}
                    onKeyDown={event => {
                      const { selectionStart, selectionEnd } = event.currentTarget;
                      if (event.key === 'Enter' && selectionStart === selectionEnd && !locked && !busy) {
                        event.preventDefault();
                        startChapterEdit('manuscript', selectionStart);
                      }
                    }}
                    onSelect={event => {
                      const { value, selectionStart, selectionEnd } = event.currentTarget;
                      if (selectionStart === selectionEnd) return;
                      const next: [number, number] = [Array.from(value.slice(0, selectionStart)).length,
                        Array.from(value.slice(0, selectionEnd)).length];
                      if (next[0] === selection?.[0] && next[1] === selection?.[1]) return;
                      setSelection(next);
                      setPreview(null);
                    }} />
                  <p className="hint">{selection ? (selection[1] - selection[0]) + ' characters selected' : 'No passage selected'}</p>
                </>
              ) : locked || busy ? (
                <MarkdownProse chapterTitle={editor ? undefined : chapterTitle}
                  text={chapter.manuscript.body} empty="The manuscript is empty." />
              ) : (
                <div className="manuscript-edit-surface" role="group" tabIndex={0}
                  aria-label="Manuscript. Press Enter to edit."
                  onClick={event => {
                    if ((event.target instanceof Element && event.target.closest('a')) || window.getSelection()?.isCollapsed === false) return;
                    const body = chapter.manuscript.body.replace(/\r\n?/g, '\n');
                    startChapterEdit('manuscript', manuscriptClickOffset(body, event.clientX, event.clientY));
                  }}
                  onKeyDown={event => {
                    if (event.target !== event.currentTarget || (event.key !== 'Enter' && event.key !== ' ')) return;
                    event.preventDefault();
                    startChapterEdit('manuscript');
                  }}>
                  <MarkdownProse trackOffsets chapterTitle={editor ? undefined : chapterTitle}
                    text={chapter.manuscript.body.replace(/\r\n?/g, '\n')} empty="Click to start writing." />
                </div>
              )}
            </>}
            {view === 'Manuscript' && chapter && project.paragraph_rhythm.enabled && (
              <ParagraphCheck key={chapterId + JSON.stringify(project.paragraph_rhythm)}
                body={editor?.body ?? chapter.manuscript.body} preference={project.paragraph_rhythm}
                workspaceId={project.workspace_id} disabled={!!busy} candidate={false} />
            )}
            {view === 'Candidate' && (
              <label htmlFor="saved-candidates">Saved candidates
                <select id="saved-candidates" value={draft?.runId ?? ''} disabled={!!busy}
                  onFocus={() => { if (project && !busy) void loadRuns(chapterId, project.workspace_id).catch(() => undefined); }}
                  onChange={event => {
                    const id = event.target.value;
                    if (id) void perform('Reading saved candidate…', () => readCandidate(id));
                  }}>
                  <option value="">Choose a run</option>
                  {runs.map(run => <option key={run.run_id} value={run.run_id}>
                    {new Date(run.started_at).toLocaleString()} · {run.operation ?? 'draft'} · {run.rejected_at ? 'rejected' : run.accepted_at ? 'accepted' : run.status}
                  </option>)}
                </select>
              </label>
            )}
            {view === 'Candidate' && (stream.current
              ? <pre className="prose">{draft?.text || 'Candidate prose will appear here.'}</pre>
              : <MarkdownProse text={draft?.text} empty="Candidate prose will appear here." />)}
            {view === 'Compare' && (
              <div className="comparison">
                <section><h3>Manuscript</h3>
                  <button type="button" className="icon-button" disabled={!chapter?.manuscript.body}
                    aria-label="Copy all manuscript text" title="Copy all manuscript text"
                    onClick={() => { if (chapter) void copyAll(chapter.manuscript.body, 'Manuscript'); }}><CopyIcon /></button>
                  <MarkdownProse text={chapter?.manuscript.body} empty="The manuscript is empty." /></section>
                <section><h3>Candidate</h3>{stream.current
                  ? <pre className="prose">{draft?.text || 'The candidate is empty.'}</pre>
                  : <MarkdownProse text={draft?.text} empty="The candidate is empty." />}</section>
              </div>
            )}

            {(view === 'Candidate' || view === 'Compare') && draft && (
              <div className="review">
                {draft.result && <DraftStatus result={draft.result} />}
                {project.paragraph_rhythm.enabled && <ParagraphCheck key={draft.runId + JSON.stringify(project.paragraph_rhythm)}
                  body={draft.text} preference={project.paragraph_rhythm}
                  workspaceId={project.workspace_id} disabled={!!busy} candidate />}
                <p className="hint">{wordCount.toLocaleString()} words{draft.targetWords ? ' · target ' + draft.targetWords.toLocaleString() : ''} · counted as whitespace-separated groups</p>
                <div className="actions">
                  <button type="button" className="icon-button" disabled={!draft.text}
                    aria-label="Copy all candidate text" title="Copy all candidate text"
                    onClick={() => void copyAll(draft.text, 'Candidate')}><CopyIcon /></button>
                  <button disabled={!!busy} onClick={() => void perform('Reading saved candidate…',
                    () => readCandidate(draft.runId, draft.targetWords))}>Reload candidate</button>
                  {draft.result?.status === 'completed' && !draft.result.rejected_at &&
                    <button disabled={!!busy} onClick={() => openReview(draft.runId)}>Review chapter</button>}
                  {hasCompletedCandidate && draft.result?.rejected_at &&
                    <button disabled={!!busy} onClick={() => restoreCandidate(draft)}>Restore candidate</button>}
                  <button className="primary" disabled={!!busy || !canAccept}
                    onClick={() => accept(draft)}>{accepted ? 'Accepted' : 'Accept into manuscript'}</button>
                  {draft.result && !accepted && !draft.result.rejected_at && draft.result.status !== 'running' &&
                    <button disabled={!!busy} onClick={() => reject(draft)}>Reject candidate</button>}
                </div>
              </div>
            )}
            </>}
          </main>

            {reviewMode && chapter && <EditorialReview key={JSON.stringify([project.workspace_id, chapterId])}
              completionSettings={completionSettings}
              chapter={chapter} chapterId={chapterId}
              projectId={project.id} projectHash={project.sha256} workspaceId={project.workspace_id} candidateId={reviewSource}
              catalogVersion={catalogRequest.current} catalogLoading={catalogLoading} catalogError={catalogError}
              models={models ?? []} files={files.filter(file => !file.issue && !file.path.endsWith('/outline.md')).map(file => ({
                path: file.path, label: contextTitle(file, file.path), profile_context: file.profile_context,
              }))} draftReferences={{ context_paths: selectedContext, continuity: continuityChoices,
                profiles: selectedContext.flatMap(path => profileChoices[path] ? [profileChoices[path]] : []) }}
              returnFinding={manualFinding} editor={reviewEditing ? manuscriptForm : null} busy={!!busy} unsaved={hasEdits} retainPrompt={false}
              onRefreshModels={() => void refreshModels(project.workspace_id)} onAction={(label, action) => void perform(label, action)}
              onSaved={async () => {
                setPreview(null);
                setRecordPreview(null);
                setSelection(null);
                setDraft(null);
                setAccepted(false);
                setView('Manuscript');
                setReviewSource(null);
                setChapter(await api<Chapter>('/chapters/' + encodeURIComponent(chapterId), undefined, project.workspace_id));
                setNotice('Final reading · Replacement accepted.');
              }}
              onManualEdit={editFinding} onExit={() => closeReview()}
              renderProse={(body, highlight) => <MarkdownProse text={body} highlight={highlight} empty="The manuscript is empty." />}
              renderCandidateStatus={result => <DraftStatus result={result} />}
              onCopyCandidate={text => void copyAll(text, 'Candidate')} />}
          <aside className="draft-panel" aria-label="Draft settings and context" hidden={reviewMode}>
            <h2>Draft settings</h2>
            {provider && <details className="optional"><summary>Provider · {provider.name}</summary>
              <p className="hint">{provider.base_url}</p>
            </details>}
            {chapter ? (
              <>
                {showDraftingUpdate && (
                  <div className="notice">
                    <p>Drafting now starts with your instruction. Find existing outlines under Advanced draft settings → Workspace files. If this chapter has an outline, you can choose Use as instruction to review its text and saved constraints.</p>
                    <button type="button" onClick={() => {
                      setShowDraftingUpdate(false);
                      try {
                        localStorage.setItem(draftingUpdateKey(project.id), 'seen');
                      } catch {
                        // Dismiss the message for this visit even if storage is unavailable.
                      }
                    }}>Got it</button>
                  </div>
                )}
                <form onSubmit={event => { event.preventDefault(); prepare(); }}>
                  <fieldset disabled={!!busy || entryBeingEdited}>
                    <label htmlFor="operation">Writing action</label>
                    <select id="operation" value={writingAction} onChange={event => {
                      const action = event.target.value as WritingAction;
                      setChosenAction(action);
                      setPreview(null);
                      setError('');
                      if (action === 'revise') { setRecordPreview(null); setView('Manuscript'); setFile(null); }
                    }}>
                      {actions.map(action => <option key={action} value={action}>{writingLabels[action]}</option>)}
                    </select>
                    {writingAction === 'redraft' && <p className="hint">Accepting this candidate replaces the destination’s full manuscript.</p>}
                    <div className="catalog">
                      <label htmlFor="model">Model</label>
                      <small role="status">{catalogLoading ? 'Loading models…' : models ? models.length + ' in catalog' : ''}</small>
                      <input id="model" required list="models" value={options.model} autoComplete="off"
                        onChange={event => changeOption('model', event.target.value)} />
                      <button type="button" aria-label="Refresh models" disabled={catalogLoading}
                        onClick={() => void refreshModels(project.workspace_id)}>Refresh</button>
                    </div>
                    <datalist id="models">
                      {models?.filter(item => !item.offline).map(item => <option key={item.id} value={item.id} />)}
                    </datalist>
                    {catalogError && <p role="alert">Model catalog unavailable. {catalogError}</p>}
                    {model?.offline && <p className="notice">This model is marked offline.</p>}
                    <label htmlFor="instruction">Instruction</label>
                    <textarea id="instruction" rows={8} required value={options.instruction}
                      placeholder="Describe the scene, paste your beats, or enter prose to work from."
                      onChange={event => changeOption('instruction', event.target.value)} />
                    {chapter.outline_issue && <p className="hint">Could not read the legacy outline. {chapter.outline_issue}</p>}
                    {outlineInstruction && (showOutlineInstruction ? (
                      <section className="preview" aria-label="Legacy outline instruction preview">
                        <h3>Review replacement instruction</h3>
                        <pre className="prose">{outlineInstruction}</pre>
                        <div className="actions">
                          <button type="button" onClick={() => {
                            changeOption('instruction', outlineInstruction);
                            setShowOutlineInstruction(false);
                          }}>Replace instruction</button>
                          <button type="button" onClick={() => setShowOutlineInstruction(false)}>Cancel</button>
                        </div>
                      </section>
                    ) : (
                      <button type="button" onClick={() => setShowOutlineInstruction(true)}>Use as instruction</button>
                    ))}
                    <div className="draft-length">
                      <label htmlFor="words" className="target-words">Target words
                        <input id="words" type="number" min="1" required value={options.target_words || ''}
                          onChange={event => changeOption('target_words', Number(event.target.value))} />
                      </label>
                      <button type="button" aria-haspopup="dialog" onClick={() => {
                        setError(''); setShowAuthorPreferences(true);
                      }}>Author preferences</button>
                    </div>
                    <DraftContext files={writingFiles} previous={writingPrevious} enabled={project.use_previous_chapter_summary}
                      destination={newDestination ? `Chapter ${plannedPosition + 1}` : destinationLabel(chapterPosition, chapterTitle)}
                      insertion={newDestination ? { position: plannedPosition, chapters: project.chapters,
                        onPosition: position => { setInsertPosition(position === chapterCount ? null : position); setPreview(null); }
                      } : undefined}
                      contextIssue={planning ? 'Checking references for this insertion position…' : activePlan?.issue}
                      selected={writingContext} suggestions={suggestions} suggestionIssue={suggestionIssue}
                      profiles={writingProfiles} onProfile={choice => {
                        const setProfiles = newDestination ? setPlannedProfiles : setProfileChoices;
                        setProfiles(previous => ({ ...previous, [choice.path]: choice }));
                        setPreview(null);
                      }}
                      disabled={!!busy || entryBeingEdited} onPreference={setPreviousSummaryPreference}
                      onToggle={toggleRequestContext} onRefresh={refreshContext} onUpdate={openPreviousRecord}>
                      {contextReady && <details className="optional" open={continuityPickerOpen}
                        onToggle={event => setContinuityPickerOpen(event.currentTarget.open)}>
                        <summary>Continuity excerpts{writingContinuity.length > 0 && ` (${writingContinuity.length} selected)`}</summary>
                        {continuityPickerOpen && <Continuity key={plannedQuery || chapterId} chapter={chapter} chapterId={chapterId}
                          destinationQuery={plannedQuery} workspace={project.workspace_id} instruction={options.instruction}
                          summaries={writingSummaries} titles={project.chapters.map(item => [item.id, item.title])}
                          choices={writingContinuity} disabled={!!busy}
                          onChoices={choices => {
                            (newDestination ? setPlannedContinuity : setContinuityChoices)(choices);
                            setPreview(null);
                          }}
                          onOpen={id => { if (id !== chapterId) void perform('Opening source chapter…', () => loadChapter(id, project.workspace_id)); }} />}
                      </details>}
                    </DraftContext>
                    <details className="optional">
                      <summary>Advanced draft settings</summary>
                      {limitsEnabled && <>
                        <label htmlFor="completion">Maximum output tokens</label>
                        <input id="completion" type="number" min="1" value={outputLimitOverride}
                          placeholder={String(defaultCeiling)} aria-describedby="completion-help"
                          onChange={event => {
                            const value = event.target.value;
                            setOutputLimitOverride(value);
                            setPreview(null);
                            try { localStorage.setItem('novela.draft.completionCeiling', value); } catch { /* Storage is optional. */ }
                          }} />
                        <p id="completion-help" className="hint">
                          Leave blank to use the global ceiling of {defaultCeiling.toLocaleString()} tokens. The ceiling can include reasoning tokens.
                        </p>
                      </>}
                      <label htmlFor="profile">Workspace-relative profile path</label>
                      <input id="profile" value={options.model_profile} placeholder="memory/model-profiles/…"
                        onChange={event => changeOption('model_profile', event.target.value)} />
                      {directivePaths.length > 0 && <details className="optional">
                        <summary>Shared writing directives</summary>
                        <p className="hint">Checked directives are included when drafting, continuing, or revising any chapter in this novel.</p>
                        {directivePaths.map(path => <label className="context-choice" key={path}>
                          <input type="checkbox" checked={project.shared_directives.includes(path)}
                            onChange={event => setDirective(path, event.target.checked)} />{path}
                        </label>)}
                      </details>}
                      {workspaceFiles.length > 0 && <details className="optional">
                        <summary>Workspace files</summary>
                        <nav aria-label="Workspace files">
                          <FileGroups entries={workspaceFiles} render={entry => (
                            <button type="button" aria-current={file?.path === entry.path ? 'true' : undefined}
                              onClick={() => openFile(entry.path)}>{entry.path}</button>
                          )} />
                        </nav>
                      </details>}
                    </details>
                    <button type="submit" className="primary" disabled={catalogLoading || !contextReady || !options.instruction.trim()
                      || (writingAction === 'revise' && !selection)}>Preview request</button>
                  </fieldset>
                </form>

                {preview && <RequestPreview preview={preview} bibleEntries={bibleEntries} />}
                {preview && (
                  <div className="approval">
                    <p className="hint">Generation sends this request to the provider and may incur charges.</p>
                    <div className="actions">
                      <button className="primary" disabled={!!busy || entryBeingEdited || preview.budget.status === 'exceeded' || !!model?.offline}
                        onClick={() => generate(preview, project.workspace_id)}>{preview.destination?.new
                          ? 'Create chapter and generate' : 'Approve and generate'}</button>
                      <button type="button" disabled={!!busy} onClick={cancelPreview}>Cancel preview</button>
                    </div>
                  </div>
                )}
                {view !== 'Record' && stream.current && <button className="stop" disabled={stopping.current}
                  onClick={() => void stop()}>Stop stream</button>}
              </>
            ) : <p className="hint">Load a chapter to prepare a request.</p>}
          </aside>
        </div>
      )}
    </>
  );
}
