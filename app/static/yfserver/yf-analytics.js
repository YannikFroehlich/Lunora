/* Google Analytics 4, erst nach Einwilligung (§ 25 TDDDG): vorher geht keine Anfrage an Google.
   <script src=".../yf-analytics.js" data-id="G-XXXXXXXXXX" data-privacy="/datenschutz/" defer></script>
   Apps mit persönlichen Adressen oder Titeln: data-path="/seitenname" ersetzt beides, Google sieht nur diesen Namen.
   Widerruf: <button type="button" data-yf-consent>Cookie-Einstellungen</button>, öffnet den Hinweis erneut.
   Die Wahl gilt 180 Tage und auf allen *.yfserver.de-Seiten (Cookie "yf-consent"). Sprache: <html lang>.
   Auf anderen Hosts (Vorschau, localhost, *-dev) läuft nichts, außer mit einer Test-ID "G-TEST…".
   Single-Page-Apps: data-spa statt data-path. Google sieht nur den ersten Teil der Adresse ("/u" statt "/u/name"), jeder
   Seitenwechsel zählt. Braucht die Navigation API, ohne sie läuft nichts.
   Zugangsdaten im localStorage könnte das Google-Skript lesen. Deshalb dort nie laden:
   data-skip="^schlüssel$" (Regex): solange ein passender localStorage-Eintrag existiert, also für Angemeldete.
   data-off="^/(anmelden|konto)" (Regex, nur mit data-spa): auf diesen Adressen. Ist Google beim Wechsel dorthin schon
   geladen, lädt die Seite neu, damit das Skript weg ist. Jede Adresse mit Anmeldeformular gehört hinein. */
(() => {
  const { id, privacy, path, spa, skip, off } = document.currentScript.dataset;
  const live = /(^|\.)yfserver\.de$/.test(location.hostname) && !location.hostname.includes('-dev.');
  if (!id || (!live && !id.startsWith('G-TEST'))) return;
  if (spa !== undefined && !window.navigation) return;
  const DAYS180 = 180 * 86400;
  const T = document.documentElement.lang.startsWith('de') ? {
    title: 'Statistik erlauben?',
    text: 'Mit deiner Einwilligung misst Google Analytics, welche Seiten besucht werden. Dabei werden Cookies gesetzt und Daten an Google übertragen, auch in die USA. Die Wahl gilt für die yfserver.de-Seiten und lässt sich in der Fußzeile jederzeit ändern.',
    more: 'Datenschutz', no: 'Ablehnen', yes: 'Erlauben',
  } : {
    title: 'Allow statistics?',
    text: 'With your consent, Google Analytics measures which pages are visited. This sets cookies and transfers data to Google, including to the USA. Your choice applies to the yfserver.de sites and can be changed in the footer at any time.',
    more: 'Privacy', no: 'Decline', yes: 'Allow',
  };
  const domain = live ? '; domain=yfserver.de' : '';
  const setCookie = (name, value, age) => { document.cookie = `${name}=${value}; path=/; max-age=${age}; SameSite=Lax${live ? '; Secure' : ''}${domain}`; };
  const choice = () => document.cookie.match(/(?:^|; )yf-consent=(granted|denied)/)?.[1];

  const page = () => (spa === undefined ? path : `/${location.pathname.split('/')[1]}`);
  const pageData = () => ({ page_location: location.origin + page(), page_title: page() });
  // Rückkehr aus Anmelde- und Bestätigungslinks: die Adresse enthält ein Token, das die App gleich speichert.
  const token = () => /[?#&](access_token|refresh_token|token_hash|code)=/.test(location.search + location.hash);
  const blocked = () => (off && new RegExp(off).test(location.pathname))
    || (skip && (token() || Object.keys(localStorage).some((k) => new RegExp(skip).test(k))));

  const start = () => {
    if (blocked()) return;
    window[`ga-disable-${id}`] = false;
    if (window.gtag) return;
    window.dataLayer = [];
    window.gtag = function () { window.dataLayer.push(arguments); };
    gtag('consent', 'default', { analytics_storage: 'granted', ad_storage: 'denied', ad_user_data: 'denied', ad_personalization: 'denied' });
    gtag('js', new Date());
    gtag('config', id, { cookie_expires: DAYS180, cookie_update: false, allow_google_signals: false, allow_ad_personalization_signals: false,
      ...(page() && { ...pageData(), page_referrer: document.referrer.startsWith(location.origin) ? location.origin : document.referrer }) });
    const s = document.createElement('script');
    s.async = true; s.src = `https://www.googletagmanager.com/gtag/js?id=${id}`;
    document.head.append(s);
  };
  const stop = () => {
    window[`ga-disable-${id}`] = true;
    for (const c of document.cookie.split('; ')) if (/^_ga/.test(c)) setCookie(c.split('=')[0], '', 0);
  };

  let box;
  const ask = () => {
    if (box) return;
    box = document.createElement('section');
    box.className = 'yf-consent'; box.setAttribute('aria-label', T.title);
    box.innerHTML = `<b>${T.title}</b><p>${T.text} <a href="${privacy}">${T.more}</a></p>
      <div><button class="yf-btn is-inline" type="button" data-focusable value="denied">${T.no}</button><button class="yf-btn is-inline" type="button" data-focusable value="granted">${T.yes}</button></div>`;
    box.addEventListener('click', (e) => {
      const v = e.target.closest('button')?.value;
      if (!v) return;
      setCookie('yf-consent', v, DAYS180);
      if (v === 'granted') start(); else stop();
      box.remove(); box = null;
    });
    document.body.append(box);
  };

  const run = () => { if (choice() === 'granted') start(); else if (!choice() && !blocked()) ask(); };
  run();
  if (spa !== undefined) {
    let last = location.pathname;
    navigation.addEventListener('currententrychange', () => {
      if (location.pathname === last) return;
      last = location.pathname;
      if (window.gtag && blocked()) location.reload();
      else if (window.gtag && choice() === 'granted') gtag('event', 'page_view', pageData());
      else run();
    });
  }
  document.addEventListener('click', (e) => {
    if (!e.target.closest('[data-yf-consent]')) return;
    ask(); box.querySelector('button').focus();
  });
})();
