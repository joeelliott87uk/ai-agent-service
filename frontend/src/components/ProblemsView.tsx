import { CircleAlert, Info, TriangleAlert } from 'lucide-react';
import type { IntelLanguage, Problem } from '../api';
import { byFile, summary } from '../intel';

type ProblemsViewProps = {
    problems: Problem[];
    missing: IntelLanguage[];  // languages in use here whose server is not on this computer
    onOpen: (path: string, line: number) => void;
    onInstall: (language: string) => void;
    onAsk?: ((problems: Problem[]) => void) | null;  // hands problems to an agent to fix. None when the project has no agent
    title?: string;  // what the list is of, when it is not problems
    empty?: string;
};

const ICONS = { error: CircleAlert, warning: TriangleAlert, info: Info, hint: Info };

// Everything the language servers say is wrong in the project, file by file. A row opens its file at that line
export default function ProblemsView({ problems, missing, onOpen, onInstall, onAsk = null, title = 'Problems', empty = 'No problems found in the files you have open.' }: ProblemsViewProps) {
    return (
        <div className="problemsView" role="region" aria-label={title}>
            {missing.map(language => (
                <div key={language.id} className="problemsMissing" role="status">
                    <span>{language.title} is not being checked: its language server is not on this computer.{language.install ? <> Install runs <code>{language.install}</code> in a terminal here.</> : ''}</span>
                    {language.install && <button type="button" className="secondaryButton" onClick={() => onInstall(language.id)}>Install</button>}
                </div>
            ))}
            {problems.length === 0 && <div className="ideSoon">{missing.length ? 'Nothing else to show.' : empty}</div>}
            {byFile(problems).map(group => (
                <section key={group.path} aria-label={group.path}>
                    <h4 className="problemsFile">
                        {group.path}
                        <span className="problemsCount">{title === 'Problems' ? summary(group.problems) : `${group.problems.length} ${group.problems.length === 1 ? 'place' : 'places'}`}</span>
                        {onAsk && <button type="button" className="linkButton problemsAsk" title="Sends these problems to the agent in the chat, to fix" onClick={() => onAsk(group.problems)}>Ask the agent to fix {group.problems.length === 1 ? 'it' : `all ${group.problems.length}`}</button>}
                    </h4>
                    <ul className="problemsList">
                        {group.problems.map((problem, at) => {
                            const Icon = ICONS[problem.kind];

                            return (
                                <li key={`${problem.line}-${problem.column}-${at}`} className="problemLine">
                                    <button type="button" className={`problemRow ${problem.kind}`} title={problem.message} onClick={() => onOpen(problem.path, problem.line)}>
                                        <Icon size={14} aria-label={problem.kind} />
                                        <span className="problemText">{problem.message}</span>
                                        <span className="problemFrom">{[problem.source, problem.code].filter(Boolean).join(' ')}</span>
                                        <span className="problemPlace">Ln {problem.line}, Col {problem.column}</span>
                                    </button>
                                    {onAsk && <button type="button" className="linkButton problemsAsk" aria-label={`Ask the agent to fix: ${problem.message}`} title="Sends this problem to the agent in the chat, to fix. To fix it yourself, click the row and use the lightbulb or Ctrl+. on the underlined code" onClick={() => onAsk([problem])}>Ask agent</button>}
                                </li>
                            );
                        })}
                    </ul>
                </section>
            ))}
        </div>
    );
}
