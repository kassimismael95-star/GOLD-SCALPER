
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import App from './App.tsx';
import './index.css';

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>
);

// Register the service worker only once, in production.
if ('serviceWorker' in navigator && import.meta.env.PROD) {
  window.addEventListener('load', () => {
    void navigator.serviceWorker
      .register('/service-worker.js', {
        scope: '/',
        updateViaCache: 'none',
      })
      .then((registration) => {
        console.log('GOLD MOBILE EA service worker registered.');

        // Check whether a newer website version is available.
        void registration.update();

        // Check periodically while the app remains open.
        window.setInterval(() => {
          void registration.update();
        }, 60 * 60 * 1000);
      })
      .catch((error) => {
        console.error(
          'GOLD MOBILE EA service worker registration failed:',
          error
        );
      });
  });
}
