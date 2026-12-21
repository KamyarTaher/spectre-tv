(function () {
  'use strict';
  const address = /** @type {HTMLInputElement} */ (document.getElementById('address'));
  const status = document.getElementById('status');
  const connect = document.querySelector('button');
  const key = 'spectre.server';
  let generation = 0;
  let timer;
  function edit() {
    ++generation;
    clearTimeout(timer);
    status.textContent = '';
  }
  function launch() {
    edit();
    const id = generation;
    let url;
    try {
      const raw = address.value.trim();
      url = new URL(raw.includes('://') ? raw : 'http://' + raw);
      if (!/^https?:$/.test(url.protocol) || url.username || url.password || url.search || url.hash ||
          !/^\/(?:tv\/?)?$/.test(url.pathname)) throw Error();
    } catch (_) {
      status.textContent = 'Enter the HTTP or HTTPS address of your server.';
      address.focus();
      return;
    }
    const image = new Image();
    function fail() {
      if (id !== generation) return;
      edit();
      status.textContent = 'Could not reach this server. Check the address and try again.';
      address.focus();
    }
    status.textContent = 'Connecting…';
    timer = setTimeout(fail, 5000);
    image.onload = function () {
      if (id !== generation) return;
      edit();
      try { localStorage.setItem(key, url.origin); } catch (_) {}
      location.replace(url.origin + '/tv/');
    };
    image.onerror = fail;
    image.src = url.origin + '/tv/brand-icon.png?t=' + Date.now();
  }
  document.getElementById('connect').onsubmit = function (event) {
    event.preventDefault();
    launch();
  };
  address.oninput = edit;
  document.addEventListener('keydown', function (e) {
    edit();
    if (e.keyCode === 461 && window.webOSSystem) window.webOSSystem.close?.();
    if (e.key === 'ArrowDown') connect.focus();
    if (e.key === 'ArrowUp') address.focus();
  });
  try { address.value = localStorage.getItem(key) || ''; } catch (_) {}
  if (address.value) {
    connect.focus();
    status.textContent = 'Opening your library. Press any key to edit the server address.';
    timer = setTimeout(launch, 3000);
  } else address.focus();
}());
