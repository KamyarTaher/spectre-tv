# Spectre TV

The interface serves a viewer using a D-pad or pointer from across the room. The primary canvas is 1920 × 1080. Keep HTML, CSS, inline SVG and JavaScript directly deployable on webOS without a bundler, web fonts or a framework.

## Composition

* Put the artwork behind the shell. Show the whole width of the picture on the right, 74% of the canvas, with heads below the navigation and gradients that end before the faces. Put the S and the clock at opposite ends of the top safe area. Center the six destinations between them. The active destination stays visible while focus moves into the catalog.
* Use an obsidian background (#0c0d10), charcoal surfaces (#16181f), white for focus and nothing else on the television (with a pointer or a finger, the main button is white), crimson accents (#e50914 and #ff263d), mint match scores, blue for audio and violet for HDR. Always pair status colors with text or a symbol. Use tabular figures and English number formatting.
* At TV size allow at least 48 px at the outer edge for important controls. Use roughly 26 px for synopsis, 30 px for section headings, 22 px for action text and 17 px for secondary data. Scale with the canvas. Allow independent vertical scrolling on short screens.
* On Home, Movies and Series, reserve the upper 49.2% for navigation and the focused title. Use the remaining space for two complete rows of 16:9 landscapes or 2:3 posters. Keep the previous frame until the replacement decodes. Update the preview without replacing the focused control. Allow 125 ms for focus to settle, or 170 ms on a television and 360 ms when crossing shelves. Cancel superseded preview requests. Keep the active row in the first slot and honor reduced motion.
* Keep poster art clear. Reserve badges for Coming soon, In theaters and the percentage of a growing video that is ready. Playback progress belongs to the thin bar. A title with a known premiere date shows that date. Give the focus border and scale their own room inside the clipping viewport. Draw rankings at poster height, including both digits of 10.
* The detail screen leads with artwork, titles, metadata, synopsis, credits and actions. Play or resume the exact episode in the built-in player. Keep details, My List, trailers, cast and similar titles available for titles outside the library. Only offer playback for a file in the library, even while it is arriving.
* A film kept in several cuts shows them as one line of chips under the actions, the theatrical version first. With a single cut there is no line. OK on a chip selects it and returns to the main button, so that a second OK plays.
* Extras are not a cut. Their button follows the cuts behind a thin rule, is square, carries an arrow and opens a list in a drawer. Playing one never changes the position, the main button or the cuts of the film. The player names the film under the title of the extra.
* On the episode screen show upcoming dates on unaired episodes. Allow the remote to scroll through all episodes. Missing episodes have no play action. A season with other episodes available stays browsable.
* Keep search controls stationary beside an independently scrollable grid. Lead Home with Continue Watching. My Spectre has My List, Continue Watching, Favorites and the library. Keep the original two-column cards for playback preferences, languages, TMDB and library folders. Show only folder names and the state of the TMDB connection. Never display a saved key.
* The track drawer lists all audio and subtitle tracks. The default audio is the original language and subtitles default to off. Use the playback server’s selection, including per-series choices. If the TV reorders the audio tracks and cannot identify one unambiguously, request the exact track from the server.

## Interaction

Use one focus target in the active layer. Up from the hero or the first shelf moves to the active destination. Left and Right move between destinations. Down on the active browse destination selects the primary action, and Down again returns to the highlighted title. Left at the start of a shelf also reaches the actions. Back unwinds a dialog and restores position. From any other tab it goes to Home, at its first title. On webOS, Back in the Home navigation opens the exit dialog. The pointer selects a card or a season only once it slows down on it. Each horizontal rail supports D-pad and pointer navigation. A key repeat must never submit another request. Preserve focus through polling, search results, selection changes, nested details and slow responses.

On the TV keyboard, show the letter and key feedback immediately. Start the lookup after 180 ms and keep the current posters while the viewer moves between keys. Paint the latest answer after 340 ms of quiet. Right from the last key in a row requests the results immediately. Moving again or typing another letter cancels that focus change. Keep every result reachable with the remote, even when its poster is still outside the viewport.

On a television keep at most six browse shelves mounted, from two above to three below the focused shelf: the two on screen at once, the others one at a time in the pauses. Draw only the cards near the screen, the others are empty places of the same size. Preserve shell height and horizontal position in both directions. Calculate card geometry on render and resize.

On TV, request the visible columns of neighbouring shelves eagerly. When the remote moves faster than the shelf timer, fetch the small images two moves ahead at low priority. Limit the prefetch cache to 24 thumbnails and five large backdrops. Use the remote’s column mapping for the rows above and below. Keep the current background until the next one decodes. Skip speculative image requests while hidden, during playback or with data saving enabled.

The LG tested on 27 December 2026 gave the application one frame every 16.7 ms. During movement, use transforms on the layers the TV has already painted. A fade with `both` or `forwards` keeps a layer per picture even after the fade finishes. Use `backwards` or remove the fade. Keep separate layers for the visible cards, small groups of controls and scrolling lists. On an isolated press, use native smooth scrolling. A second press before arrival takes over for 110 ms to keep the selection in view. Build the visible part of a page first.

Verify on the TV itself. Record the fraction of missed frames during movement, the delay between a key event and its next paint, and the longest task on each screen change. Include native focus changes and held Up and Down. Check that the selection stays in view as posters arrive and that changing direction cancels the old movement.

There is one loading sign, the circle, and it appears only after 300 ms. During player preparation it is alone on black. Keep error recovery in a separate view.

The controls stay hidden after Back until the pointer really moves: 60 px within 600 ms. Waiting for data never brings them back. Without a marker for this very episode, the next one starts after the last second of the file, never before, and the card takes the keys only in the last ten seconds. A trailer has a screen of its own: OK pauses, Left and Right move ten seconds, Back leaves, and it closes at the end.

## Browser checks

Run `npm test` and `npm run typecheck` from the repository root. The optional screenshot comparison needs Playwright with its bundled Chromium and FFmpeg with libvpx on PATH. Run `node tests/tv-parity.cjs <reference-web-tv-directory> <output-directory>`. An optional final argument supplies initial preferences as a JSON object. Both interfaces read the same loopback fixture. It serves generated artwork, a short test video and an invented catalog. The reference directory is read only. The script compares the positions and sizes of shared elements at 1920 × 1080, writes seven pairs of PNGs and checks controls on a 320 px touch viewport. Review text and focus in the images as well. Check the real panel, remote and decoder separately.

## Launch

The 4.20 s Dolby Bloom sequence uses one 1920 × 1080 H.264 High 4.2 movie at 60 fps with stereo AAC at 48 kHz. Its moving silk, flare, changing ribbon reflections and wordmark sheen come from the original shader. A stack of stills animated only by transforms and opacity cannot preserve those changes within each layer. The TV app runs no WebGL during launch.

Keep the inline splash identical to the packaged webOS image at 1920 × 1080. Lossless WebP crops keep frame zero visible through decoder startup. H.264 4:2:0 changes individual color samples, so do not replace that still with a paused video. Paint Home on a separate transparent layer while loading the hero and first two shelves. Clear booting at 2.80 s when ready and animate only Home opacity from 3.21 s through 4.20 s. A late catalogue gets at least 350 ms to warm up. The audio finishes naturally unless playback fails or the viewer skips.

The intro and movie player share a single decoder. Dispose of the intro synchronously in the player's suspend callback before mounting the movie surface. Reduced motion bypasses the movie. Muted playback keeps the full visual timeline. Decoder failure falls back to a short silent splash exit.

### Rebuilding the assets

From the repository root, run `node scripts/bake-tv-intro.cjs` with Playwright available to Node, FFmpeg with libx264, ffprobe and cwebp on PATH. Set `CHROMIUM` to the headless shell executable to pin the browser. The reference build used Playwright 1.65.2, Chromium headless shell 132.0.6834.159, FFmpeg 9.0.2 and cwebp 1.6.0 on Apple silicon. The script uses a fresh temporary browser profile, SwiftShader, a fixed random seed and a clock derived from the frame number. It rewrites the inline images and `brand-intro.mp4`. Bump the movie query version in `intro.js` whenever the bytes change so devices can discard cached media. Run `python3 scripts/asset-versions.py` to update script and stylesheet versions and their recorded digests.

Run `node --test --test-concurrency=1 tests/tv-intro.test.cjs tests/player-controls.test.cjs tests/webos-launcher.test.cjs`. Check first-frame alignment, OLED black, decoder handoff, the Home reveal and playback quality separately on the target TV. A 60 fps source alone cannot establish the panel's presentation rate.
