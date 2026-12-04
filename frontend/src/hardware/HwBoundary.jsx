// A fault inside one Hardware Manager tab is contained to that tab: the page, the navigation and the other tabs keep working.
import React from 'react';

export class HwBoundary extends React.Component {
  constructor(props) { super(props); this.state = { error: null }; }
  static getDerivedStateFromError(error) { return { error }; }
  componentDidCatch(error) { try { console.error('Hardware Manager tab failed:', error); } catch { /* console unavailable */ } }
  componentDidUpdate(prev) { if (this.state.error && prev.resetKey !== this.props.resetKey) this.setState({ error: null }); }
  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="tq-callout crit" role="alert" data-testid="hw-boundary">
        <strong>This section could not be drawn.</strong> {String(this.state.error?.message || this.state.error)}
        <p className="tq-small"><button type="button" className="tq-btn tq-small" onClick={() => this.setState({ error: null })}>Try again</button></p>
      </div>);
  }
}
