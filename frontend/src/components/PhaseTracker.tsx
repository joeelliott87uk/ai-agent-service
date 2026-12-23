import { useEffect, useRef } from 'react';
import { Check } from 'lucide-react';
import type { WorkflowState } from '../api';

// Where a run is in its workflow, at a glance: the phases done, the one in hand, and the ones still to come
export function phaseSummary(state: WorkflowState) {
    return state.finished
        ? `Workflow ${state.name}: all ${state.phases} phases complete`
        : `Workflow ${state.name}: phase ${state.phase + 1} of ${state.phases}, ${state.current}`;
}

export default function PhaseTracker({ state, pinned = false }: { state: WorkflowState; pinned?: boolean }) {
    const names = state.names ?? Array.from({ length: state.phases }, (_, i) => (i === state.phase && state.current ? state.current : `Phase ${i + 1}`));

    const current = useRef<HTMLLIElement>(null);

    // The phases stay on one line however many there are, and the one in hand is kept in view
    useEffect(() => {
        current.current?.scrollIntoView?.({ block: 'nearest', inline: 'center' });
    }, [state.phase]);

    return (
        <ol className={`phaseTracker ${pinned ? 'pinned' : ''}`} data-testid="workflowState" aria-label={phaseSummary(state)}>
            {names.map((name, index) => {
                const status = index < state.phase ? 'done' : index === state.phase ? 'current' : 'todo';

                return (
                    <li key={index} ref={status === 'current' ? current : undefined} className={`phaseStep ${status}`} title={name} aria-current={status === 'current' ? 'step' : undefined}>
                        <span className="phaseMark">{status === 'done' && <Check size={11} strokeWidth={3} />}</span>
                        <span className="phaseName">Phase {index + 1}: {name}</span>
                    </li>
                );
            })}
        </ol>
    );
}
