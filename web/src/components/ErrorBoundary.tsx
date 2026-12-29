import { Component, type ErrorInfo, type ReactNode } from "react";
import { ErrorPanel } from "./StateViews";

interface ErrorBoundaryProps {
  children: ReactNode;
}

interface ErrorBoundaryState {
  error: Error | null;
  info: ErrorInfo | null;
}

export class ErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  readonly state: ErrorBoundaryState = { error: null, info: null };

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return { error, info: null };
  }

  componentDidCatch(_error: Error, errorInfo: ErrorInfo): void {
    this.setState({ info: errorInfo });
  }

  private handleReset = (): void => {
    this.setState({ error: null, info: null });
  };

  render(): ReactNode {
    const { error, info } = this.state;
    const { children } = this.props;

    if (error !== null) {
      const stack = info?.componentStack ?? "";
      return (
        <ErrorPanel
          message={[
            `Render error: ${error.name}: ${error.message}`,
            stack !== "" ? `Component stack:\n${stack}` : null,
          ]
            .filter((line): line is string => line !== null)
            .join("\n")}
          onRetry={this.handleReset}
        />
      );
    }

    return children;
  }
}
