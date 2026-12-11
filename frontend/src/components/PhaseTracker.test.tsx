import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import PhaseTracker, { phaseSummary } from './PhaseTracker';
import type { WorkflowState } from '../api';

const running: WorkflowState = { name: 'Ship it', phase: 1, phases: 3, finished: false, current: 'Refactor', names: ['Lint', 'Refactor', 'Tests'] };

function steps() {
  return screen.getAllByRole('listitem').map(item => `${item.className.replace('phaseStep ', '')}: ${item.textContent}`);
}

describe('PhaseTracker', () => {
  it('shows the phases done, the one in hand and the ones to come', () => {
    render(<PhaseTracker state={running} />);

    expect(steps()).toEqual(['done: Phase 1: Lint', 'current: Phase 2: Refactor', 'todo: Phase 3: Tests']);
    expect(screen.getByRole('list')).toHaveAccessibleName('Workflow Ship it: phase 2 of 3, Refactor');
    expect(screen.getAllByRole('listitem')[1]).toHaveAttribute('aria-current', 'step');
  });

  it('marks every phase done when the workflow is finished', () => {
    render(<PhaseTracker state={{ ...running, phase: 3, finished: true, current: null }} />);

    expect(steps()).toEqual(['done: Phase 1: Lint', 'done: Phase 2: Refactor', 'done: Phase 3: Tests']);
    expect(screen.getByRole('list')).toHaveAccessibleName('Workflow Ship it: all 3 phases complete');
  });

  it('is pinned while a run is going', () => {
    render(<PhaseTracker state={running} pinned />);

    expect(screen.getByRole('list')).toHaveClass('pinned');
  });

  it('still makes sense when the phase names are not known', () => {
    render(<PhaseTracker state={{ ...running, names: undefined }} />);

    expect(steps()).toEqual(['done: Phase 1: Phase 1', 'current: Phase 2: Refactor', 'todo: Phase 3: Phase 3']);
    expect(phaseSummary(running)).toBe('Workflow Ship it: phase 2 of 3, Refactor');
  });
});
