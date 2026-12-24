#version 300 es
/*
Gradient Waves，沿用 clayclay.cc 的黑白波面与解析法线，改编自 React Bits。

MIT + Commons Clause License Condition v1.0

Copyright (c) 2026 David Haz

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, and distribute the Software **as part of an application, website, or product**, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

## Commons Clause Restriction

You may use this Software, including for any commercial purpose, **so long as you do not sell, sublicense, or redistribute the components themselves-whether alone, in a bundle, or as a ported version.**

The same restriction covers the React Bits tools (Background Studio, Texture Lab, Shape Magic, Center Stage, Sound Lab and any tools added later) and the sounds in the sound library. **You may not sell, sublicense, or redistribute the tools or the sounds themselves, or offer the tools or a substantially similar copy of them as a hosted service-whether alone, in a bundle, or as a ported version.**

What you make with the tools is yours to use. You can use exported code, images, videos, and audio files in any personal or commercial application, website, or product, including paid ones. **You may not sell or redistribute the exports on their own, either individually or as the product itself, such as a sound, texture, background, or template pack.**

## No Warranty

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
*/
precision highp float;
uniform vec2 resolution;
uniform float time;
uniform float lightAngle;
uniform float charcoal;
out vec4 color;

// 同时返回高度和两个偏导，避免为光照重复投射光线。
vec3 surface(vec2 p) {
  vec2 frequency = vec2(.6 / 7., .6 * .9 / 3.);
  float a = p.x + time / .13;
  float phase = (p.y + a) / 20. + time / .81;
  float crossPhase = p.x / 23. + time / .71;
  vec2 waves = frequency * vec2(a + 35. * sin(phase),
                                 p.y - time / .2 + 20. * cos(crossPhase));
  float height = 2.5 * (sin(waves.x) + sin(waves.y));
  vec2 slope = 2.5 * frequency * cos(waves);
  float bend = slope.x * 1.75 * cos(phase);
  float twist = slope.y * (20. / 23.) * sin(crossPhase);
  return vec3(height, slope.x + bend - twist, slope.y + bend);
}

float luminance(vec2 uv) {
  float angle = length(uv) * (3.14159 / 2.3);
  vec2 plane = -sin(angle) * uv / max(length(uv), .00001);
  float pitch = radians(64.);
  vec3 ray = vec3(cos(pitch) * plane.y + sin(pitch) * cos(angle),
                  plane.x, sin(pitch) * plane.y - cos(pitch) * cos(angle));
  if (ray.z >= -.07) return charcoal;
  float distanceToWave = -19.5 / ray.z;
  for (int i = 0; i < 84; i++) {
    float gap = 24.5 + distanceToWave * ray.z - surface(ray.xy * distanceToWave).x;
    if (abs(gap) < .002 * distanceToWave + .01) break;
    distanceToWave += .9 * gap;
    if (distanceToWave > 340.) return charcoal;
  }
  vec3 field = surface(ray.xy * distanceToWave);
  vec3 normal = normalize(vec3(-2.5 * field.yz, 1.));
  vec3 sun = vec3(cos(.52) * vec2(cos(lightAngle), sin(lightAngle)), sin(.52));
  float diffuse = smoothstep(-1., 1., dot(normal, sun));
  float crest = smoothstep(-.5, 5., field.x);
  float rim = pow(1. - clamp(dot(normal, -ray), 0., 1.), 3.);
  float silver = mix(.52, 1., crest) * diffuse;
  float sheen = pow(max(0., dot(normal, normalize(sun - ray))), 14.);
  float lit = mix(.012, silver + .12 * sheen, 1. - .15 * rim);
  float haze = 1. - exp(-distanceToWave / 75.);
  float mist = mix(lit, .20, smoothstep(0., 1., haze));
  return mix(mist, charcoal, smoothstep(.35, 1., haze));
}

void main() {
  vec2 uv = gl_FragCoord.xy / resolution - .5;
  uv.x *= clamp(resolution.x / resolution.y, 1.22, 2.1);
  uv.y *= -1.;
  color = vec4(vec3(luminance(uv)), 1.);
}
