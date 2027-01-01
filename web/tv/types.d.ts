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

interface SpectreIntroController {
  ready(): void;
  dispose(): void;
}

interface SpectreApiOptions {
  method?: string;
  body?: unknown;
  timeout?: number;
  retry?: boolean;
  signal?: AbortSignal;
}

interface SpectreApiResponse<T = any> {
  ok: boolean;
  status?: number;
  aborted?: boolean;
  data: T;
}

interface SpectreAudioTrack {
  language?: string;
  ad?: boolean;
  i: number;
  label?: string;
  title?: string;
  codec?: string;
  sub_sel?: number;
  native_default?: boolean;
}

interface SpectreSubTrack {
  language?: string;
  title?: string;
  sdh?: boolean;
  i: number;
  label?: string;
  forced?: boolean;
  picture?: boolean;
}

interface SpectreSegment {
  guess?: boolean;
  start: number;
  end: number;
}

interface SpectreSegments {
  recap?: SpectreSegment;
  intro?: SpectreSegment;
  outro?: SpectreSegment;
  post_credits?: SpectreSegment;
  preview?: SpectreSegment;
  /** Only a known credits interval supplies a seek_from. A tail is unclassified footage. */
  post_credit_scenes?: (SpectreSegment & {seek_from?: number; tail?: boolean})[];
  /** Scenes of an anime that the original story does not have. */
  fillers?: SpectreSegment[];
}

interface SpectreNextEpisode {
  season: number;
  episode: number;
  name?: string;
  ready?: boolean;
  filler?: 'full' | 'half' | null;
}

interface SpectrePlayInfo {
  cut?: string | null;
  mode: string;
  url: string;
  t0: number;
  start: number;
  duration: number;
  variant?: string | number;
  progressive?: boolean;
  random_seek?: boolean;
  native_audio?: boolean;
  local_window?: number[] | null;
  audio_sel: number;
  sub_sel: number;
  subtitle_size?: string;
  sub_url?: string;
  audio: SpectreAudioTrack[];
  /** Soundtracks in the file, those the page does not list included. */
  audio_count?: number;
  subs: SpectreSubTrack[];
  segments?: SpectreSegments;
  next?: SpectreNextEpisode | null;
  filler?: 'full' | 'half' | null;
  /** After a filler episode, the first one that goes on with the story. */
  next_story?: SpectreNextEpisode | null;
}

interface SpectreSeasonSummary {
  season_number: number;
  is_season_ongoing?: boolean;
  is_season_unreleased?: boolean;
  episode_count?: number;
}

interface SpectreCastMember {
  name: string;
  character?: string;
  photo?: string;
}

interface SpectreCut {
  id: string;
  label: string;
  note: string;
  on_disk: boolean;
  selected: boolean;
  names: string[];
}

interface SpectreEpisode {
  episode_number: number;
  name?: string;
  overview?: string;
  still?: string;
  runtime?: number;
  air_date?: string;
  is_aired?: boolean;
  available?: boolean;
  played?: boolean;
  played_pct?: number;
  resume_ticks?: number;
  remaining_min?: number;
  status?: string;
  download_progress?: number;
  play?: { state?: string };
  filler?: 'full' | 'half' | null;
  [key: string]: any;
}

interface SpectreMediaItem {
  id?: number;
  tmdb_id?: number;
  media_type: string;
  title: string;
  original_title?: string;
  year?: number | string;
  imdb_id?: string;
  overview?: string;
  tagline?: string;
  director?: string;
  poster?: string;
  backdrop?: string;
  backdrop_hd?: string;
  logo?: string;
  episode_still?: string;
  genres?: string[];
  genre_ids?: number[];
  vote_average?: number;
  match_score?: number;
  certification?: string;
  runtime?: number;
  seasons_count?: number;
  seasons?: SpectreSeasonSummary[];
  cast?: SpectreCastMember[];
  similar?: SpectreMediaItem[];
  cuts?: SpectreCut[];
  bonus?: boolean;
  available?: boolean;
  in_library?: boolean;
  in_watchlist?: boolean;
  status?: string;
  is_unreleased?: boolean;
  in_theaters?: boolean;
  awaiting_video?: boolean;
  download_progress?: number;
  download_speed?: number;
  download_eta?: number;
  played?: boolean;
  played_pct?: number;
  resume_ticks?: number;
  remaining_min?: number;
  next_up?: boolean;
  has_progress?: boolean;
  season_has_progress?: number[];
  rank?: number;
  reaction?: string;
  trailer_key?: string;
  season_number?: number;
  episode_number?: number;
  episode_label?: string;
  episode_name?: string;
  release_date?: string;
  [key: string]: any;
}

interface SpectreShelfRowData {
  id: string;
  title: string;
  style?: string;
  items: SpectreMediaItem[];
}

interface SpectreCatalog {
  track: HTMLElement;
  shelves: SpectreShelf[];
  mounted: Set<SpectreShelf>;
  index?: number;
}

interface SpectreShelf {
  frame?: HTMLElement | null;
  section: HTMLElement;
  data: SpectreShelfRowData;
  index: number;
  catalog: SpectreCatalog | null;
  first: number;
  track: HTMLElement;
  counter?: HTMLElement;
  columns?: number;
  stride?: number;
  max?: number;
  edge?: number;
  selected?: number;
  snapFrame?: number;
}

interface SpectreClosePayload {
  sid?: string | null;
  client?: string;
  ended: boolean;
  pos?: number;
}

interface SpectreWatchOptions {
  cut?: string;
  season?: number | null;
  episode?: number | null;
  name?: string;
  local?: boolean;
  _autoAdvance?: boolean;
  _closePrev?: SpectreClosePayload;
  [key: string]: any;
}

