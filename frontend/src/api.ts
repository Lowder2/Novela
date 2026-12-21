export type CompletionSettings = {
  completion_limits_enabled: boolean;
  default_completion_tokens: number;
};

export type WorkspaceList = CompletionSettings & {
  can_create: boolean;
  active_workspace_id: string | null;
  last_workspace_id: string | null;
  workspaces: { id: string; name: string }[];
};

export type TrashableWorkspace = { id: string; name: string; path: string; project_sha256: string };

export type WorkspaceManagement = {
  workspaces: (TrashableWorkspace | { id: string; name: string; delete_unavailable: string })[];
  recently_deleted: { id: string; name: string; path: string }[];
  trash_error: string | null;
};

export type ChapterSummary = {
  id: string;
  title: string;
  status: string;
  canon_status: string;
};

export type Project = {
  workspace_id: string;
  id: string;
  title: string;
  sha256: string;
  shared_directives: string[];
  draft_mode: DraftMode;
  use_previous_chapter_summary: boolean;
  context_review_chapters: string[];
  paragraph_rhythm: ParagraphRhythm;
  chapters: ChapterSummary[];
};

export type ParagraphRhythm = { enabled: boolean; min_words: number; max_words: number };
export type ParagraphReport = {
  paragraphs: number;
  findings: { line: number; words: number; kind: 'short' | 'long'; excerpt: string }[];
};
export type ImportSplit = 'single' | 'heading-1' | 'heading-2' | 'chapter-line';
export type ImportPreview = {
  preview_sha256: string;
  chapters: { index: number; title: string; line: number; word_count: number; excerpt: string }[];
};

export type Document = { body: string; metadata: Record<string, unknown>; sha256: string };
export type Chapter = {
  manuscript: Document;
  outline: Document | null;
  outline_issue?: string;
  source_body_sha256: string;
  word_count: number;
};
export type ChapterEdit = { sha256: string; body?: string; context?: string[]; title?: string; status?: 'draft' | 'locked'; canon_status?: string };

export type Model = {
  id: string;
  context_capacity: number | null;
  offline: boolean | null;
  vision_image_limit?: number;
  review_capabilities?: { structured: boolean };
};

export type Operation = 'draft' | 'continue' | 'revise';
export type DraftMode = 'quick' | 'structured';

export type DraftOptions = {
  operation: Operation;
  model: string;
  instruction: string;
  target_words: number;
  max_completion_tokens?: number;
  model_profile: string;
};

export type Preview = {
  approval_id: string;
  destination?: { chapter_id: string; title: string; position: number; new: boolean };
  provider_url: string;
  request_preview: Record<string, unknown>;
  manifest: { path: string; estimated_tokens: number; title?: string; eligible?: boolean;
    comparison?: boolean; can_compare?: boolean }[];
  warnings: string[];
  budget: {
    estimated_input_tokens: number;
    reserved_completion_tokens: number | null;
    safety_margin: number;
    estimated_total_tokens: number;
    context_capacity: number | null;
    status: string;
    estimated_cost_usd?: number | null;
    max_cost_usd: number | null;
  };
};

export type Result = {
  run_id: string;
  chapter_id: string;
  status: 'running' | 'completed' | 'incomplete' | 'failed' | 'cancelled';
  operation?: Operation | 'chapter_record';
  target_words?: number;
  word_count?: number;
  candidate_warnings?: string[];
  estimated_cost_usd?: number | null;
  accepted_at?: string;
  rejected_at?: string;
  requested_model: string;
  resolved_model: string | null;
  finish_reason: string | null;
  started_at: string;
  finished_at: string | null;
  usage: Record<string, number | null> | null;
  error: { message: string } | null;
};

export type Candidate = { result: Result; candidate: string };
type DraftEvent =
  | { kind: 'start'; data: { run_id: string; chapter_id: string } }
  | { kind: 'delta'; data: { text: string } }
  | { kind: 'done'; data: Result };

export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : 'An unexpected error occurred.';
}

function jsonRequest(body: object, method = 'POST'): RequestInit {
  return {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  };
}

async function request(path: string, init?: RequestInit, workspaceId?: string): Promise<Response> {
  const headers = new Headers(init?.headers);
  if (workspaceId) headers.set('X-Novela-Workspace', workspaceId);
  const response = await fetch('/api' + path, { ...init, headers, cache: 'no-store' });
  if (response.ok) return response;

  const error = await response.json().catch(() => null);
  if (typeof error?.detail === 'string') throw new Error(error.detail);
  if (Array.isArray(error?.detail)) {
    throw new Error(error.detail.map((issue: { loc: string[]; msg: string }) =>
      issue.loc.slice(1).join('.') + ': ' + issue.msg).join(' '));
  }
  throw new Error('The local API returned HTTP ' + response.status + '.');
}

export async function api<T>(path: string, body?: object, workspaceId?: string): Promise<T> {
  const response = await request(path, body === undefined ? undefined : jsonRequest(body), workspaceId);
  return response.json();
}

export async function saveChapter(chapterId: string, edit: ChapterEdit, workspaceId: string): Promise<Chapter> {
  const response = await request('/chapters/' + encodeURIComponent(chapterId), jsonRequest(edit, 'PUT'), workspaceId);
  return response.json();
}

export async function streamDraft(
  approvalId: string, workspaceId: string, signal: AbortSignal, onEvent: (event: DraftEvent) => void,
): Promise<void> {
  return streamApproval<Result>('/generations', approvalId, workspaceId, signal, event => {
    if (event.kind !== 'review_progress') onEvent(event);
  });
}

