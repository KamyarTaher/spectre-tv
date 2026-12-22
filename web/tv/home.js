// Start the first shelf request before the rest of the app loads.
(() => {
  const stop = window.AbortController ? new AbortController() : null;
  const answer = fetch('/api/tv/home?tab=home&limit=4&offset=0', {
    headers: {Accept: 'application/json'}, signal: stop?.signal,
  }).catch(() => {});
  window.spectreHome = {stop, answer};
})();
