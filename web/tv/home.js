// Start the first shelf request before the rest of the app loads.
(() => {
  const stop = window.AbortController ? new AbortController() : null;
  const answer = fetch('/api/tv/home?tab=home&limit=4&offset=0', {
    headers: {Accept: 'application/json'}, signal: stop?.signal,
  }).catch(() => {});
  window.spectreHome = {stop, answer};
})();
// An Android television counts 960 points across. The page is drawn for 1920, as on the other televisions.
if (window.spectreAndroidApp) document.querySelector('meta[name="viewport"]').setAttribute('content', 'width=1920');
