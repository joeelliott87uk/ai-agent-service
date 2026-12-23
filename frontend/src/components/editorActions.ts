// Asks the editor that is on screen to do one of its own actions, such as finding in the file. The page's list of
// commands uses it, so that list can offer what the editor can do without loading the editor itself
export const EDITOR_ACTION = 'code-editor-action';

export function askEditor(action: string) {
    window.dispatchEvent(new CustomEvent(EDITOR_ACTION, { detail: action }));
}
