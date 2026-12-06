
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import App from './App.tsx';
import './index.css';

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>
);

if ('serviceWorker' in navigator && import.meta.env.PROD) {
  let refreshing = false;

  navigator.serviceWorker.addEventListener('controllerchange', () => {
    if (refreshing) return;

    refreshing = true;
    window.location.reload();
  });

  window.addEventListener('load', () => {
    void navigator.serviceWorker
      .register('/service-worker.js', {
        scope: '/',
        updateViaCache: 'none',
      })
      .then((registration) => {
        console.log('GOLD MOBILE EA service worker registered.');

        void registration.update();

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