type ApprovalEvent<T, P> =
  | Exclude<DraftEvent, { kind: 'done' }>
  | { kind: 'review_progress'; data: P }
  | { kind: 'done'; data: T };

export async function streamApproval<T, P = never>(
  path: string, approvalId: string, workspaceId: string, signal: AbortSignal, onEvent: (event: ApprovalEvent<T, P>) => void,
): Promise<void> {
  const response = await request(path, { ...jsonRequest({ approval_id: approvalId }), signal }, workspaceId);
  if (!response.body || !response.headers.get('content-type')?.startsWith('text/event-stream')) {
    throw new Error('The local API did not return a generation stream.');
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) throw new Error('The stream closed before reporting its result.');
      buffer += decoder.decode(value, { stream: true });

      for (let boundary = buffer.indexOf('\n\n'); boundary >= 0; boundary = buffer.indexOf('\n\n')) {
        const lines = buffer.slice(0, boundary).split('\n');
        buffer = buffer.slice(boundary + 2);
        const kind = lines.find(line => line.startsWith('event: '))?.slice(7);
        if (kind !== 'start' && kind !== 'delta' && kind !== 'done' && kind !== 'review_progress' && kind !== 'error') continue;
        const data = JSON.parse(lines.filter(line => line.startsWith('data: '))
          .map(line => line.slice(6)).join('\n'));
        if (kind === 'error') throw new Error(data.message);
        onEvent({ kind, data });
        if (kind === 'done') return;
      }
    }
  } finally {
    await reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }
}


export type BibleCategory = 'character' | 'location' | 'relationship' | 'lore';
export type BibleSummary = {
  path: string;
  title: string;
  has_title: boolean;
  category: BibleCategory | null;
  aliases: string[];
  status: string | null;
  available_after: string | null;
  structured: boolean;
  updates_entry?: string;
};
export type BibleEntry = BibleSummary & {
  body: string;
  sha256: string;
  source?: import('./BibleImport').ImportOrigin | null;
};
export type CharacterDestination = 'profile' | 'discrepancy' | 'outfit' | 'presentation' | 'condition' | 'relationship' | 'reference';
export type ProfileSection = 'appearance' | 'personality';
export type LoreFact = {
  index: number;
  destination?: CharacterDestination;
  label?: string;
  section?: ProfileSection;
  group?: string;
  field_id?: string;
  classification?: 'known' | 'new' | 'refinement' | 'conflict' | 'chapter_state';
  match_ambiguous?: boolean;
  existing_value?: string;
  phase?: 'opening' | 'ending';
  note_category?: string;
  edited_value?: string;
  related_title?: string;
  fact: string;
  evidence: string;
  kind?: 'ambiguous' | 'conflict';
};
export type LoreSuggestion = {
  id: string;
  category: BibleCategory;
  subject: string;
  facts: LoreFact[];
  matches: BibleSummary[];
  target_path?: string;
  review_stale?: boolean;
};
export type ChapterRecord = {
  continuity_proposals?: import('./Continuity').ContinuityProposal[];
  summary: { body: string; sha256: string; source_body_sha256: string } | null;
  stale: boolean;
  suggestions: LoreSuggestion[];
  omitted_lore_suggestions?: number;
  unmatched_lore_evidence?: number;
  omitted_continuity_proposals?: number;
  known_lore_facts?: number;
  suggestions_issue?: string;
};
export type BibleChanges = {
  title?: string;
  body?: string;
  aliases?: string[];
  status?: 'draft' | 'canon';
  available_after?: string | null;
};
export type NewBibleEntry = BibleChanges & {
  category: BibleCategory;
  title: string;
  record_suggestion?: { chapter_id: string; summary_sha256: string; suggestion_id: string; facts: number[] };
  body: string;
  confirmed_duplicates: string[];
};
export type CreateBibleResult = { entry: BibleEntry } | { matches: BibleSummary[] };
export type BibleSeed = Pick<NewBibleEntry, 'category' | 'title' | 'body'> & {
  available_after: string;
  sourceFacts: LoreFact[];
  recordSuggestion: NonNullable<NewBibleEntry['record_suggestion']>;
  updateTitle?: string;
};

export type ProfileChoice = { path: string; fields: string[]; outfit: string | null };
export type ProfileContext = { fields: Record<string, string>; outfits: Record<string, string>; text: string; estimated_tokens: number };

export type LibraryEntry = {
  path: string;
  issue: string | null;
  warnings: string[];
  editable: boolean;
  bible?: BibleSummary;
  profile_context?: ProfileContext;
  sha256?: string;
  summary?: { title: string; estimated_tokens: number | null };
};
export type PreviousSummary = {
  chapter_id: string;
  path: string;
  title: string;
  issue: string | null;
  can_update: boolean;
  estimated_tokens: number | null;
};
export type ContextSuggestion = BibleSummary & { matched_names: string[] };
export type ContextListing = { documents: LibraryEntry[]; previous_summary: PreviousSummary | null };
export type LibraryDocument = { path: string; markdown: string; sha256: string };

export function documentRoute(path: string, collection: 'documents' | 'bible' = 'documents') {
  return '/' + collection + '/' + path.split('/').map(encodeURIComponent).join('/');
}

export async function put<T>(path: string, data: object, workspaceId?: string): Promise<T> {
  return (await request(path, jsonRequest(data, 'PUT'), workspaceId)).json();
}
