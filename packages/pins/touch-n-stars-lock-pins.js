// AstroArch: lock the "PINS" device-settings section of Touch'N'Stars.
//
// On AstroArch the network, services, system, INDI and upgrade settings are already
// configured by the distribution, so users must not change them from the web UI.
// The sidebar entry stays visible (greyed out by aa-lock-pins.css) but cannot be opened.
//
// This guard is the actual lock: it also stops keyboard navigation, links in the simple
// mode and direct visits to /pins, which CSS alone cannot prevent.
import router from '@/router';
import './aa-lock-pins.css';

const LOCKED_PATH = '/pins';

router.beforeEach((to, from) => {
  if (to.path === LOCKED_PATH || to.path.startsWith(`${LOCKED_PATH}/`)) {
    // Stay on the current page; on a direct visit (no previous page) go to the home route.
    return from.matched.length > 0 ? false : '/';
  }
  return true;
});
