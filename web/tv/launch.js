if (window.createSpectreIntro && !matchMedia('(prefers-reduced-motion: reduce)').matches) {
  window.spectreIntro = window.createSpectreIntro(document.getElementById('launch'), () => window.spectreIntro.finish());
}
