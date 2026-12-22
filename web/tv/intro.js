/* One media clock for Dolby Bloom. Only the live catalogue reveal runs in the page.
   Runs right after #launch: a television just switched on needs a second or two for the other scripts. */
window.createSpectreIntro = function (launch, finish) {
  'use strict';
  const video = document.createElement('video');
  video.playsInline = true;
  video.preload = 'auto';
  video.volume = .85;
  try { video.muted = localStorage.getItem('spectre_intro_sound') === '0'; } catch (_) {}

  let ready = false, shown = false, released = false, disposed = false;
  let frame, warmup, watchdog, fade;
  let buffering = false, lastProgress = 0;

  function release() {
    if (released) return;
    released = true;
    clearTimeout(warmup);
    clearTimeout(watchdog);
    if (frame != null) video.cancelVideoFrameCallback?.(frame);
    video.onplaying = video.onwaiting = video.ontimeupdate = video.onended = video.onerror = null;
    // Removing the DOM node alone can leave the webOS decoder occupied.
    video.pause();
    video.removeAttribute('src');
    video.load();
    video.remove();
  }

  function dispose() {
    disposed = true;
    release();
    fade?.cancel();
  }

  function fallback() {
    if (disposed) return;
    release();
    launch.classList.remove('projecting', 'holding');
    fade?.cancel();
    fade = null;
    if (!ready) return;
    document.body.classList.remove('booting');
    fade = launch.animate([{opacity: 1, transform: 'scale(1)'}, {opacity: 0, transform: 'scale(1.12)'}],
      {duration: 420, easing: 'ease-in', fill: 'forwards'});
    fade.onfinish = finish;
  }

  function reveal() {
    if (!ready || disposed || fade) return;
    if (released) return fallback();
    if (!shown || buffering) return;
    // Give Home time to paint. A delayed catalogue gets its own
    // short dissolve over the last frame, without pausing or replaying audio.
    const now = video.currentTime * 1000;
    if (now < 2800) {
      clearTimeout(warmup);
      warmup = setTimeout(reveal, 2800 - now);
      return;
    }
    document.body.classList.remove('booting');
    const delay = Math.max(350, 3210 - now);
    fade = document.getElementById('app').animate([{opacity: 0}, {opacity: 1}], {
      delay, duration: Math.max(350, 4200 - now - delay),
      easing: 'cubic-bezier(.65,0,.35,1)', fill: 'both',
    });
    fade.onfinish = () => { if (video.ended) finish(); };
  }

  function present(_, metadata) {
    if (released || shown) return;
    // Keep the lossless still for frame zero, even if decoding beat autoplay.
    if (metadata && !(metadata.mediaTime > 0)) {
      frame = video.requestVideoFrameCallback(present);
      return;
    }
    shown = true;
    launch.classList.add('projecting');
    reveal();
  }

  function watch() {
    clearTimeout(watchdog);
    watchdog = setTimeout(fallback, 3000);
  }

  async function play() {
    try {
      await video.play();
    } catch (error) {
      if (released) return;
      if (!video.muted && error?.name === 'NotAllowedError') {
        video.muted = true;
        return play();
      }
      fallback();
    }
  }

  video.onerror = fallback;
  video.onplaying = () => {
    buffering = false;
    watch();
    if (!shown) {
      requestAnimationFrame(function firstFrame() {
        if (released || shown || buffering || video.paused) return;
        if (video.currentTime > 0 && video.readyState >= 2) present();
        else requestAnimationFrame(firstFrame);
      });
    }
    if (fade?.playState === 'paused') fade.play();
    reveal();
  };
  video.onwaiting = () => {
    buffering = true;
    clearTimeout(warmup);
    fade?.pause();
  };
  video.ontimeupdate = () => {
    // Some webOS engines omit video frame callbacks. Require playback to
    // advance before uncovering their video plane.
    if (!shown && !video.paused && video.currentTime > 0 && video.readyState >= 2) present();
    if (!video.ended && video.currentTime > lastProgress) {
      lastProgress = video.currentTime;
      watch();
    }
    // Never leave a full-screen bright red core frozen on a slow connection.
    if (!ready && video.currentTime >= 3.45) launch.classList.add('holding');
  };
  video.onended = () => {
    clearTimeout(watchdog);
    if (!shown) return fallback();
    buffering = false;
    if (fade?.playState === 'paused') fade.play();
    if (fade?.playState === 'finished') finish();
    else reveal();
  };

  launch.prepend(video);
  video.src = '/tv/brand-intro.mp4?v=33';
  if (video.requestVideoFrameCallback) frame = video.requestVideoFrameCallback(present);
  watch();
  play();
  return {
    ready() { ready = true; reveal(); },
    dispose,
  };
};
