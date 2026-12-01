// A page that throws, or whose chunk a deploy removed, fails on its own: the
// sidebar and header stay, and another page still opens.

import { Component, type ReactNode } from "react";
import { ErrorAlert } from "@/components/page";
import { PageFrame } from "@/shell/Page";

type Props = { pathname: string; children: ReactNode };
type State = { failed: boolean; pathname: string };

export class PageBoundary extends Component<Props, State> {
  state: State = { failed: false, pathname: this.props.pathname };

  static getDerivedStateFromProps(props: Props, state: State): Partial<State> | null {
    return props.pathname === state.pathname ? null : { failed: false, pathname: props.pathname };
  }

  static getDerivedStateFromError(): Partial<State> {
    return { failed: true };
  }

  render() {
    if (!this.state.failed) return this.props.children;
    return (
      <PageFrame>
        <ErrorAlert onRetry={() => window.location.reload()}>This page failed to load.</ErrorAlert>
      </PageFrame>
    );
  }
}
