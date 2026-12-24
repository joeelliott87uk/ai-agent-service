import { CircleAlert, Info, TriangleAlert } from 'lucide-react';
import type { IntelLanguage, Problem } from '../api';
import { byFile, summary } from '../intel';

type ProblemsViewProps = {
    problems: Problem[];
    missing: IntelLanguage[];  // languages in use here whose server is not on this computer
    onOpen: (path: string, line: number) => void;
    onInstall: (language: string) => void;
};

const ICONS = { error: CircleAlert, warning: TriangleAlert, info: Info, hint: Info };

// Everything the language servers say is wrong in the project, file by file. A row opens its file at that line
export default function ProblemsView({ problems, missing, onOpen, onInstall }: ProblemsViewProps) {
    return (
        <div className="problemsView" role="region" aria-label="Problems">
            {missing.map(language => (
                <div key={language.id} className="problemsMissing" role="status">
                    <span>{language.title} is not being checked: its language server is not on this computer.{language.install ? <> Install runs <code>{language.install}</code> in a terminal here.</> : ''}</span>
                    {language.install && <button type="button" className="secondaryButton" onClick={() => onInstall(language.id)}>Install</button>}
                </div>
            ))}
            {problems.length === 0 && <div className="ideSoon">{missing.length ? 'Nothing else to show.' : 'No problems found in the files you have open.'}</div>}
            {byFile(problems).map(group => (
                <section key={group.path} aria-label={group.path}>
                    <h4 className="problemsFile">{group.path}<span className="problemsCount">{summary(group.problems)}</span></h4>
                    <ul className="problemsList">
                        {group.problems.map((problem, at) => {
                            const Icon = ICONS[problem.kind];

                            return (
                                <li key={`${problem.line}-${problem.column}-${at}`}>
                                    <button type="button" className={`problemRow ${problem.kind}`} title={problem.message} onClick={() => onOpen(problem.path, problem.line)}>
                                        <Icon size={14} aria-label={problem.kind} />
                                        <span className="problemText">{problem.message}</span>
                                        <span className="problemFrom">{[problem.source, problem.code].filter(Boolean).join(' ')}</span>
                                        <span className="problemPlace">Ln {problem.line}, Col {problem.column}</span>
                                    </button>
                                </li>
                            );
                        })}
                    </ul>
                </section>
            ))}
        </div>
    );
}
