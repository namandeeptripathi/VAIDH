"use client";

import Image from "next/image";
import type { CSSProperties } from "react";

/**
 * Fixed dust motes drifting through the morning sunbeam.
 * Deterministic values keep server and client renders identical.
 */
const MOTES = [
  { x: 5, y: 30, s: 2, dur: 15, delay: -2, dx: 70, dy: -90, peak: 0.8 },
  { x: 9, y: 44, s: 3, dur: 19, delay: -9, dx: 90, dy: -60, peak: 0.55 },
  { x: 13, y: 22, s: 2, dur: 13, delay: -5, dx: 50, dy: -110, peak: 0.7 },
  { x: 17, y: 52, s: 2, dur: 21, delay: -14, dx: 110, dy: -70, peak: 0.5 },
  { x: 21, y: 34, s: 4, dur: 24, delay: -3, dx: 80, dy: -50, peak: 0.35 },
  { x: 25, y: 42, s: 2, dur: 16, delay: -11, dx: 60, dy: -100, peak: 0.65 },
  { x: 29, y: 26, s: 3, dur: 22, delay: -7, dx: 100, dy: -80, peak: 0.45 },
  { x: 33, y: 54, s: 2, dur: 17, delay: -1, dx: 70, dy: -120, peak: 0.6 },
  { x: 37, y: 38, s: 2, dur: 20, delay: -16, dx: 90, dy: -60, peak: 0.5 },
  { x: 8, y: 58, s: 2, dur: 18, delay: -6, dx: 120, dy: -90, peak: 0.6 },
  { x: 42, y: 48, s: 3, dur: 25, delay: -12, dx: 60, dy: -70, peak: 0.35 },
  { x: 3, y: 40, s: 2, dur: 14, delay: -8, dx: 80, dy: -100, peak: 0.75 },
  { x: 24, y: 62, s: 2, dur: 23, delay: -18, dx: 100, dy: -110, peak: 0.45 },
  { x: 15, y: 36, s: 2, dur: 12, delay: -4, dx: 40, dy: -70, peak: 0.7 },
] as const;

const cssVars = (vars: Record<string, string | number>) => vars as CSSProperties;

/**
 * Full-screen cinematic legal-desk backdrop for the login screen.
 *
 * Renders the local studio photograph (`/images/scene-wide.jpg`) with layered
 * pointer parallax (consuming `--px` / `--py` from the parent container), slow
 * Ken Burns drift, a breathing sunbeam, floating dust motes, and a navy scrim
 * so editorial typography remains legible at every viewport size.
 */
export function LegalWorkspaceScene() {
  return (
    <div className="vl-scene" aria-hidden="true">
      <div className="vl-depth vl-scene-photo-layer" style={cssVars({ "--depth": 12 })}>
        <Image
          src="/images/scene-wide.jpg"
          alt=""
          fill
          priority
          sizes="100vw"
          className="vl-scene-image vl-kenburns vl-scene-in"
        />
      </div>

      <div className="vl-depth vl-scene-sun-layer" style={cssVars({ "--depth": 20 })}>
        <div className="vl-sunbeam" />
      </div>

      <div className="vl-depth vl-scene-motes-layer" style={cssVars({ "--depth": 30 })}>
        {MOTES.map((mote, index) => (
          <span
            key={index}
            className="vl-mote"
            style={cssVars({
              left: `${mote.x}%`,
              top: `${mote.y}%`,
              width: `${mote.s}px`,
              height: `${mote.s}px`,
              "--dur": `${mote.dur}s`,
              "--delay": `${mote.delay}s`,
              "--dx": `${mote.dx}px`,
              "--dy": `${mote.dy}px`,
              "--peak": mote.peak,
            })}
          />
        ))}
      </div>

      <div className="vl-scene-scrim" />
    </div>
  );
}
