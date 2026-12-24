import { useEffect, useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { getJobSteps, type JobStep, type ProjectJob } from '../api';
import { labelForTool } from './ActivityLine';

const WATCH_MS = 2000;

function given(value: unknown) {
    return typeof value === 'string' ? value : JSON.stringify(value, null, 2);
}

// Everything a job did, in order. Each step opens to show what the agent gave the tool and what came back, whole, so
// that what it read, what it ran and what it saw can be checked and not only trusted
export default function StepsView({ projectId, job }: { projectId: string; job: ProjectJob }) {
    const [steps, setSteps] = useState<JobStep[] | null>(null);
    const [open, setOpen] = useState<string[]>([]);
    const [error, setError] = useState('');

    useEffect(() => {
        let wanted = true;
        const look = () => getJobSteps(projectId, job.id)
            .then(found => { if (wanted) setSteps(found); })
            .catch(problem => { if (wanted) setError(problem instanceof Error ? problem.message : 'Could not load the steps'); });

        look();

        const timer = job.working ? setInterval(() => { if (!document.hidden) look(); }, WATCH_MS) : undefined;

        return () => {
            wanted = false;
            clearInterval(timer);
        };
    }, [projectId, job.id, job.working]);

    function toggle(id: string) {
        setOpen(now => (now.includes(id) ? now.filter(other => other !== id) : [...now, id]));
    }

    return (
        <div className="stepsView">
            <div className="diffBar"><span className="editPath" title={job.goal}>{job.agent}: {job.goal}</span></div>
            {error && <div className="agentError editNote" role="alert">{error}</div>}
            <ol className="stepsList" aria-label="Steps of the job">
                {steps?.map((step, at) => (step.kind === 'say' ? (
                    <li key={`say-${step.seq}`} className="stepSaid">{step.text}</li>
                ) : (
                    <li key={step.id} className="stepTool">
                        <button type="button" className="stepHead" aria-expanded={open.includes(step.id)} aria-label={`Step ${at + 1}: ${labelForTool(step.tool)}${step.detail ? ` ${step.detail}` : ''}${step.status === 'ok' ? '' : `, ${step.note ?? step.status}`}`} onClick={() => toggle(step.id)}>
                            {open.includes(step.id) ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                            <span className="stepNumber">{at + 1}</span>
                            <span className="stepName">{labelForTool(step.tool)}</span>
                            <code className="stepDetail">{step.detail ?? ''}</code>
                            <span className={`agentCommandState ${step.status}`}>{step.status === 'ok' ? '' : step.note ?? step.status}</span>
                        </button>
                        {open.includes(step.id) && (
                            <div className="stepBody">
                                {Object.entries(step.arguments).map(([name, value]) => (
                                    <div key={name} className="stepPart"><div className="stepPartName">{name}</div><pre>{given(value)}</pre></div>
                                ))}
                                <div className="stepPart"><div className="stepPartName">What came back</div><pre>{step.result === null ? 'Nothing yet: it is still running.' : `${step.result}${step.cut ? '\n… the rest is not shown' : ''}`}</pre></div>
                            </div>
                        )}
                    </li>
                )))}
            </ol>
            {steps !== null && steps.length === 0 && <div className="editEmpty">Nothing of this job was saved to show.</div>}
        </div>
    );
}
