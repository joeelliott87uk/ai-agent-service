import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import SidePanel from './SidePanel';

describe('SidePanel', () => {
  it('shows a job plan as the tool keeps it: ticked by the work, not by hand', async () => {
    const plan = { id: 'd-1', title: 'Plan: Ship', kind: 'checklist' as const, content: '### 1. Build (done)', items: [{ text: '1. Build', done: true }, { text: '2. Report', done: false }], updated_at: '2026-12-15T10:00:00', held: true };
    const onTick = vi.fn();
    render(<SidePanel open agentName="MacKenzie" panel={{ views: [], docs: [plan] }} tab="docs" onTab={vi.fn()} onClose={vi.fn()} onTick={onTick} onDelete={vi.fn()} />);

    await userEvent.click(screen.getByRole('button', { name: /Plan: Ship/ }));

    expect(screen.getByText(/kept by the tool/)).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: '1. Build' })).toBeChecked();
    expect(screen.getByRole('checkbox', { name: '2. Report' })).toBeDisabled();
    await userEvent.click(screen.getByRole('checkbox', { name: '2. Report' }));
    expect(onTick).not.toHaveBeenCalled();
  });

  it('lets the user type into a document, add checklist lines and save', async () => {
    const notes = { id: 'd-2', title: 'Product plan', kind: 'doc' as const, content: 'One interface.', items: [], updated_at: '2026-12-15T10:00:00' };
    const onSave = vi.fn(async (_doc, draft) => ({ ...notes, ...draft, kind: 'checklist' as const }));
    render(<SidePanel open agentName="Adrian" panel={{ views: [], docs: [notes] }} tab="docs" onTab={vi.fn()} onClose={vi.fn()} onTick={vi.fn()} onDelete={vi.fn()} onSave={onSave} />);

    await userEvent.click(screen.getByRole('button', { name: /Product plan/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Edit Product plan' }));
    await userEvent.type(screen.getByLabelText('Text'), ' Settings in a modal.');
    await userEvent.click(screen.getByRole('button', { name: 'Add a checklist line' }));
    await userEvent.type(screen.getByLabelText('Line 1'), 'Agree the core screen');
    await userEvent.click(screen.getByRole('button', { name: 'Add a checklist line' }));
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));

    expect(onSave).toHaveBeenCalledWith(notes, { title: 'Product plan', content: 'One interface. Settings in a modal.', items: [{ text: 'Agree the core screen', done: false }] });
    expect(screen.queryByLabelText('Text')).not.toBeInTheDocument();
  });

  it('starts a new document, keeps the text when a save fails, and offers no editing of a plan the tool keeps', async () => {
    const held = { id: 'd-1', title: 'Plan: Ship', kind: 'checklist' as const, content: '', items: [{ text: '1. Build', done: false }], updated_at: '2026-12-15T10:00:00', held: true };
    const onSave = vi.fn().mockRejectedValueOnce(new Error('There is already a document called "Notes".'));
    render(<SidePanel open agentName="Adrian" panel={{ views: [], docs: [held] }} tab="docs" onTab={vi.fn()} onClose={vi.fn()} onTick={vi.fn()} onDelete={vi.fn()} onSave={onSave} />);

    await userEvent.click(screen.getByRole('button', { name: 'New document' }));
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
    await userEvent.type(screen.getByLabelText('Title'), 'Notes');
    await userEvent.type(screen.getByLabelText('Text'), 'The sidebar will grow.');
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));

    expect(onSave).toHaveBeenCalledWith(null, { title: 'Notes', content: 'The sidebar will grow.', items: [] });
    expect(await screen.findByRole('alert')).toHaveTextContent('There is already a document called "Notes".');
    expect(screen.getByLabelText('Text')).toHaveValue('The sidebar will grow.');

    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    await userEvent.click(screen.getByRole('button', { name: /Plan: Ship/ }));

    expect(screen.queryByRole('button', { name: 'Edit Plan: Ship' })).not.toBeInTheDocument();
  });

  it('shares a document with every agent, and says whose a shared one is', async () => {
    const own = { id: 'd-3', title: 'Product plan', kind: 'doc' as const, content: 'x', items: [], updated_at: '2026-12-16T10:00:00', shared: false };
    const lent = { id: 'd-4', title: 'Luvio audit', kind: 'doc' as const, content: 'y', items: [], updated_at: '2026-12-16T09:00:00', shared: true, from: 'Adrian' };
    const onShare = vi.fn();
    render(<SidePanel open agentName="MacKenzie" panel={{ views: [], docs: [own, lent] }} tab="docs" onTab={vi.fn()} onClose={vi.fn()} onTick={vi.fn()} onDelete={vi.fn()} onShare={onShare} />);

    expect(screen.getByRole('button', { name: /Luvio audit/ })).toHaveTextContent('from Adrian');
    await userEvent.click(screen.getByRole('button', { name: /Product plan/ }));
    await userEvent.click(screen.getByRole('checkbox', { name: /Share with all my agents/ }));

    expect(onShare).toHaveBeenCalledWith(own, true);
  });
});
