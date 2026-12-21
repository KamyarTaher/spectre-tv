/* Zero-runtime ambient type declarations for Spectre TV (web/tv/*.js). */

interface WebOSSystem {
  close?: () => void;
  platformBack?: () => void;
  activate?: () => void;
  deactivate?: () => void;
  stageReady?: () => void;
  setWindowOrientation?: (orientation: string) => void;
  identifier?: string;
  country?: string;
  deviceInfo?: string;
  launchParams?: string;
}

interface HlsConfig {
  enableWorker?: boolean;
  startPosition?: number;
  liveDurationInfinity?: boolean;
  startFragPrefetch?: boolean;
  lowLatencyMode?: boolean;
  maxBufferLength?: number;
  maxMaxBufferLength?: number;
  backBufferLength?: number;
  maxBufferSize?: number;
  [key: string]: unknown;
}

interface HlsErrorData {
  type?: string;
  details?: string;
  fatal?: boolean;
  response?: {
    code?: number;
    text?: string;
    url?: string;
  };
  [key: string]: unknown;
}

interface HlsInstance {
  on(event: string, listener: (event: string, data: HlsErrorData) => void): void;
  off?(event: string, listener: (event: string, data: HlsErrorData) => void): void;
  loadSource(url: string): void;
  attachMedia(media: HTMLMediaElement): void;
  recoverMediaError?(): void;
  startLoad?(startPosition?: number): void;
  destroy(): void;
}

interface HlsConstructor {
  new (config?: HlsConfig): HlsInstance;
  isSupported(): boolean;
  Events: {
    ERROR: string;
    MANIFEST_PARSED?: string;
    MEDIA_ATTACHED?: string;
    [key: string]: string;
  };
  ErrorTypes?: {
    MEDIA_ERROR?: string;
    NETWORK_ERROR?: string;
    [key: string]: string;
  };
}

interface SpectreMacPlaybackState {
  active: boolean;
  playing: boolean;
  title: string;
  subtitle: string;
}

interface SpectreMacBridge {
  isApp: boolean;
  insetTop: number;
  insetLeft: number;
  fullscreen: boolean;
  setPlayback(state: SpectreMacPlaybackState): void;
  toggleFullscreen(): void;
  switchServer(): void;
  openExternal(url: string): void;
  notifyShutdownDone(): void;
  notifyReady?(): void;
}

interface Window {
  spectrePlayerShutdown?: () => Promise<void>;
  spectreMac?: SpectreMacBridge;
  WebKitPlaybackTargetAvailabilityEvent?: unknown;
  webOSSystem?: WebOSSystem;
  Hls?: HlsConstructor;
}

interface SpectreMediaSpecs {
  resolution?: string;
  width?: number;
  height?: number;
  hdr?: boolean | string;
  video?: string;
  video_codec?: string;
  codec?: string;
  audio?: string;
  audio_codec?: string;
  channels?: number | string;
  runtime?: string | number;
  duration?: number;
}

interface SpectreEpisode {
  id: string;
  play_id?: string;
  season: number;
  episode: number;
  title?: string;
  progress?: {
    position?: number;
    duration?: number;
    ended?: boolean;
    updated?: number;
  } | null;
}

interface SpectreMediaItem {
  id: string;
  play_id: string;
  media_type: 'movie' | 'tv';
  tmdb_id?: number;
  title: string;
  year?: number | null;
  overview?: string;
  backdrop?: string;
  poster?: string;
  count?: number;
  in_watchlist?: boolean;
  position: number;
  duration: number;
  ended: boolean;
  season: number;
  episode: number;
  specs?: SpectreMediaSpecs | string[];
  episodes?: SpectreEpisode[];
  next_episode?: Partial<SpectreMediaItem> & {id?: string; play_id?: string; series_id?: string} | null;
}

interface SpectreSpotlight {
  slug: string;
  revision: string;
  media_type: 'movie' | 'tv';
  tmdb_id: number;
  kicker: string;
  countdown_to?: string;
  audio?: {src: string; gain: number; sample_rate: number; loop_samples: number; origin: string};
  fallback_palette: {base: string; ambient: string; highlight: string};
}

interface SpectreSpotlightTarget {
  root: HTMLElement;
  overRoot?: HTMLElement;
  heroEl: HTMLElement;
  overEl?: HTMLElement;
  surface?: 'home' | 'detail';
  item: SpectreMediaItem;
  manifest: SpectreSpotlight;
}

interface SpectreSpotlightMount extends SpectreSpotlightTarget {
  isTV: boolean;
  isMobile: boolean;
  reducedMotion: boolean;
  autoplay: boolean;
  prewarm?: boolean;
  onMute(muted: boolean, failed?: boolean): void;
  sharedAudio?: boolean;
}

interface SpectreSpotlightController {
  pause(fadeSeconds?: number): void;
  resume(soundEnabled?: boolean): void;
  interact?(now: number): void;
  retarget?(target: SpectreSpotlightTarget): boolean;
  dispose(): void;
  setMuted?(muted: boolean): void;
  setFocus?(x: number, y: number): void;
}

interface SpectreSpotlightLayer {
  update(style: {transform?: string; opacity?: number}): void;
}

interface SpectreSpotlightSize {
  width: number;
  height: number;
  dpr: number;
  maxFps: number;
}

interface SpectreSpotlightContext extends SpectreSpotlightSize {
  root: {layer(name: string, options?: {over?: boolean} | SpectreSpotlightLayer): SpectreSpotlightLayer};
  heroEl: SpectreSpotlightSize;
  canvas: OffscreenCanvas;
  overCanvas: OffscreenCanvas | null;
  overSize: SpectreSpotlightSize | null;
  surface: 'home' | 'detail';
  pointer: {x: number; y: number};
  manifest: SpectreSpotlight;
  item: SpectreMediaItem;
  signal: AbortSignal;
  isTV: boolean;
  webos: boolean;
  isMobile: boolean;
  reducedMotion: boolean;
  audio: {muted: boolean};
  asset(name: string): string;
  onFrame(callback: (time: number, delta: number) => void): void;
  onResize(callback: (size: SpectreSpotlightSize, overSize: SpectreSpotlightSize | null) => void): void;
}
