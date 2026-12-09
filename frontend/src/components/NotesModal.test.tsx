import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import NotesModal from './NotesModal';
import * as api from '../api';
import type { Agent, Note } from '../api';

vi.mock('../api', async importOriginal => ({
  ...(await importOriginal<typeof import('../api')>()),
  getNotes: vi.fn(),
  addNote: vi.fn(),
  updateNote: vi.fn(),
  deleteNote: vi.fn(),
}));

const mack: Agent = {
  id: '1', name: 'MacKenzie', description: '', gender: 'male', model_id: 'm',
  voice_id: null, headshot: '', system_prompt: 'x', tools: [],
};

function note(id: number, text: string, source: Note['source'] = 'agent'): Note {
  return { id, text, source, created_at: '2026-12-01T10:00:00+00:00' };
}

function renderNotes(onClose = vi.fn()) {
  render(<NotesModal agent={mack} onClose={onClose} />);
  return onClose;
}

beforeEach(() => {
  vi.mocked(api.getNotes).mockResolvedValue([note(2, 'Prefers short answers', 'user'), note(1, 'Luvio launch is in March')]);
});

describe('NotesModal', () => {
  it('lists the notes and who saved each one', async () => {
    renderNotes();

    expect(await screen.findByText('Prefers short answers')).toBeInTheDocument();
    expect(screen.getByText('Added by you')).toBeInTheDocument();
    expect(screen.getByText('Saved by MacKenzie')).toBeInTheDocument();
    expect(screen.getByText(/2 of 50 notes/)).toBeInTheDocument();
    expect(api.getNotes).toHaveBeenCalledWith('1');
  });

  it('says so when there are no notes', async () => {
    vi.mocked(api.getNotes).mockResolvedValue([]);
    renderNotes();

    expect(await screen.findByText(/No notes yet/)).toBeInTheDocument();
  });

  it('adds a note at the top of the list', async () => {
    vi.mocked(api.addNote).mockResolvedValue(note(3, 'Likes tea', 'user'));
    const user = userEvent.setup();
    renderNotes();
    await screen.findByText('Prefers short answers');

    await user.type(screen.getByLabelText('New note'), 'Likes tea');
    await user.click(screen.getByRole('button', { name: 'Add note' }));

    expect(api.addNote).toHaveBeenCalledWith('1', 'Likes tea');
    expect(await screen.findByText('Likes tea')).toBeInTheDocument();
    expect(screen.getByLabelText('New note')).toHaveValue('');
  });

  it('will not add an empty note', async () => {
    renderNotes();
    await screen.findByText('Prefers short answers');

    expect(screen.getByRole('button', { name: 'Add note' })).toBeDisabled();
  });

  it('shows the reason when a note cannot be added', async () => {
    vi.mocked(api.addNote).mockRejectedValue(new Error('The notebook is full (50 notes).'));
    const user = userEvent.setup();
    renderNotes();
    await screen.findByText('Prefers short answers');

    await user.type(screen.getByLabelText('New note'), 'One more');
    await user.click(screen.getByRole('button', { name: 'Add note' }));

    expect(await screen.findByText('The notebook is full (50 notes).')).toBeInTheDocument();
  });

  it('edits a note', async () => {
    vi.mocked(api.updateNote).mockResolvedValue(note(1, 'Luvio launch moved to April'));
    const user = userEvent.setup();
    renderNotes();
    await screen.findByText('Luvio launch is in March');

    await user.click(screen.getAllByRole('button', { name: 'Edit note' })[1]);
    const box = screen.getByLabelText('Note text');
    await user.clear(box);
    await user.type(box, 'Luvio launch moved to April');
    await user.click(screen.getByRole('button', { name: 'Save note' }));

    expect(api.updateNote).toHaveBeenCalledWith(1, 'Luvio launch moved to April');
    expect(await screen.findByText('Luvio launch moved to April')).toBeInTheDocument();
    expect(screen.queryByLabelText('Note text')).not.toBeInTheDocument();
  });

  it('deletes a note', async () => {
    vi.mocked(api.deleteNote).mockResolvedValue(undefined);
    const user = userEvent.setup();
    renderNotes();
    await screen.findByText('Prefers short answers');

    await user.click(screen.getAllByRole('button', { name: 'Delete note' })[0]);

    expect(api.deleteNote).toHaveBeenCalledWith(2);
    expect(screen.queryByText('Prefers short answers')).not.toBeInTheDocument();
    expect(screen.getByText('Luvio launch is in March')).toBeInTheDocument();
  });

  it('closes with Escape', async () => {
    const user = userEvent.setup();
    const onClose = renderNotes();
    await screen.findByText('Prefers short answers');

    await user.keyboard('{Escape}');

    expect(onClose).toHaveBeenCalled();
  });
});