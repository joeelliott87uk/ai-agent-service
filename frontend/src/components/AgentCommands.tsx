import { useEffect, useRef, useState } from 'react';
import { getJobSteps, type JobStep, type ProjectJob } from '../api';

const WATCH_MS = 2000;  // how often a job that is working is asked what it has run

type Ran = Extract<JobStep, { kind: 'tool' }>;

// A step that ran a command is one that was given a command to run, whatever the tool is called
function command(step: JobStep): step is Ran {
    return step.kind === 'tool' && typeof step.arguments.command === 'string';
}

// The commands an agent runs in a job, as they run, with what each printed. It is read only: the agent's commands run
// in its own place, not in the owner's terminals, and this is where they are watched
export default function AgentCommands({ projectId, job }: { projectId: string; job: ProjectJob }) {
    const [steps, setSteps] = useState<Ran[] | null>(null);
    const end = useRef<HTMLDivElement>(null);

    useEffect(() => {
        let wanted = true;
        const look = () => getJobSteps(projectId, job.id).then(found => { if (wanted) setSteps(found.filter(command)); }).catch(() => {});

        setSteps(null);
        look();

        const timer = job.working ? setInterval(() => { if (!document.hidden) look(); }, WATCH_MS) : undefined;

        return () => {
            wanted = false;
            clearInterval(timer);
        };
    }, [projectId, job.id, job.working]);

    const count = steps?.length ?? 0;
    const last = steps?.[count - 1]?.result?.length ?? 0;

    useEffect(() => { end.current?.scrollIntoView?.({ block: 'end' }); }, [count, last]);

    return (
        <div className="agentCommands" role="log" aria-label={`Commands ${job.agent} ran`}>
            <div className="agentCommandsHead">{job.agent}: {job.goal}</div>
            {steps?.map(step => (
                <div key={step.id} className="agentCommand">
                    <div className="agentCommandLine">
                        <span className="agentPrompt">$</span>
                        <code>{String(step.arguments.command)}</code>
                        <span className={`agentCommandState ${step.status}`}>{step.status === 'running' ? 'running' : step.note ?? (step.status === 'failed' ? 'failed' : '')}</span>
                    </div>
                    {step.result && <pre>{step.result}{step.cut ? '\n…' : ''}</pre>}
                </div>
            ))}
            {steps !== null && count === 0 && <div className="ideSoon">{job.working ? `${job.agent} has not run a command yet.` : `${job.agent} ran no commands in this job.`}</div>}
            <div ref={end} />
        </div>
    );
}