interface SpectrePlayerSession {
  sid?: string | null;
  body: Record<string, any>;
  item: SpectreMediaItem;
  options: SpectreWatchOptions;
  origin: Element | null;
  opened: number;
  extent: number;
  cues: Array<{ start: number; end: number; value: string; image?: HTMLImageElement; box?: number[] }>;
  play?: SpectrePlayInfo | null;
  started?: boolean;
  loading?: boolean;
  initialized?: boolean;
  switching?: boolean;
  failed?: boolean;
  advancing?: boolean;
  endedExternally?: boolean;
  localWindow?: number[] | null;
  [key: string]: any;
}

interface SpectrePlayerUI {
  api: (path: string, opts?: SpectreApiOptions) => Promise<SpectreApiResponse>;
  linkProbeDelay?: () => number;
  icon: (name: string) => string;
  title?: (root: Element, item: SpectreMediaItem) => void;
  toast: (msg: string, kind?: string, ms?: number) => void;
  suspend?: () => void;
  restore: (session: SpectrePlayerSession, payload: SpectreClosePayload) => void;
}

interface SpectrePrefs {
  prefetch?: boolean;
  intro_sound?: boolean;
  audio_language?: string;
  subtitle_language?: string;
  subtitle_size?: 'normal' | 'large';
}

interface SpectreConfig {
  tmdb?: boolean;
  folders?: {movies?: string | string[]; series?: string | string[]};
  prefs?: SpectrePrefs;
}

interface SpectreHeld<T> {
  body: T;
  sid: string | null;
  play: SpectrePlayInfo | null;
  timer: ReturnType<typeof setInterval> | null;
  since: number;
  beat: number;
  still: boolean;
  taken?: boolean;
}

interface SpectrePlayerController {
  hold(item: SpectreMediaItem, options?: SpectreWatchOptions): void;
  release(): void;
  open(item: SpectreMediaItem, options?: SpectreWatchOptions, origin?: Element | null): Promise<any>;
  close(ended?: boolean): SpectreClosePayload | undefined;
  shutdown(): Promise<void>;
  onKey(e: Pick<KeyboardEvent, 'keyCode' | 'key' | 'preventDefault'>): any;
  readonly active: boolean;
}

interface SpectreNetworkInformation {
  saveData?: boolean;
  effectiveType?: string;
  downlink?: number;
  rtt?: number;
}

interface SpectreNativeAudioTrack {
  enabled: boolean;
  id?: string;
  kind?: string;
  label?: string;
  language?: string;
}

interface SpectreNativeAudioTrackList {
  readonly length: number;
  [index: number]: SpectreNativeAudioTrack;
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

/** What the Android TV app found on its device, under the codec names of FFprobe. */
interface SpectreAndroidAbilities {
  video: Record<string, number>;
  audio: string[];
  dolby: number[];
}

/** web/tv/android.js. Only there inside the Android TV app. */
interface SpectreAndroid {
  abilities: SpectreAndroidAbilities | null;
  adopt(video: HTMLVideoElement): void;
  expect(track: number | null): void;
  track(i: number, count: number): boolean;
  exit(): void;
  changeServer(): void;
}

/** The request for Home that index.html sends before the scripts arrive. */
interface SpectreEarlyAnswer {
  stop: AbortController | null;
  answer: Promise<Response | void>;
}

interface SpectreAndroidApp {
  postMessage(text: string): void;
  onmessage: ((event: {data: string}) => void) | null;
}

interface Window {
  spectrePlayerShutdown?: () => Promise<void>;
  spectreMac?: SpectreMacBridge;
  spectreAndroid?: SpectreAndroid;
  /** Put there by the app, for the page of the chosen server only. */
  spectreAndroidApp?: SpectreAndroidApp;
  spectreIntro?: SpectreIntroController & {finish?: () => void};
  spectreHome?: SpectreEarlyAnswer | null;
  WebKitPlaybackTargetAvailabilityEvent?: unknown;
  webOSSystem?: WebOSSystem;
  Hls?: HlsConstructor;
  createSpectrePlayer?: (ui: SpectrePlayerUI) => SpectrePlayerController;
  createSpectreIntro?: (launch: HTMLElement, finish: () => void) => SpectreIntroController;
  spectreLaunchIntro?: (launch: HTMLElement, finish: () => void) => SpectreIntroController;
}

interface Navigator {
  readonly connection?: SpectreNetworkInformation;
}

interface HTMLMediaElement {
  readonly audioTracks?: SpectreNativeAudioTrackList;
  webkitPresentationMode?: string;
  webkitSupportsPresentationMode?(mode: string): boolean;
  webkitSetPresentationMode?(mode: string): void;
  webkitShowPlaybackTargetPicker?(): void;
  webkitEnterFullscreen?(): void;
  webkitExitFullscreen?(): void;
}

interface ScreenOrientation {
  lock?(orientation: 'landscape'): Promise<void>;
}

interface Element {
  webkitRequestFullscreen?(): Promise<void> | void;
  shelf?: SpectreShelf | null;
  media?: SpectreMediaItem;
  column?: number;
  episode?: SpectreEpisode;
  pending?: HTMLImageElement | null;
  releaseKey?: ReturnType<typeof setTimeout>;
}

interface Document {
  webkitFullscreenElement?: Element | null;
  webkitExitFullscreen?(): Promise<void> | void;
}

interface HTMLVideoElementEventMap {
  webkitplaybacktargetavailabilitychanged: Event & { availability: string };
}

interface SpectreSpotlight {
  slug: string;
  revision: string;
  media_type: 'movie' | 'tv';
  tmdb_id: number;
  item: SpectreMediaItem;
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
