import { Component, type ReactNode } from 'react';

// A heavy part of the page is fetched only when it is first needed. If it cannot be fetched, the page says so in its
// place and everything else carries on working
export default class LoadGuard extends Component<{ children: ReactNode; message: string }, { failed: boolean }> {
    state = { failed: false };

    static getDerivedStateFromError() {
        return { failed: true };
    }

    render() {
        if (!this.state.failed) return this.props.children;

        return <div className="editEmpty" role="alert">{this.props.message}</div>;
    }
}
