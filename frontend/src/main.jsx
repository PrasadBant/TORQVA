import React from 'react';
import ReactDOM from 'react-dom/client';
import TorqvaApp from './app/TorqvaApp.jsx';
import './index.css';

// The last resort, for an error outside the pages (each page has its own boundary). No error text or stack is shown: it goes to the console.
class ErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { hasError: false };
  }
  static getDerivedStateFromError() {
    return { hasError: true };
  }
  componentDidCatch(error, errorInfo) {
    console.error('TORQVA Uncaught UI Error:', error, errorInfo);
  }
  render() {
    if (this.state.hasError) {
      return (
        <main className="tq-fatal">
          <div role="alert">
            <h1>TORQVA could not show this screen</h1>
            <p>Part of the interface could not be loaded or drawn. Check that the server is running, then reload.
              Reloading does not send anything to the motor.</p>
            <button type="button" className="tq-btn tq-primary" onClick={() => window.location.reload()}>Reload TORQVA</button>
          </div>
        </main>
      );
    }
    return this.props.children;
  }
}

ReactDOM.createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <ErrorBoundary>
      <TorqvaApp />
    </ErrorBoundary>
  </React.StrictMode>,
);
