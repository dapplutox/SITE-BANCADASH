// Preferências de cookies e diálogo de privacidade do ARBIX.
// Não toca em autenticação, sessão nem nos dados do painel.
(() => {
  const KEY = 'arbix-cookie-consent';
  const banner = document.getElementById('cookie-banner');
  if (!banner) return;
  const options = document.getElementById('cookie-options');
  const customize = document.getElementById('cookie-customize');
  const analytics = document.getElementById('cookie-analytics');

  const read = () => {
    try { return JSON.parse(localStorage.getItem(KEY)); } catch { return null; }
  };
  const show = (expanded) => {
    analytics.checked = read()?.analytics === true;
    options.hidden = !expanded;
    customize.setAttribute('aria-expanded', String(expanded));
    banner.hidden = false;
  };
  const save = (allowed) => {
    // Scripts opcionais, se um dia existirem, devem consultar este valor antes de carregar.
    try { localStorage.setItem(KEY, JSON.stringify({ analytics: allowed, at: new Date().toISOString() })); } catch {}
    banner.hidden = true;
  };

  document.getElementById('cookie-accept').addEventListener('click', () => save(true));
  document.getElementById('cookie-reject').addEventListener('click', () => save(false));
  document.getElementById('cookie-save').addEventListener('click', () => save(analytics.checked));
  customize.addEventListener('click', () => show(options.hidden));
  for (const button of document.querySelectorAll('[data-cookie-preferences]')) {
    button.addEventListener('click', () => {
      document.getElementById('privacy-dialog')?.close();
      show(true);
      analytics.focus();
    });
  }
  if (!read()) show(false);

  const dialog = document.getElementById('privacy-dialog');
  document.getElementById('privacy-open')?.addEventListener('click', () => dialog.showModal());
  document.getElementById('privacy-close')?.addEventListener('click', () => dialog.close());
})();
