// A page that throws, or whose chunk a deploy removed, fails on its own: the
// sidebar and header stay, and another page still opens.

import { Component, type ReactNode } from "react";
import { ErrorAlert } from "@/components/page";
import { PageFrame } from "@/shell/Page";

export class PageBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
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
