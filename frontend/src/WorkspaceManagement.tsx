import { useState } from 'react';
import { ActionPopover } from './ActionPopover';
import { WorkspaceDialog } from './WorkspaceDialog';
import type { TrashableWorkspace, WorkspaceList, WorkspaceManagement as Management } from './api';

export function WorkspaceSwitcher({ workspaces, activeId, activeTitle, ready, busy, canCreate, editing,
  onOpen, onCreate, onManage }: {
  workspaces: WorkspaceList['workspaces']; activeId?: string; activeTitle?: string;
  ready: boolean; busy: boolean; canCreate: boolean; editing: boolean;
  onOpen: (id: string) => void; onCreate: () => void; onManage: () => void;
}) {
  return <ActionPopover className="workspace-switcher" triggerClass="workspace-switch-trigger"
    panelClass="chapter-actions-popover workspace-switch-options" align="start" disabled={busy || !ready}
    triggerContent={<>
      <span>{activeTitle ?? 'Choose a workspace'}</span>
      <span className="workspace-chevron" aria-hidden="true" />
    </>}>
    {workspaces.map(item => {
      const active = item.id === activeId;
      return <button key={item.id} type="button" aria-current={active || undefined} disabled={editing && !active}
        onClick={() => { if (!active) onOpen(item.id); }}>
        <span>{active ? activeTitle : item.name}</span>
        {active && <span aria-hidden="true">✓</span>}
      </button>;
    })}
    {workspaces.length > 0 && <hr />}
    {canCreate && <button type="button" disabled={editing} onClick={onCreate}>New workspace</button>}
    <button type="button" aria-haspopup="dialog" onClick={onManage}>Manage workspaces</button>
  </ActionPopover>;
}

export function WorkspaceManagement({ listing, activeId, busy, editing, canCreate, showTrash, target,
  error, notice, onClose, onOpen, onCreate, onConfirm, onCancel, onTrash, onRestore }: {
  listing: Management | null; activeId?: string; busy: boolean; editing: boolean; canCreate: boolean;
  showTrash: boolean; target: TrashableWorkspace | null; error: string; notice: string;
  onClose: () => void; onOpen: (id: string) => void; onCreate: () => void;
  onConfirm: (item: TrashableWorkspace) => void; onCancel: () => void;
  onTrash: (item: TrashableWorkspace, confirmation: string) => void;
  onRestore: (id: string) => void;
}) {
  return <WorkspaceDialog title="Manage workspaces" className="manage-workspaces-dialog" busy={busy}
    onClose={onClose} withCloseButton>
    {!listing && busy && <p role="status">Loading workspaces…</p>}
    {listing && <>
      {listing.workspaces.length > 0 ? <ul className="workspace-management-list">
        {listing.workspaces.map(item => {
          const active = item.id === activeId;
          const allowed = 'project_sha256' in item;
          const resolveEdits = active && editing;
          return <li key={item.id}>
            <span className="managed-workspace-name">{item.name}</span>
            {active ? <span className="active-workspace-label">Active</span> :
              <button type="button" disabled={busy || editing} aria-label={'Open ' + item.name}
                onClick={() => onOpen(item.id)}>Open</button>}
            <ActionPopover triggerClass="chapter-actions-toggle" panelClass="chapter-actions-popover workspace-row-options"
              label={'Actions for ' + item.name} triggerContent={<span aria-hidden="true">•••</span>} disabled={busy}>
              <button className="workspace-delete-action" type="button" disabled={!allowed || resolveEdits}
                aria-haspopup="dialog" onClick={() => { if (allowed) onConfirm(item); }}>Delete workspace…</button>
              {!allowed && <p>{item.delete_unavailable}</p>}
              {resolveEdits && allowed && <p>Save or discard your edits before moving the active workspace to Trash.</p>}
            </ActionPopover>
          </li>;
        })}
      </ul> : <p>No workspaces are available.</p>}
      <details className="workspace-trash-section" open={showTrash || undefined}>
        <summary>Recently deleted{listing.recently_deleted.length > 0 && ' (' + listing.recently_deleted.length + ')'}</summary>
        {listing.trash_error ? <p role="alert">{listing.trash_error}</p> : listing.recently_deleted.length > 0 ?
          <ul className="workspace-management-list">
            {listing.recently_deleted.map(item => <li key={item.id}>
              <div className="managed-workspace-name">
                <div>{item.name}</div>
                <small className="hint">{item.path}</small>
              </div>
              <button type="button" disabled={busy} aria-label={'Restore ' + item.name}
                onClick={() => onRestore(item.id)}>Restore</button>
            </li>)}
          </ul> : <p className="hint">No workspaces are in Trash.</p>}
      </details>
    </>}
    {!target && error && <p role="alert">{error}</p>}
    {notice && <p role="status">{notice}</p>}
    {canCreate && <div className="actions">
      <button type="button" className="primary" disabled={busy || editing} onClick={onCreate}>New workspace</button>
    </div>}
    {target && <ConfirmWorkspaceTrash key={target.id} target={target} blocked={busy || (target.id === activeId && editing)}
      busy={busy} error={error} onCancel={onCancel} onTrash={confirmation => onTrash(target, confirmation)} />}
  </WorkspaceDialog>;
}

function ConfirmWorkspaceTrash({ target, blocked, busy, error, onCancel, onTrash }: {
  target: TrashableWorkspace; blocked: boolean; busy: boolean; error: string;
  onCancel: () => void; onTrash: (confirmation: string) => void;
}) {
  const [confirmation, setConfirmation] = useState('');
  const confirmationField = {
    id: 'workspace-trash-confirmation', value: confirmation, disabled: busy, autoComplete: 'off', spellCheck: false,
  };
  return <WorkspaceDialog title="Delete workspace?" busy={busy} onClose={onCancel}
    initialFocus=".workspace-trash-cancel">
    <div className="workspace-trash-target">
      <strong>{target.name}</strong>
      <small>{target.path}</small>
    </div>
    <p>The entire workspace folder will move to Trash, including manuscripts, the Story Bible, revisions,
      source imports, and generation history.</p>
    <p>You can restore this workspace to its original location from Recently deleted.</p>
    <label htmlFor="workspace-trash-confirmation">Type the exact workspace title to confirm.</label>
    {target.name.includes('\n') ?
      <textarea {...confirmationField} rows={2} onChange={event => setConfirmation(event.target.value)} /> :
      <input {...confirmationField} onChange={event => setConfirmation(event.target.value)} />}
    {error && <p role="alert">{error}</p>}
    <div className="actions">
      <button className="workspace-trash-cancel" type="button" disabled={busy} onClick={onCancel}>Cancel</button>
      <button className="workspace-trash-confirm" type="button" disabled={blocked || confirmation !== target.name}
        onClick={() => onTrash(confirmation)}>{busy ? 'Moving…' : 'Move to Trash'}</button>
    </div>
  </WorkspaceDialog>;
}
