/* Spectre TV • Light through the folds. All coordinates are in the 1920 × 1080 splash. */
(() => {
  'use strict';

  const frameVertex = `
    attribute vec2 corner;
    varying vec2 pixel;
    void main() {
      pixel = vec2(960., 540.) * vec2(corner.x, -corner.y);
      gl_Position = vec4(corner, 0., 1.);
    }
  `;

  const frameFragment = `
    precision highp float;
    varying vec2 pixel;
    uniform sampler2D aura, emblem, type, glass, bevel;
    uniform vec4 beat;   // time, attack, unfolding, crescendo
    uniform vec3 lens;   // magnification, camera elevation, push
    uniform vec4 glint;  // ignition position, sweep across type, type scale, type opacity

    // The caustic across a sheet of glass is baked once. Bend three sections of
    // the sheet at different depths, each with its own falloff and travelling focus.
    vec3 curtains(vec2 p) {
      float push = lens.z;
      float rim = 1. - smoothstep(.65, 1.12 + .42 * push, length(pixel * vec2(.001036, .001449)));
      if (rim <= .001) return vec3(0.);
      float t = beat.x, open = beat.z, swell = beat.w;
      float height = p.y * .00185185;
      float bend = height * (.34 + .20 * swell);
      float shift = sin(height * 3.1 + t * 1.8);
      float width = 160. + open * 425. + swell * 162. + 710. * push;
      float invW = 1. / width;
      float u = p.x + p.y * (.34 + .08 * shift);
      float side = sign(u);
      float v = height * side;
      float bow = v * v * (115. + 90. * swell);
      float base = (abs(u) - (58. + 68. * open) - bow + shift * 34.) * invW;
      float focus = .55 + .45 * cos(3.7 * v + side * .9 - t * 2.6 + base * 5.);
      vec3 c = texture2D(glass, vec2(base, .5)).rgb * (.38 + .74 * focus);
      c += vec3(1., .52, .44) * smoothstep(.24, .76, c.g) * focus * 1.5;
      c *= 1. - smoothstep(.42, 1.24, abs(v - .11));

      float crossfade = smoothstep(2.2, 3.62, t);
      float back = abs(p.x - p.y * (.12 + .26 * swell) - shift * 35.);
      float far = (back + 15. - 105. * push) * (invW * 1.2987);
      vec3 gauze = texture2D(glass, vec2(1. - far, .5)).rgb;
      c += gauze * (.15 - .11 * crossfade) * (1. - smoothstep(.32, 1.08, abs(height + .21)));
      float front = abs(p.x + p.y * (.64 - .42 * swell) + 95. * bend * bend);
      float near = (front - 105. - 220. * open - 540. * push) * (invW * 1.4493);
      vec3 edge = texture2D(glass, vec2(near, .5)).rgb;
      c += edge * (.32 + .18 * swell) * (1. - .82 * crossfade) * (1. - smoothstep(.2, 1.03, abs(v + .2)));

      // FP16-safe radial distance (scaled by 1e-3 so p.x^2+p.y^2 never overflows 65504).
      float distK = length(p * .001);
      c *= 1. - crossfade * (.31 + .49 * push);
      if (swell > .001 || push > .001) {
        float angle = abs(p.y - .31 * p.x + shift * 14.) / (abs(p.x) + 105.);
        vec3 rays = texture2D(glass, vec2(angle * .79 + .105 * push, .5)).rgb;
        c += rays * smoothstep(.125, .9, distK) * (.22 * swell + .59 * push) * (.68 + .29 * shift);
      }
      float clear = smoothstep(.124, .348, distK) * (.31 + .69 * smoothstep(90., 340., abs(p.x)));
      clear *= 1. - .75 * (1. - smoothstep(170., 299., abs(p.x))) * smoothstep(185., 270., p.y) * glint.w;
      vec3 beams = c * (open * rim * clear * (1.19 + .05 * swell));
      return beams / (1. + .24 * beams.r);
    }

    // Narrow diffraction lines and a soft shoulder share a single optical centre.
    vec3 flare(vec2 p) {
      vec2 q = abs(p);
      float line = exp2(-q.y * 1.65 - q.x * .0048);
      float haze = exp2(-q.y * .17 - q.x * .007);
      float core = exp2(-length(p * vec2(.014, .054)));
      float pin = exp2(-length(p * vec2(.055, .083)));
      float ghost = exp2(-abs(q.y - 4.) * 1.36 - q.x * .006);
      vec3 red = vec3(1., .036, .065) * (line * 3.2 + .95 * haze + core * 1.52 + .42 * ghost);
      return red + vec3(1., .53, .38) * (line * 2.5 + .8 * core)
        + vec3(1., .96, .96) * (pin * 1.2 + line * .95);
    }

    vec4 ribbon(vec2 p) {
      vec2 uv = p * .00208333 + .5;
      vec4 ink = texture2D(emblem, uv);
      vec4 soft = texture2D(bevel, uv);
      float aa = .154 / lens.x;
      float coverage = smoothstep(.565 - aa, .565 + aa, soft.a);
      float outline = 1. - smoothstep(.62, .96, soft.a);
      vec3 silk = mix(ink.rgb, soft.rgb / max(.01, soft.a), outline);
      float lip = max(0., ink.g - soft.g) * smoothstep(.82, .99, soft.a);
      float rim = outline + 2.85 * lip;
      float satin = smoothstep(.1, .34, silk.g);
      float t = beat.x, attack = beat.y, swell = beat.w;
      float track = p.x + .43 * p.y + 36. * sin(p.y * .022 + t * 2.);
      float shine = exp2(-abs(track - 1.65 * glint.x) * .035) * attack;
      float caustic = exp2(-abs(track - 156. * sin(t * 2.85 - 1.6)) * .023);
      float kicker = exp2(-abs(track + 134. * cos(t * 4.2)) * .033) * swell;
      float light = .77 * beat.z + .54 * swell + .54 * attack;
      float polished = satin * (.42 + caustic) + .36 * caustic;
      float spec = .42 * shine + light * (.36 * polished + rim * (.34 + .88 * caustic));
      spec += kicker * (.15 + rim * 1.11 + satin * .62);
      float reflection = exp2(-abs(track - (264. - 390. * lens.z)) * .04);
      spec += reflection * (.16 + rim * .85) * swell;
      silk *= 1. + .06 * beat.z - .11 * swell * (1. - caustic);
      silk += vec3(1., .34, .26) * spec + vec3(1., .86, .84) * (rim * shine + .18 * spec * spec);
      return mix(ink, vec4(min(silk, vec3(1.)) * coverage, coverage), smoothstep(0., .14, t));
    }

    void main() {
      float t = beat.x, attack = beat.y, swell = beat.w;
      vec2 p = pixel + vec2(0., lens.y);
      vec2 q = p / lens.x;
      // Home is dynamic. The browser composites this opaque plate over it
      // during the push through the ribbon, so never bake a fade to black.
      vec4 s = vec4(0.);
      if (abs(q.x) < 150. && abs(q.y) < 192.) {
        s = ribbon(q);
      }
      vec4 scene;
      if (s.a > .995) {
        // Inside the opaque S core, skip aura + 3-layer curtains completely (0% fidelity loss).
        scene = s;
      } else {
        vec2 halo = p / (vec2(1280., 936.) * (1. + beat.z * .56 + .22 * swell));
        vec3 background = texture2D(aura, halo + .5).rgb * (1. + attack + .62 * swell);
        if (beat.z > .001) background += curtains(p);
        scene = vec4(min(background, vec3(1.)), 1.);
        if (s.a > .001) scene = s + scene * (1. - s.a);
      }
      if (attack > .001) {
        vec2 centre = vec2(glint.x, .49 * glint.x) * lens.x;
        vec2 dp = p - centre;
        if (abs(dp.y) < 180. && abs(p.x) < 890.) {
          scene.rgb += flare(dp) * attack * (1. - smoothstep(525., 890., abs(p.x)));
        }
      }
      if (glint.w > .001) {
        vec2 text = (p - vec2(0., 244. * lens.x)) / glint.z;
        if (abs(text.y) < 56. && abs(text.x) < 280.) {
          vec4 word = texture2D(type, text * vec2(.00208333, .01388889) + .5);
          float spark = smoothstep(.88, 1.15, t) * (1. - smoothstep(1.54, 1.7, t));
          if (spark > .001) {
            float shine = exp2(-abs(text.x + .42 * text.y - glint.y) * .042);
            word.rgb *= 1. - .1 * beat.z + .75 * shine * spark;
          } else {
            word.rgb *= 1. - .1 * beat.z;
          }
          scene.rgb = mix(scene.rgb, word.rgb + scene.rgb * (1. - word.a), glint.w);
          if (spark > .001) {
            vec2 d = text - vec2(glint.y, -9.);
            if (abs(d.y) < 34.) scene.rgb += flare(d * vec2(4.3, 2.)) * (.37 * spark);
          }
        }
      }
      float grain = fract(52.982 * fract(dot(gl_FragCoord.xy, vec2(.06711056, .00583715)))) - .5;
      scene.rgb += grain * (1.55 / 255.) * smoothstep(0., .035, scene.r);
      gl_FragColor = vec4(scene.rgb, 1.);
    }
  `;

  // Project points at different depths. Each sprite grows into a short radial
  // streak as it passes the lens, with just a few large out-of-focus embers.
  const dustVertex = `
    attribute vec4 seed;
    uniform vec4 beat;
    uniform vec3 lens;
    varying vec3 shape;
    varying float energy;
    void main() {
      float z = seed.z - .09 * beat.x - .42 * lens.z;
      vec2 xy = (seed.xy + vec2(.014, -.024) * beat.x) / max(.1, z);
      float size = seed.w / max(.3, z);
      float trail = 1. + (beat.w * 2.2 + lens.z * 11.) * length(xy);
      gl_Position = vec4(xy, 0., 1.);
      gl_PointSize = 2. * min(24., max(2., size * trail));
      vec2 radial = normalize(xy * vec2(1.778, -1.));
      shape = vec3(radial, trail);
      energy = smoothstep(.13, .48, z) * (1. - smoothstep(.58, 1.05, length(xy))) *
        smoothstep(.17, .43, length(xy)) * (.13 * beat.y + .8 * beat.z) *
        (.64 + .32 * sin(beat.x * 3. + 31. * seed.x)) * (1. - smoothstep(3.45, 4.09, beat.x));
    }
  `;
  const dustFragment = `
    precision highp float;
    varying vec3 shape;
    varying float energy;
    void main() {
      vec2 p = 2. * gl_PointCoord - 1.;
      float d = dot(p, vec2(-shape.y, shape.x)) * shape.z;
      float glow = exp2(-3.4 * (dot(p,p) + d*d)) * energy;
      gl_FragColor = vec4(1., .38, .27, 1.) * glow;
    }
  `;

  function smooth(a, b, t) {
    const x = Math.max(0, Math.min(1, (t - a) / (b - a)));
    return x * x * (3 - 2 * x);
  }

  // A repeatable cross-section of smoked glass. Wide velvet shadows, asymmetric
  // scarlet ridges, hairline reflections. Linear filtering does the interpolation.
  function spectrum(random) {
    const width = 1024;
    const strip = new Float32Array(width * 3);
    function ridge(x, left, right, strength, warmth) {
      const first = Math.max(0, Math.floor((x - left * 6) * width));
      const last = Math.min(width, Math.ceil((x + right * 6) * width));
      for (let i = first; i < last; i++) {
        const d = i / width - x;
        const light = strength * Math.exp(-Math.abs(d) / (d < 0 ? left : right));
        strip[i * 3] += light;
        strip[i * 3 + 1] += light * warmth;
        strip[i * 3 + 2] += light * (.046 + warmth * .75);
      }
    }
    function fold(x, spread, power, heat) {
      ridge(x, spread, .013, power * .88, .029);
      ridge(x, .022, .003, power * .63, .16);
      ridge(x, .004, .0018, power * .89, heat);
      for (let k = 0; k < 21; k++) {
        const s = random();
        const pos = x + (.1 - s * s * 1.9) * spread;
        const size = .0007 + .003 * random();
        ridge(pos, size, size * .38, power * (.06 + random() * .38), .09 + random() * .3);
      }
    }
    fold(.147, .042, .42, .27);
    fold(.269, .065, 1., .63);
    fold(.329, .024, .56, .42);
    fold(.525, .134, .81, .51);
    fold(.563, .02, .47, .33);
    fold(.795, .092, .39, .16);
    fold(.889, .055, .19, .26);
    const data = new Uint8Array(strip.length);
    for (let i = 0; i < width; i++) {
      const fade = 255 * smooth(0, 64, i) * smooth(0, 64, width - 1 - i);
      const j = i * 3;
      data[j] = fade * Math.min(1, strip[j]);
      data[j + 1] = fade * Math.min(.91, strip[j + 1]);
      data[j + 2] = fade * Math.min(.87, strip[j + 2]);
    }
    return data;
  }

  function surface(width, height) {
    const canvas = document.createElement('canvas');
    canvas.width = width;
    canvas.height = height;
    return canvas;
  }

  // Offline only. No device detection, wall clock or adaptive quality.
  window.createBloomRenderer = ({ aura, emblem, wordmark }) => {
    let seed = 71236;
    function random() {
      seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
      return seed / 4294967296;
    }

    const w = 1920, h = 1080;
    const canvas = surface(w, h);
    const gl = canvas.getContext('webgl', {
      depth: false, stencil: false, antialias: false,
      alpha: false, preserveDrawingBuffer: true,
    });
    if (!gl) throw Error('WebGL required to bake the intro');
    gl.viewport(0, 0, w, h);

    let unit = 0;
    function program(vertex, fragment, name, count, data) {
      const id = gl.createProgram();
      function attach(kind, source) {
        const shader = gl.createShader(kind);
        gl.shaderSource(shader, source);
        gl.compileShader(shader);
        if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) throw Error(gl.getShaderInfoLog(shader));
        gl.attachShader(id, shader);
        gl.deleteShader(shader);
      }
      attach(gl.VERTEX_SHADER, vertex);
      attach(gl.FRAGMENT_SHADER, fragment);
      gl.bindAttribLocation(id, 0, name);
      gl.linkProgram(id);
      if (!gl.getProgramParameter(id, gl.LINK_STATUS)) throw Error(gl.getProgramInfoLog(id));
      const buffer = gl.createBuffer();
      gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
      gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW);
      return { id, count, buffer, beat: gl.getUniformLocation(id, 'beat'), lens: gl.getUniformLocation(id, 'lens') };
    }

    function texture(id, name, img) {
      const tex = gl.createTexture();
      gl.activeTexture(gl.TEXTURE0 + unit);
      gl.bindTexture(gl.TEXTURE_2D, tex);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
      if (img) {
        gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, true);
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, img);
      } else {
        const pixels = spectrum(random);
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGB, pixels.length / 3, 1, 0, gl.RGB, gl.UNSIGNED_BYTE, pixels);
      }
      gl.uniform1i(gl.getUniformLocation(id, name), unit++);
    }

    const dustCount = 72;
    const motes = new Float32Array(dustCount * 4);
    for (let i = 0; i < motes.length; i += 4) {
      motes[i] = random() * 2 - 1;
      motes[i + 1] = random() * 2 - 1;
      motes[i + 2] = .56 + random() * 1.19;
      motes[i + 3] = 1.2 + Math.pow(random(), 6) * 4.4;
    }
    const frame = program(frameVertex, frameFragment, 'corner', 2, new Float32Array([-1, -1, 3, -1, -1, 3]));
    const dust = program(dustVertex, dustFragment, 'seed', 4, motes);
    gl.enableVertexAttribArray(0);
    gl.useProgram(frame.id);
    const glint = gl.getUniformLocation(frame.id, 'glint');
    texture(frame.id, 'aura', aura);
    texture(frame.id, 'emblem', emblem);
    // Keep the original 240 px bevel and the positions of all 72 motes.
    const relief = surface(240, 240);
    const ctx = relief.getContext('2d');
    ctx.filter = 'blur(1.5px)';
    ctx.drawImage(emblem, 0, 0, 240, 240);
    texture(frame.id, 'bevel', relief);
    relief.width = relief.height = 0;
    texture(frame.id, 'type', wordmark);
    texture(frame.id, 'glass');
    gl.blendFuncSeparate(gl.ONE, gl.ONE, gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    if (gl.getError() !== gl.NO_ERROR) throw Error('Launch textures unavailable');

    function bind(pass, t, attack, open, swell, zoom, lift, push) {
      gl.useProgram(pass.id);
      gl.bindBuffer(gl.ARRAY_BUFFER, pass.buffer);
      gl.vertexAttribPointer(0, pass.count, gl.FLOAT, false, 0, 0);
      gl.uniform4f(pass.beat, t, attack, open, swell);
      gl.uniform3f(pass.lens, zoom, lift, push);
    }
    return t => {
      const attack = smooth(0, .098, t) * (1 - smooth(.19, .75, t));
      const open = smooth(.32, 1.81, t);
      const swell = smooth(1.72, 2.96, t);
      const push = smooth(3.07, 4.08, t);
      const travel = Math.max(0, t - 2.68);
      const zoom = 1 + .16 * smooth(0, 2.25, t) + .36 * smooth(1.45, 3.15, t)
        + .62 * travel * travel * Math.exp(2.08 * travel);
      // The centre moves down just once, from (960,468) to (960,540).
      const lift = 72 * (1 - smooth(1.25, 3.25, t));
      bind(frame, t, attack, open, swell, zoom, lift, push);
      gl.uniform4f(glint, -119 + 238 * smooth(-.095, .69, t), -203 + 406 * smooth(.76, 1.81, t),
        1 + .088 * open + .11 * swell, 1 - smooth(2.45, 2.95, t));
      gl.disable(gl.BLEND);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
      if ((open > .02 || attack > .02) && t < 4.09) {
        bind(dust, t, attack, open, swell, zoom, lift, push);
        gl.enable(gl.BLEND);
        gl.drawArrays(gl.POINTS, 0, dustCount);
      }
      if (gl.isContextLost() || gl.getError() !== gl.NO_ERROR) throw Error('Render failed at ' + t);
      return canvas.toDataURL('image/png');
    };
  };
})();
