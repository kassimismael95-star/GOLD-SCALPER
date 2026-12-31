
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import App from './App.tsx';
import './index.css';

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>
);

const capacitorBridge = (
  window as Window & {
    Capacitor?: {
      isNativePlatform?: () => boolean;
    };
  }
).Capacitor;

const isNativeCapacitorApp =
  window.location.protocol === 'capacitor:' ||
  (window.location.hostname === 'localhost' && import.meta.env.PROD) ||
  (
    typeof capacitorBridge?.isNativePlatform === 'function' &&
    capacitorBridge.isNativePlatform()
  );

if (
  !isNativeCapacitorApp &&
  'serviceWorker' in navigator &&
  import.meta.env.PROD
) {
  let refreshing = false;
  let updatePromptVisible = false;
  let updateInProgress = false;

  let activeRegistration: ServiceWorkerRegistration | null = null;

  // Remember whether an existing worker was already controlling
  // this page. Avoid unnecessary reloads on the first installation.
  let hadController = Boolean(navigator.serviceWorker.controller);

  let updatePrompt: HTMLDivElement | null = null;

  const removeUpdatePrompt = () => {
    if (updatePrompt) {
      updatePrompt.remove();
      updatePrompt = null;
    }

    updatePromptVisible = false;
  };

  const showUpdatePrompt = (
    registration: ServiceWorkerRegistration
  ) => {
    if (
      updatePromptVisible ||
      updateInProgress ||
      !registration.waiting
    ) {
      return;
    }

    updatePromptVisible = true;

    const overlay = document.createElement('div');
    overlay.id = 'gold-mobile-update-overlay';

    Object.assign(overlay.style, {
      position: 'fixed',
      inset: '0',
      zIndex: '2147483647',
      display: 'flex',
      alignItems: 'flex-end',
      justifyContent: 'center',
      padding: '20px',
      paddingBottom: 'max(20px, env(safe-area-inset-bottom))',
      background: 'rgba(3, 7, 12, 0.68)',
      backdropFilter: 'blur(7px)',
      WebkitBackdropFilter: 'blur(7px)',
      fontFamily: 'Arial, Helvetica, sans-serif',
    });

    const panel = document.createElement('div');

    Object.assign(panel.style, {
      width: '100%',
      maxWidth: '430px',
      boxSizing: 'border-box',
      padding: '25px',
      borderRadius: '19px',
      border: '1px solid rgba(211, 173, 91, 0.45)',
      background: '#111821',
      color: '#F5F5F2',
      boxShadow: '0 18px 55px rgba(0, 0, 0, 0.48)',
    });

    const brand = document.createElement('div');
    brand.textContent = 'GOLD MOBILE EA';

    Object.assign(brand.style, {
      color: '#D7B66C',
      fontSize: '12px',
      fontWeight: '800',
      letterSpacing: '2px',
      marginBottom: '15px',
    });

    const heading = document.createElement('div');
    heading.textContent = 'New version available';

    Object.assign(heading.style, {
      fontSize: '21px',
      fontWeight: '700',
      lineHeight: '1.35',
      marginBottom: '10px',
    });

    const description = document.createElement('div');
    description.textContent =
      'A new version of GOLD MOBILE EA is ready. Update now to load the latest improvements and branding.';

    Object.assign(description.style, {
      color: '#B8C0CA',
      fontSize: '14px',
      lineHeight: '1.65',
      marginBottom: '22px',
    });

    const updateButton = document.createElement('button');
    updateButton.type = 'button';
    updateButton.textContent = 'Update Now';

    Object.assign(updateButton.style, {
      width: '100%',
      minHeight: '48px',
      border: '0',
      borderRadius: '10px',
      background: '#D7B66C',
      color: '#171717',
      fontSize: '14px',
      fontWeight: '800',
      cursor: 'pointer',
      marginBottom: '10px',
    });

    const laterButton = document.createElement('button');
    laterButton.type = 'button';
    laterButton.textContent = 'Update Later';

    Object.assign(laterButton.style, {
      width: '100%',
      minHeight: '44px',
      border: '1px solid #394452',
      borderRadius: '10px',
      background: 'transparent',
      color: '#D5DAE0',
      fontSize: '14px',
      fontWeight: '600',
      cursor: 'pointer',
    });

    updateButton.addEventListener('click', () => {
      const waitingWorker = registration.waiting;

      if (!waitingWorker) {
        removeUpdatePrompt();
        void registration.update();
        return;
      }

      updateInProgress = true;
      updateButton.disabled = true;
      laterButton.disabled = true;
      updateButton.textContent = 'Updating...';

      updateButton.style.opacity = '0.75';
      updateButton.style.cursor = 'wait';
      laterButton.style.opacity = '0.5';

      waitingWorker.postMessage({
        type: 'SKIP_WAITING',
      });
    });

    laterButton.addEventListener('click', () => {
      removeUpdatePrompt();
    });

    panel.appendChild(brand);
    panel.appendChild(heading);
    panel.appendChild(description);
    panel.appendChild(updateButton);
    panel.appendChild(laterButton);

    overlay.appendChild(panel);
    document.body.appendChild(overlay);

    updatePrompt = overlay;
  };

  const checkForWaitingUpdate = (
    registration: ServiceWorkerRegistration
  ) => {
    if (registration.waiting) {
      showUpdatePrompt(registration);
    }
  };

  navigator.serviceWorker.addEventListener(
    'controllerchange',
    () => {
      if (!hadController) {
        hadController = true;
        return;
      }

      if (refreshing) return;

      refreshing = true;
      window.location.reload();
    }
  );

  window.addEventListener('load', () => {
    void navigator.serviceWorker
      .register('/service-worker.js', {
        scope: '/',
        updateViaCache: 'none',
      })
      .then((registration) => {
        activeRegistration = registration;

        console.log(
          'GOLD MOBILE EA service worker registered.'
        );

        // Check for an update that was already waiting.
        checkForWaitingUpdate(registration);

        registration.addEventListener(
          'updatefound',
          () => {
            const installingWorker =
              registration.installing;

            if (!installingWorker) return;

            installingWorker.addEventListener(
              'statechange',
              () => {
                if (
                  installingWorker.state === 'installed' &&
                  navigator.serviceWorker.controller
                ) {
                  checkForWaitingUpdate(registration);
                }
              }
            );
          }
        );

        // Check immediately after registration.
        void registration.update();

        // Continue checking periodically.
        window.setInterval(() => {
          void registration.update();
          checkForWaitingUpdate(registration);
        }, 60 * 60 * 1000);

        // Check again when the user returns to the app.
        document.addEventListener(
          'visibilitychange',
          () => {
            if (document.visibilityState === 'visible') {
              void registration.update();
              checkForWaitingUpdate(registration);
            }
          }
        );

        window.addEventListener('focus', () => {
          void registration.update();
          checkForWaitingUpdate(registration);
        });
      })
      .catch((error) => {
        console.error(
          'GOLD MOBILE EA service worker registration failed:',
          error
        );
      });
  });
}
