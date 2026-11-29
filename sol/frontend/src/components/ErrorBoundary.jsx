import { Component } from 'react';

export default class ErrorBoundary extends Component {
  constructor(props) {
    super(props);
    this.state = { hasError: false, errorMessage: '' };
  }

  static getDerivedStateFromError(error) {
    return { hasError: true, errorMessage: error?.message || 'Unexpected rendering error' };
  }

  render() {
    if (this.state.hasError) {
      return (
        <section className="panel" style={{ padding: 28, textAlign: 'center', margin: '12px 0' }}>
          <div style={{ fontSize: 28, marginBottom: 8 }}>⚠️</div>
          <h2 className="panel-title" style={{ fontSize: 17 }}>Something went wrong on this screen</h2>
          <p style={{ fontSize: 13, color: 'var(--ink-secondary)', margin: '8px auto 16px', maxWidth: 420 }}>
            {this.state.errorMessage}
          </p>
          <div style={{ display: 'flex', gap: 10, justifyContent: 'center', flexWrap: 'wrap' }}>
            <button
              type="button"
              className="btn btn-primary btn-sm"
              onClick={() => this.setState({ hasError: false, errorMessage: '' })}
            >
              Try Again
            </button>
            {this.props.onGoHome && (
              <button
                type="button"
                className="btn btn-subtle btn-sm"
                onClick={() => {
                  this.setState({ hasError: false, errorMessage: '' });
                  this.props.onGoHome();
                }}
              >
                Back to Home
              </button>
            )}
          </div>
        </section>
      );
    }
    return this.props.children;
  }
}
