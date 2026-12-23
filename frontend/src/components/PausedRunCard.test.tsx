import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import PausedRunCard from './PausedRunCard';

const run = { id: 'r1', goal: 'Build the site', status: 'paused', reason: 'Stopped: the job reached its budget of $5 (about $5.20 spent).', conversationId: 'c1' };

function show(spent: number | null) {
  const props = { run: { ...run, spent }, agentName: 'Luna', headshot: null, busy: false, onResume: () => {}, onDiscard: () => {} };

  render(<PausedRunCard {...(props as unknown as Parameters<typeof PausedRunCard>[0])} />);
}

describe('a paused run', () => {
  it('says what it has spent so far', () => {
    show(5.2);

    expect(screen.getByText('Spent so far: $5.20')).toBeInTheDocument();
  });

  it('says nothing about cost when none is known', () => {
    show(null);

    expect(screen.queryByText(/Spent so far/)).not.toBeInTheDocument();
  });
});
