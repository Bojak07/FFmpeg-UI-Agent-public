import { Component } from 'react';
import type { ErrorInfo, ReactNode } from 'react';

interface ErrorBoundaryProps {
  children: ReactNode;
  /** Vilket spår/del boundaryn skyddar — visas i logg och fallback */
  label?: string;
}

interface ErrorBoundaryState {
  hasError: boolean;
}

/**
 * Fångar render-/effekt-fel i barn-trädet (t.ex. WaveSurfer) så att ett trasigt
 * spår inte tar ner hela sidan till en vit sida. Resten av appen lever kvar.
 */
export class ErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  state: ErrorBoundaryState = { hasError: false };

  static getDerivedStateFromError(): ErrorBoundaryState {
    return { hasError: true };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error(
      `[ErrorBoundary]${this.props.label ? ` ${this.props.label}` : ''}:`,
      error,
      info.componentStack,
    );
  }

  render() {
    if (this.state.hasError) {
      return (
        <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-6 text-center">
          <p className="text-sm font-medium text-rose-700">
            Något gick fel i vågformen{this.props.label ? ` (${this.props.label})` : ''}.
          </p>
          <p className="mt-1 text-xs text-rose-500">
            Resten av sidan påverkas inte — detaljer finns i webbläsarens konsol.
          </p>
          <button
            onClick={() => this.setState({ hasError: false })}
            className="mt-3 px-3 py-1.5 text-xs font-medium rounded-lg bg-rose-600 text-white hover:bg-rose-700 transition-colors"
          >
            Försök igen
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}